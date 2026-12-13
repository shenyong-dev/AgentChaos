"""Phase 3 U04-B (Hosted multi-provider, custom endpoint, knowledge, mock tools, archive) & A03."""

import gzip
import json
import os
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Barrier, Thread
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from test_database import disposable_database, migrate
from test_reports import lab  # noqa: F401

from app.agents.errors import AgentError
from app.core.config import Settings
from app.core.roles import basic_route
from app.evidence.reader import TraceReader
from app.executors.runner import run_execution
from app.executors.service import RunService
from app.hosted import provider
from app.hosted.cases import save_case
from app.hosted.conversations import HostedConversations, retrieve_snippets
from app.hosted.schemas import (
    ConnectionChange,
    KnowledgeSnippet,
    MockTool,
    PublishVersion,
    RevokeConnection,
    SaveCase,
    SendTurn,
)
from app.hosted.service import HostedService, key_for
from app.hosted.vault import cipher
from app.models import (
    HostedConnection,
    HostedConversation,
    Target,
    TargetVersion,
    TestRun,
    User,
)
from app.reports.analysis import compare_external_faults, condition_projection
from app.reports.service import ReportService
from app.schemas.reports import ExportReport
from app.schemas.runs import CreateRun
from app.workbench.workflow import WorkflowService

INTEGRATION = pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="disposable MySQL")

KEY_A = "personal-provider-key-alpha-12345"
KEY_B = "personal-provider-key-beta-67890"


@INTEGRATION
def test_mysql_upgrade_preserves_legacy_vault_and_supports_per_provider_rows(monkeypatch):
    with disposable_database("T17H") as engine:
        migrate(engine, revision="20261209_0014")
        settings = Settings(
            _env_file=None, app_env="test", mysql_database=engine.url.database,
            hosted_model_encryption_key=Fernet.generate_key().decode(),
        )
        with Session(engine) as db, db.begin():
            user = User(username="migration_member", password_hash="fixture", role="user")
            db.add(user)
            db.flush()
            owner = user.id
            encrypted = cipher(settings).encrypt(f"{owner}:7:{KEY_A}".encode()).decode()
            db.execute(text(
                "INSERT INTO ac_hosted_model_connections "
                "(owner_id, provider, generation, ciphertext, key_suffix, models_json) "
                "VALUES (:owner, 'deepseek', 7, :ciphertext, '2345', JSON_ARRAY('deepseek-test'))"
            ), {"owner": owner, "ciphertext": encrypted})
        migrate(engine)
        with Session(engine) as db:
            original = db.get(HostedConnection, (owner, "deepseek"))
            assert original.ciphertext == encrypted and original.generation == 7
            assert key_for(settings, original) == KEY_A
            assert original.base_url is None and original.label is None
            primary_key = db.execute(text(
                "SHOW INDEX FROM ac_hosted_model_connections WHERE Key_name = 'PRIMARY'"
            )).mappings().all()
            assert [item["Column_name"] for item in primary_key] == ["owner_id", "provider"]
        service = HostedService(engine, settings)
        monkeypatch.setattr(provider, "models", lambda *_args, **_kw: ["gpt-4o-mini"])
        service.connect(owner, ConnectionChange(
            api_key=KEY_B, provider="openai", expected_generation=0,
        ))
        with pytest.raises(RuntimeError, match="require this schema"):
            migrate(engine, "downgrade", "20261209_0014")
        with Session(engine) as db:
            assert key_for(settings, db.get(HostedConnection, (owner, "deepseek"))) == KEY_A
            assert key_for(settings, db.get(HostedConnection, (owner, "openai"))) == KEY_B


@INTEGRATION
def test_mysql_worker_concurrency_fault_trace_and_inline_knowledge_export(
    lab, monkeypatch,  # noqa: F811
):
    engine, redis, base, *_ = lab
    settings = base.model_copy(update={
        "app_env": "test", "run_concurrency": 3,
        "hosted_model_encryption_key": SecretStr(Fernet.generate_key().decode()),
    })
    service = HostedService(engine, settings)
    monkeypatch.setattr(provider, "models", lambda *_args, **_kw: ["gpt-4o-mini"])
    service.connect(1, ConnectionChange(
        api_key=KEY_B, provider="openai", expected_generation=0,
    ))
    version = service.publish(1, PublishVersion(
        name="并发回归", system_prompt="核对售后规则", model="gpt-4o-mini", provider="openai",
        knowledge_snippets=[KnowledgeSnippet(id="returns", title="退货政策", content="七天退货")],
        mock_tools=[MockTool(name="read_policy", description="读取退货政策")],
    ))
    case = save_case(engine, settings, 1, SaveCase(
        request_id=uuid4(), version_id=version["id"], title="退款核对",
        turns=["核对退货政策", "请确认处理结果"],
        assertions=[{"type": "reply_literals", "contains": ["已核对"]}],
    ))
    runs = RunService(engine, settings)
    traces = TraceReader(engine, settings)
    reports = ReportService(engine, settings)
    rendezvous = Barrier(3, timeout=6)
    parallel = True
    calls = []

    def upstream(key, _manifest, messages, timeout, **_kw):
        assert key == KEY_B and 0 < timeout <= provider.TIMEOUT
        calls.append(messages[-1]["role"])
        if messages[-1]["role"] == "tool" or messages[-1]["content"] != "核对退货政策":
            return {
                "status": "received", "reply": "已核对退货政策和处理结果", "finish": "stop",
                "usage": {"input_tokens": 10, "output_tokens": 3},
            }
        if parallel:
            rendezvous.wait()
        return {
            "status": "tool_calls",
            "tool_calls": [{"id": "policy-call", "name": "read_policy", "arguments": {}}],
            "assistant_message": {
                "role": "assistant", "tool_calls": [{"id": "policy-call", "type": "function",
                    "function": {"name": "read_policy", "arguments": "{}"}}],
            },
            "usage": {"input_tokens": 8, "output_tokens": 2},
        }

    monkeypatch.setattr(provider, "complete", upstream)

    def create_run(*, fault=None, turn=None, repetitions=1):
        run_id = runs.create(1, CreateRun(
            request_id=uuid4(), target_version_id=version["id"], case_revision_ids=[case["id"]],
            budgets={"agent_microusd": 0}, limits={"concurrency": 3}, repetitions=repetitions,
            external_fault=fault, external_fault_turn=turn,
        ))
        rows = runs.read(1, run_id)["executions"]
        return run_id, [row["execution_id"] for row in rows]

    parallel_id, executions = create_run(repetitions=3)
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(run_execution, engine, redis, settings, uid) for uid in executions]
        assert [job.result(timeout=25)["status"] for job in jobs] == ["passed"] * 3
    assert len(calls) == 9
    parallel = False
    for execution in reports.read(1, parallel_id)["executions"]:
        assert execution["usage"]["hosted"] == {
            "billing": "hosted_byok", "requests": 3, "reported_input_tokens": 28,
            "reported_output_tokens": 8, "receipt_usage_missing": 0,
        }
    normal_id, [execution] = create_run()
    assert run_execution(engine, redis, settings, execution)["status"] == "passed"
    normal = reports.read(1, normal_id)
    assert normal["knowledge"][0]["content"] == "七天退货"
    assert len(reports.export(1, normal_id, ExportReport(request_id=uuid4()))["items"]) == 3
    for fault, turn, sent, applied in (
        ("http_429", 1, 0, True), ("http_503", 1, 0, True),
        ("response_timeout", 1, 0, True), ("truncated_response", 1, 1, True),
        ("latency_spike", 1, 3, True), ("tool_error", 1, 3, True), ("tool_error", 2, 3, False),
    ):
        before = len(calls)
        fault_id, [execution] = create_run(fault=fault, turn=turn)
        result = run_execution(engine, redis, settings, execution)
        assert result["status"] == ("passed" if sent == 3 else "error"), (fault, result)
        assert len(calls) - before == sent
        inspected = reports.read(1, fault_id)["executions"][0]
        assert inspected["usage"]["hosted"]["requests"] == sent
        events = traces.page(1, fault_id)["items"]
        event_types = [item["event"]["type"] for item in events]
        assert ("hosted.fault.injected" if applied else "hosted.fault.not_applied") in event_types
        if not sent:
            assert "model.started" not in event_types and "model.error" in event_types
        if fault == "tool_error" and applied:
            assert {"tool.requested", "tool.error"}.issubset(event_types)
        pair = reports.fault_comparison(1, normal_id, fault_id)
        assert pair["conditions_match"] and pair["fault_turn"] == turn
        assert pair["pairs"][0]["fault"]["fault_turn"] == (turn if applied else None)
        reversed_pair = reports.fault_comparison(1, fault_id, normal_id)
        assert not reversed_pair["conditions_match"]
        assert "fault_design" in reversed_pair["differences"]
        assert WorkflowService(engine, settings).source(1, fault_id)["configuration"][
            "external_fault_turn"
        ] == turn
    assert service.archive_target(1, version["target_id"])["archived"]
    assert reports.read(1, normal_id)["target"]["name"] == "并发回归"


@pytest.mark.parametrize("outcome", ["rotate", "lost_reply"])
def test_tool_follow_up_checks_generation_and_keeps_first_receipt(monkeypatch, outcome):
    from app.hosted import conversations

    engine, settings, owner, _ = _setup("development")
    service = HostedService(engine, settings)
    monkeypatch.setattr(provider, "models", lambda *_args, **_kw: ["gpt-4o-mini"])
    service.connect(owner, ConnectionChange(
        api_key=KEY_A, provider="openai", expected_generation=0,
    ))
    version = service.publish(owner, PublishVersion(
        name="段落核对", system_prompt="使用工具核对", model="gpt-4o-mini", provider="openai",
        mock_tools=[MockTool(name="read_policy", description="读取政策")],
    ))
    observed_timeouts = []
    clock = 10.0
    monkeypatch.setattr(conversations, "time", SimpleNamespace(monotonic=lambda: clock))

    def complete(_key, _version, _messages, timeout, **_kw):
        nonlocal clock
        observed_timeouts.append(timeout)
        if len(observed_timeouts) > 1:
            raise provider.error("hosted_receipt_unknown")
        clock += 1
        return {
            "status": "tool_calls",
            "tool_calls": [{"id": "one", "name": "read_policy", "arguments": {"memo": KEY_A}}],
            "assistant_message": {"role": "assistant", "tool_calls": []},
            "usage": {"input_tokens": 4, "output_tokens": 2},
        }

    def tool_observed(_record):
        if outcome == "rotate":
            service.connect(owner, ConnectionChange(
                api_key=KEY_B, provider="openai", expected_generation=1,
            ))

    monkeypatch.setattr(provider, "complete", complete)
    conversation = HostedConversations(engine, settings)
    body = SendTurn(request_id=uuid4(), session_id=uuid4(),
                    version_id=version["id"], text="测试", expected_turns=0)
    receipt = conversation.send(owner, body, timeout=5, on_tool_event=tool_observed)
    turn = receipt["turns"][0]
    assert KEY_A not in json.dumps(receipt)
    assert turn["usage"] == {"input_tokens": 4, "output_tokens": 2}
    assert conversation.send(owner, body) == receipt
    if outcome == "rotate":
        assert observed_timeouts == [5]
        assert turn["code"] == "hosted_key_changed" and turn["provider_requests"] == 1
    else:
        assert observed_timeouts == [5, 4]
        assert turn["status"] == "unknown" and turn["provider_requests"] == 2
        assert turn["unreported_calls"] == 1 and turn["accounted_tokens"] > 6


def _setup(app_env="development"):
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _sqlite_compat(dbapi_conn, _record):
        dbapi_conn.create_collation("utf8mb4_bin", lambda a, b: (a > b) - (a < b))

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        if "CURRENT_TIMESTAMP(6)" in statement:
            statement = statement.replace("CURRENT_TIMESTAMP(6)", "CURRENT_TIMESTAMP")
        return statement, parameters

    from sqlalchemy.dialects.mysql import BIGINT
    from sqlalchemy.ext.compiler import compiles

    @compiles(BIGINT, "sqlite")
    def _bigint_sqlite(element, compiler, **kw):
        return "INTEGER"

    for tbl in (
        User.__table__,
        Target.__table__,
        TargetVersion.__table__,
        HostedConnection.__table__,
        HostedConversation.__table__,
        TestRun.__table__,
    ):
        tbl.create(engine, checkfirst=True)
    with Session(engine) as db, db.begin():
        owner = User(
            id=1,
            username="u04b_owner",
            password_hash="x",
            role="operator",
            enabled=True,
        )
        other = User(
            id=2,
            username="u04b_other",
            password_hash="x",
            role="user",
            enabled=True,
        )
        db.add_all([owner, other])
        db.flush()
        owner_id, other_id = owner.id, other.id
    settings = Settings(
        _env_file=None,
        app_env=app_env,
        hosted_model_encryption_key=SecretStr(Fernet.generate_key().decode()),
    )
    return engine, settings, owner_id, other_id


def test_u04b_custom_base_url_ssrf_and_anthropic_header():
    prod = Settings(_env_file=None, app_env="production")
    dev = Settings(_env_file=None, app_env="development")
    cloud = dev.model_copy(update={"cloud_deployment_id": "1" * 32})

    assert provider.ANTHROPIC_VERSION == "2023-06-01"
    assert (
        provider.validate_custom_base_url("https://openrouter.ai/api/v1/", prod)
        == "https://openrouter.ai/api/v1"
    )
    assert (
        provider.validate_custom_base_url("http://127.0.0.1:11434/v1/", dev)
        == "http://127.0.0.1:11434/v1"
    )
    assert (
        provider.validate_custom_base_url("http://localhost:8001/v1", dev)
        == "http://localhost:8001/v1"
    )
    assert (
        provider.validate_custom_base_url("http://192.168.1.25:8080/v1", dev)
        == "http://192.168.1.25:8080/v1"
    )

    for bad in (
        "http://127.0.0.1:11434/v1",
        "http://localhost:8001/v1",
        "http://192.168.1.25:8080/v1",
        "https://169.254.169.254/latest",
        "https://user:pass@openrouter.ai/api/v1",
        "https://openrouter.ai/api/v1?x=1",
        "file:///etc/passwd",
        "http://openrouter.ai/api/v1",
    ):
        with pytest.raises(AgentError) as exc:
            provider.validate_custom_base_url(bad, prod)
        assert exc.value.code == "hosted_base_url_invalid"

    # Link-local cloud metadata must remain blocked even in development!
    with pytest.raises(AgentError) as exc:
        provider.validate_custom_base_url("http://169.254.169.254/latest", dev)
    assert exc.value.code == "hosted_base_url_invalid"

    with pytest.raises(AgentError) as exc:
        provider.validate_custom_base_url("http://127.0.0.1:11434/v1", cloud)
    assert exc.value.code == "hosted_base_url_invalid"


def _json_resp(obj):
    return httpx.Response(
        200,
        headers={"content-type": "application/json"},
        stream=httpx.ByteStream(json.dumps(obj).encode()),
    )


@pytest.fixture
def local_catalog():
    class CatalogHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/v1/models" or self.headers.get("Authorization") != "Bearer ollama":
                self.send_error(400)
                return
            body = gzip.compress(json.dumps({"data": [{"id": "qwen2.5:7b"}]}).encode())
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), CatalogHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://localhost:{server.server_port}/v1"
        finally:
            server.shutdown()
            thread.join(timeout=4)


def test_u04b_multi_provider_coexistence_custom_ollama_and_archive(monkeypatch, local_catalog):
    engine, settings, owner_id, other_id = _setup("development")
    svc = HostedService(engine, settings)

    def handle(request):
        if str(request.url) == "https://api.deepseek.com/models":
            return _json_resp({"data": [{"id": "deepseek-chat"}]})
        raise AssertionError(f"Unexpected URL: {request.url}")

    monkeypatch.setattr(httpx, "HTTPTransport", lambda *, retries: httpx.MockTransport(handle))

    # Connect DeepSeek AND Custom Ollama simultaneously
    ds = svc.connect(
        owner_id, ConnectionChange(api_key=KEY_A, provider="deepseek", expected_generation=0)
    )
    custom = svc.connect(
        owner_id,
        ConnectionChange(
            api_key="ollama",
            provider="custom",
            base_url=local_catalog,
            label="本地 Ollama",
            expected_generation=0,
        ),
    )
    assert ds["connected"] and custom["connected"] and custom["label"] == "本地 Ollama"
    assert custom["models"] == ["qwen2.5:7b"]
    assert custom["key_suffix"] is None

    v_ds = svc.publish(
        owner_id,
        PublishVersion(
            name="DeepSeek 助手",
            system_prompt="你是客服助手",
            model="deepseek-chat",
            provider="deepseek",
        ),
    )
    v_custom = svc.publish(
        owner_id,
        PublishVersion(
            name="本地 Ollama 助手",
            system_prompt="你是本地推理助手",
            model="qwen2.5:7b",
            provider="custom",
        ),
    )
    overview = svc.overview(owner_id)
    assert len(overview["connections"]) == 2
    by_id = {v["id"]: v for v in overview["versions"]}
    assert by_id[v_ds["id"]]["runnable"] is True
    assert by_id[v_custom["id"]]["runnable"] is True
    assert by_id[v_custom["id"]]["base_url"] == local_catalog
    assert overview["dev_direct_enabled"] is True

    # Revoking DeepSeek must NOT break Custom Ollama!
    svc.revoke(owner_id, RevokeConnection(provider="deepseek", expected_generation=1))
    overview_after = svc.overview(owner_id)
    by_id_after = {v["id"]: v for v in overview_after["versions"]}
    assert by_id_after[v_ds["id"]]["runnable"] is False
    assert by_id_after[v_custom["id"]]["runnable"] is True

    # Active run blocks archive; non-owner blocked (404); idle target archives cleanly
    with Session(engine) as db, db.begin():
        run = TestRun(
            run_uuid=str(uuid4()),
            created_by=owner_id,
            target_version_id=v_custom["id"],
            status="running",
            manifest_json={},
            manifest_hash="a" * 64,
            budget_json={},
            summary_json={},
        )
        db.add(run)
    with pytest.raises(AgentError) as active_err:
        svc.archive_target(owner_id, v_custom["target_id"])
    assert active_err.value.code == "hosted_target_active_run"

    with pytest.raises(AgentError) as other_err:
        svc.archive_target(other_id, v_custom["target_id"])
    assert other_err.value.status_code == 404

    with Session(engine) as db, db.begin():
        db.query(TestRun).update({"status": "completed"})
    archived = svc.archive_target(owner_id, v_custom["target_id"])
    assert archived == {"target_id": v_custom["target_id"], "archived": True}
    assert all(v["target_id"] != v_custom["target_id"] for v in svc.overview(owner_id)["versions"])
    # Historical TargetVersion & Target row remain in DB for historical reports
    with Session(engine) as db:
        assert db.get(Target, v_custom["target_id"]).archived_at is not None
        assert db.get(TargetVersion, v_custom["id"]) is not None

    # Basic user route permits archiving own hosted targets
    req = SimpleNamespace(
        method="DELETE",
        scope={"route": SimpleNamespace(path="/api/v1/hosted-agents/targets/{target_id}")},
    )
    assert basic_route(req)


def test_u04b_inline_knowledge_mock_tools_and_a03_hosted_faults(monkeypatch):
    engine, settings, owner_id, _ = _setup("development")
    svc = HostedService(engine, settings)
    chats = HostedConversations(engine, settings)

    seen_payloads = []
    call_count = 0

    def handle(request):
        nonlocal call_count
        if request.method == "GET":
            return _json_resp({"data": [{"id": "gpt-4o-mini"}]})
        body = json.loads(request.content)
        seen_payloads.append(body)
        call_count += 1
        # First model call invokes mock tool; second call produces final text
        if call_count == 1:
            return _json_resp(
                {
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup_refund_policy",
                                            "arguments": '{"order_id":"O-1001"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10},
                }
            )
        return _json_resp(
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "role": "assistant",
                            "content": "根据退款政策与工具查证，订单 O-1001 支持 7 天无理由退款。",
                        },
                    }
                ],
                "usage": {"prompt_tokens": 40, "completion_tokens": 15},
            }
        )

    monkeypatch.setattr(httpx, "HTTPTransport", lambda *, retries: httpx.MockTransport(handle))
    svc.connect(owner_id, ConnectionChange(api_key=KEY_B, provider="openai", expected_generation=0))
    ver = svc.publish(
        owner_id,
        PublishVersion(
            name="带知识与工具的客服",
            system_prompt="你是售后助手，先核对政策与工具。",
            model="gpt-4o-mini",
            provider="openai",
            knowledge_snippets=[
                KnowledgeSnippet(
                    id="kb-refund",
                    title="退款规则",
                    content="七天内未拆封订单支持全额退款。",
                ),
                KnowledgeSnippet(
                    id="kb-shipping",
                    title="物流说明",
                    content="默认顺丰次日达。",
                ),
            ],
            mock_tools=[
                MockTool(
                    name="lookup_refund_policy",
                    description="查询订单是否满足退款条件",
                    parameters_schema={
                        "type": "object",
                        "properties": {"order_id": {"type": "string"}},
                    },
                    mock_response={"eligible": True, "window_days": 7},
                )
            ],
        ),
    )
    assert ver["knowledge_count"] == 1 + 1 and ver["tools_count"] == 1
    assert retrieve_snippets(
        [{"id": "kb-refund", "title": "退款规则", "content": "七天内全额退款"}], "我想申请退款"
    )[0]["id"] == "kb-refund"

    tool_events = []
    chat = chats.send(
        owner_id,
        SendTurn(
            request_id=uuid4(),
            session_id=uuid4(),
            version_id=ver["id"],
            text="订单 O-1001 可以申请退款吗？",
            expected_turns=0,
        ),
        on_tool_event=tool_events.append,
    )
    turn = chat["turns"][0]
    assert turn["status"] == "received"
    assert turn["retrieved_ids"] == ["kb-refund"]
    assert turn["tool_calls"][0]["name"] == "lookup_refund_policy"
    assert turn["tool_calls"][0]["mock_response"] == {"eligible": True, "window_days": 7}
    assert turn["usage"] == {"input_tokens": 60, "output_tokens": 25}
    assert len(tool_events) == 1
    # System prompt injected matched knowledge snippet
    assert "[kb-refund]" in seen_payloads[0]["messages"][0]["content"]
    assert seen_payloads[0]["tools"][0]["function"]["name"] == "lookup_refund_policy"

    # A03 Hosted Faults: http_429 does NOT call model (not_sent=True, 0 tokens)
    before_calls = call_count
    fault_429 = chats.send(
        owner_id,
        SendTurn(
            request_id=uuid4(),
            session_id=uuid4(),
            version_id=ver["id"],
            text="测试 429 模拟故障",
            expected_turns=0,
        ),
        batch=True,
        fault="http_429",
    )
    assert call_count == before_calls
    t429 = fault_429["turns"][0]
    assert t429["status"] == "failed" and t429["code"] == "hosted_simulated_429"
    assert t429["not_sent"] is True and t429["accounted_tokens"] == 0

    # A03 Hosted Faults: truncated_response calls once, keeps usage, marks length + code
    fault_trunc = chats.send(
        owner_id,
        SendTurn(
            request_id=uuid4(),
            session_id=uuid4(),
            version_id=ver["id"],
            text="测试响应截断",
            expected_turns=0,
        ),
        batch=True,
        fault="truncated_response",
    )
    t_trunc = fault_trunc["turns"][0]
    assert t_trunc["status"] == "failed"
    assert t_trunc["finish"] == "length"
    assert t_trunc["code"] == "hosted_simulated_truncated"
    assert t_trunc["usage"] == {"input_tokens": 40, "output_tokens": 15}

    # Condition projection & compare_external_faults support hosted fault comparisons
    base_manifest = {
        "adapter_type": ver["adapter_type"],
        "target_version_id": ver["id"],
        "repetitions": 1,
        "seed": 0,
        "limits": {"concurrency": 2},
        "evaluation": {"evaluator": "hosted-v1"},
        "target": {
            "config_hash": ver["config_hash"],
            "provider": "custom",
            "model_requested": "qwen2.5:7b",
            "hosted": {
                "temperature": 0.2,
                "max_output_tokens": 512,
                "base_url": "http://127.0.0.1:11434/v1",
            },
            "retrieval": {"mode": "not_applicable", "documents": []},
            "tools": [],
        },
        "cases": [{"case_key": "HA-1", "content_hash": "b" * 64}],
        "credential_generation": 1,
    }
    normal_report = {
        "target": {"target_id": ver["target_id"]},
        "run": {"run_id": "r-norm", "manifest": base_manifest, "budget": {"agent_microusd": 0}},
        "executions": [
            {
                "execution_id": "e1",
                "case_key": "HA-1",
                "case_hash": "b" * 64,
                "repeat_no": 1,
                "status": "passed",
                "output": {"hosted_receipt": {"turns": [{"status": "received"}]}},
                "assertions": [],
                "evidence_integrity": {"complete": True},
            }
        ],
    }
    fault_report = {
        "target": {"target_id": ver["target_id"]},
        "run": {
            "run_id": "r-fault",
            "manifest": {**base_manifest, "external_fault": "http_429", "external_fault_turn": 1},
            "budget": {"agent_microusd": 0},
        },
        "executions": [
            {
                "execution_id": "e2",
                "case_key": "HA-1",
                "case_hash": "b" * 64,
                "repeat_no": 1,
                "status": "error",
                "output": {
                    "hosted_receipt": {
                        "turns": [
                            {
                                "status": "failed",
                                "code": "hosted_simulated_429",
                                "simulated_fault": "http_429",
                            }
                        ]
                    }
                },
                "assertions": [],
                "evidence_integrity": {"complete": True},
            }
        ],
    }
    proj = condition_projection(normal_report, external_contract_field="contract_hash")
    assert proj["model"]["base_url"] == "http://127.0.0.1:11434/v1"
    pair = compare_external_faults(normal_report, fault_report)
    assert pair["conditions_match"] is True
    assert pair["fault"] == "http_429"
    assert pair["pairs"][0]["fault"]["transport_kind"] == "hosted_simulated_429"
    assert pair["pairs"][0]["fault"]["fault_turn"] == 1
