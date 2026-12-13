"""Hosted Agent and trial-card controls with a synthetic provider."""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr, ValidationError
from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.copilot import tasks
from app.copilot.service import CopilotService
from app.core.config import Settings
from app.core.deployment import execution_fingerprint
from app.core.roles import basic_route
from app.evaluation.engine import Evidence
from app.executors.runner import run_execution
from app.guidance.service import catalog
from app.hosted import provider
from app.hosted.cases import json_result, save_case
from app.hosted.conversations import HostedConversations
from app.hosted.schemas import (
    ConnectionChange,
    PublishVersion,
    QuickTestVersion,
    RevokeConnection,
    SaveCase,
    SendTurn,
)
from app.hosted.service import HostedService
from app.hosted.vault import cipher
from app.models import AssertionResult, HostedConnection, ModelCallPolicy, User
from app.schemas.copilot import CopilotAsk, CopilotCreate
from app.schemas.readiness import OperationReadiness, ReadinessReport
from app.schemas.workflow import CommitPlan
from app.services.readiness import observation
from app.workbench.service import WorkbenchService
from app.workbench.trials import PreviewTrial, SuggestTrial, TrialCards
from app.workbench.workflow import WorkflowService
from operations.workers import snapshot

INTEGRATION = pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="disposable MySQL")
PERSONAL = "control-personal-key-for-mock-only"
ROTATED = "control-replacement-key-for-mock-only"
PLATFORM = "control-platform-key-excluded"


def test_basic_account_can_reach_exact_hosted_routes():
    def request(method, path):
        return SimpleNamespace(method=method, scope={"route": SimpleNamespace(path=path)})

    assert basic_route(request("PUT", "/api/v1/hosted-agents/connection"))
    assert basic_route(request("POST", "/api/v1/hosted-agents/quick-test"))
    assert not basic_route(request("POST", "/api/v1/trial-cards/approve"))
    assert basic_route(request("GET", "/api/v1/hosted-agents/chats/{identifier}"))
    assert not basic_route(request("GET", "/api/v1/hosted-agents/connection"))
    assert not basic_route(request("POST", "/api/v1/hosted-agents/arbitrary"))


def test_worker_snapshot_can_read_same_vault_and_distinguish_configuration(tmp_path):
    key = Fernet.generate_key().decode()
    settings = Settings(_env_file=None, hosted_model_encryption_key=SecretStr(key))
    _, env_file = snapshot(tmp_path, settings)
    worker = Settings(_env_file=env_file)
    encrypted = cipher(settings).encrypt(PERSONAL.encode())
    assert cipher(worker).decrypt(encrypted).decode() == PERSONAL
    assert execution_fingerprint(worker) == execution_fingerprint(settings)
    another = worker.model_copy(
        update={"hosted_model_encryption_key": SecretStr(Fernet.generate_key().decode())}
    )
    assert execution_fingerprint(another) != execution_fingerprint(worker)


def test_provider_uses_fixed_routes_and_sanitizes_transport_errors(monkeypatch):
    observed = []

    def handle(request):
        observed.append((request.method, str(request.url), request.content))
        assert request.headers["authorization"] == "Bearer " + PERSONAL
        if request.method == "GET":
            return httpx.Response(
                200,
                stream=httpx.ByteStream(
                    b'{"data":[{"id":"deepseek-test"},{"id":"Qwen/Qwen2-7B"},{"id":"skip space"}]}'
                ),
            )
        assert PERSONAL not in request.content.decode()
        raise httpx.ReadTimeout(PERSONAL)

    def transport(*, retries):
        assert retries == 0
        return httpx.MockTransport(handle)

    monkeypatch.setattr(httpx, "HTTPTransport", transport)
    assert provider.models(PERSONAL) == ["Qwen/Qwen2-7B", "deepseek-test"]
    with pytest.raises(AgentError) as unknown:
        provider.complete(
            PERSONAL,
            {
                "provider": "deepseek",
                "model_requested": "deepseek-test",
                "hosted": {"max_output_tokens": 64, "temperature": 0},
            },
            [{"role": "user", "content": "check"}],
            1,
        )
    assert unknown.value.code == "hosted_receipt_unknown" and PERSONAL not in str(unknown.value)
    assert [method + " " + url for method, url, _ in observed] == [
        "GET https://api.deepseek.com/models",
        "POST https://api.deepseek.com/chat/completions",
    ]
    assert json.loads(observed[1][2])["thinking"] == {"type": "disabled"}


def test_connection_change_accepts_catalog_provider():
    body = ConnectionChange(
        api_key=PERSONAL, provider="dashscope", expected_generation=1
    )
    assert body.provider == "dashscope"
    assert ConnectionChange(
        api_key=PERSONAL, provider="阿里云百炼", expected_generation=1
    ).provider == "dashscope"
    with pytest.raises(ValidationError):
        ConnectionChange(
            api_key=PERSONAL, provider="https://example.invalid", expected_generation=1
        )


@pytest.mark.parametrize(
    ("provider_id", "model", "origin", "path"),
    [
        ("anthropic", "claude-sonnet-test", "https://api.anthropic.com/v1", "/messages"),
        (
            "gemini", "gemini-test",
            "https://generativelanguage.googleapis.com/v1beta/openai", "/chat/completions",
        ),
        ("openai", "gpt-5-test", "https://api.openai.com/v1", "/chat/completions"),
        ("openai", "o3-test", "https://api.openai.com/v1", "/chat/completions"),
    ],
)
def test_personal_provider_requests_follow_the_vendor_protocol(
    monkeypatch, provider_id, model, origin, path
):
    def handle(request):
        if provider_id == "anthropic":
            assert request.headers["x-api-key"] == PERSONAL
            assert request.headers["anthropic-version"] == "2023-06-01"
            assert "authorization" not in request.headers
        else:
            assert request.headers["authorization"] == f"Bearer {PERSONAL}"
        if request.method == "GET":
            assert str(request.url) == origin + "/models"
            result = {"data": [{"id": model}]}
        else:
            assert str(request.url) == origin + path and PERSONAL.encode() not in request.content
            body = json.loads(request.content)
            assert body["model"] == model and body["stream"] is False
            if provider_id == "anthropic":
                assert body["system"] == "Use short answers."
                assert body["messages"] == [{"role": "user", "content": "check"}]
                assert body["max_tokens"] == 80 and "temperature" not in body
                result = {
                    "content": [{"type": "text", "text": "ok"}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                }
            else:
                limit = "max_completion_tokens" if provider_id == "openai" else "max_tokens"
                quoted_role = "developer" if provider_id == "openai" else "system"
                assert body[limit] == 80 and body["messages"][0]["role"] == quoted_role
                assert ("temperature" in body) == (provider_id == "gemini")
                result = {
                    "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                }
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(result).encode()))

    monkeypatch.setattr(httpx, "HTTPTransport", lambda **_: httpx.MockTransport(handle))
    assert provider.models(PERSONAL, provider_id) == [model]
    outcome = provider.complete(
        PERSONAL,
        {"provider": provider_id, "model_requested": model,
         "hosted": {"max_output_tokens": 80, "temperature": 0.2}},
        [{"role": "system", "content": "Use short answers."}, {"role": "user", "content": "check"}],
        5,
    )
    assert outcome == {
        "status": "received", "reply": "ok", "finish": "stop",
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


@pytest.mark.parametrize(
    ("operator", "receipt"), [
        ("openai", {
            "choices": [{"message": {"content": None}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 80},
        }),
        ("anthropic", {
            "content": [], "stop_reason": "max_tokens",
            "usage": {"input_tokens": 10, "output_tokens": 80},
        }),
    ],
)
def test_truncation_with_empty_answer_preserves_known_usage(monkeypatch, operator, receipt):
    monkeypatch.setattr(provider, "request", lambda *args, **kwargs: receipt)
    result = provider.complete(
        PERSONAL,
        {"provider": operator, "model_requested": "synthetic-model",
         "hosted": {"max_output_tokens": 80, "temperature": None}},
        [{"role": "user", "content": "check"}],
        5,
    )
    assert result == {
        "status": "failed", "code": "hosted_reply_truncated",
        "usage": {"input_tokens": 10, "output_tokens": 80},
    }


@INTEGRATION
def test_manual_model_catalog_only_falls_back_on_unavailable_metadata(context, monkeypatch):
    def metadata(request):
        assert request.method == "GET"
        assert request.headers["authorization"] == f"Bearer {ROTATED}"
        return httpx.Response(status)

    monkeypatch.undo()
    monkeypatch.setattr(httpx, "HTTPTransport", lambda **_: httpx.MockTransport(metadata))
    body = ConnectionChange(api_key=ROTATED, provider="阿里云百炼", expected_generation=0)
    status = 401
    with pytest.raises(AgentError) as exc:
        context.service.connect(context.owner, body)
    assert exc.value.code == "hosted_provider_credential"
    assert [row["provider"] for row in context.service.overview(context.owner)["connections"]] == [
        "deepseek"
    ]
    status = 405
    result = context.service.connect(context.owner, body)
    assert result["provider"] == "dashscope" and result["catalog"] == "manual"
    assert result["models"] == [] and ROTATED not in json.dumps(result)
    version = context.service.publish(
        context.owner,
        PublishVersion(
            name="合成用例",
            model="qwen-plus",
            provider="dashscope",
            system_prompt="Respond briefly.",
        ),
    )
    assert version["provider"] == "dashscope" and version["runnable"]
    assert context.service.detail(context.owner, context.version["id"])["runnable"]
    with pytest.raises(AgentError) as secret:
        context.service.publish(
            context.owner,
            PublishVersion(
                name="误填", model=ROTATED, provider="dashscope", system_prompt="Respond briefly."
            ),
        )
    assert secret.value.code == "hosted_sensitive_text"


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("小狐狸怎么运行用例？", None),
        ("请告诉我如何运行 T13-N010。", None),
        ("帮我运行 T13-N010，但先不要运行", None),
        ("能不能帮我跑一下T13-N010？", "run"),
        ("帮我找一条预约用例并运行", "suggest"),
        ("运行 T13-N010 的入口在哪？", "suggest"),
        ("小狐狸，帮我用版本 95 运行当前用例。", "run"),
        ("帮我运行 T13-N010，先不执行，我还在准备。", None),
        ("帮我运行 T13-N010 以外的用例", None),
        ("帮我推荐测试用例", "suggest"),
        ("把这段对话保存为用例，期望包含「订单号」", "save_case"),
        ("把这段对话保存为用例，期望包含「订单号」。先不保存。", None),
    ],
)
def test_copilot_task_intent(question, expected):
    assert tasks.intent(question) == expected


@pytest.mark.parametrize(
    ("question", "should_run"),
    [
        ("运行选中用例", True),
        ("执行选中的测试用例。", True),
        ("小狐狸，帮我运行所选用例", True),
        ("请用版本 95 运行当前选中的用例", True),
        ("怎么运行选中用例？", False),
        ("运行选中用例的入口在哪？", False),
        ("先别运行选中用例", False),
    ],
)
def test_selected_case_run_requires_an_explicit_instruction(question, should_run):
    request = tasks.task_request(question)
    if should_run:
        assert request and request.kind == "run" and request.current_case
    else:
        assert request is None


def test_compat_operator_uses_fixed_origin_and_omits_deepseek_fields(monkeypatch):
    observed = []

    def handle(request):
        observed.append((str(request.url), json.loads(request.content)))
        return httpx.Response(
            200,
            stream=httpx.ByteStream(
                b'{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}],'
                b'"usage":{"prompt_tokens":3,"completion_tokens":1}}'
            ),
        )

    monkeypatch.setattr(httpx, "HTTPTransport", lambda **_: httpx.MockTransport(handle))
    result = provider.complete(
        PERSONAL,
        {
            "provider": "dashscope",
            "model_requested": "qwen-plus",
            "hosted": {"max_output_tokens": 64, "temperature": 0},
        },
        [{"role": "user", "content": "check"}],
        8,
    )
    assert result["reply"] == "ok"
    url, body = observed[0]
    assert url == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    assert "thinking" not in body
    with pytest.raises(AgentError) as rejected:
        provider.complete(
            PERSONAL,
            {
                "provider": "https://example.invalid",
                "model_requested": "qwen-plus",
                "hosted": {"max_output_tokens": 64, "temperature": 0},
            },
            [{"role": "user", "content": "check"}],
            8,
        )
    assert rejected.value.code == "hosted_provider_rejected"


@pytest.mark.parametrize(
    ("text", "value", "verdict"),
    [
        ('{"items":[{"ready":true}]}', True, "passed"),
        ('{"items":[{"ready":1}]}', True, "failed"),
        ('{"items":[{"ready":true,"ready":true}]}', True, "failed"),
        ('{"items":[{"ready":true}],"extra":NaN}', True, "failed"),
        ('{"items":[{"ready":true}],"extra":1e999}', True, "failed"),
        ('{"items":[{"ready":"\\ud800"}]}', True, "failed"),
        ('{"items":[]}', True, "failed"),
        (None, True, "inconclusive"),
    ],
)
def test_json_reply_requires_valid_json_exact_value_and_complete_reply(text, value, verdict):
    bundle = Evidence(str(uuid4()), {}, {}, {"assistant_text": text}, [], True, [], [])
    spec = {"type": "reply_json_equals", "path": ["items", 0, "ready"], "value": value}
    assert json_result(spec, bundle)["verdict"] == verdict


class PlanMemory(dict):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def set(self, key, value, *, ex):
        assert ex == 90
        self[key] = value


@pytest.fixture
def context(monkeypatch):
    from test_database import disposable_database, migrate

    with disposable_database("T17H") as engine:
        migrate(engine)
        with Session(engine) as db, db.begin():
            users = [
                User(
                    username=n,
                    password_hash="unused-in-integration",
                    role="user",
                    model_calls_enabled=True,
                )
                for n in ("control-hosted-one", "control-hosted-two")
            ]
            db.add_all(users)
            db.get(ModelCallPolicy, 1).enabled = True
            db.flush()
            owner, second = [row.id for row in users]
        settings = Settings().model_copy(
            update={
                "mysql_database": engine.url.database,
                "hosted_model_encryption_key": SecretStr(Fernet.generate_key().decode()),
                "deepseek_api_key": SecretStr(PLATFORM),
                "executor_allow_paid_model_calls": False,
                "executor_agent_budget_unlimited": False,
                "executor_agent_budget_usd": 0,
            }
        )
        provider_calls = []

        def available(key, operator_id="deepseek", **_kw):
            assert key in (PERSONAL, ROTATED)
            return [{"deepseek": "deepseek-test", "anthropic": "claude-sonnet-test"}[operator_id]]

        def complete(key, version, messages, timeout, **_kw):
            assert key in (PERSONAL, ROTATED)
            assert key not in str(messages) and PLATFORM not in str(messages)
            assert version["model_requested"] == {
                "deepseek": "deepseek-test", "anthropic": "claude-sonnet-test"
            }[version["provider"]]
            assert 0 < timeout <= provider.TIMEOUT
            provider_calls.append((key, messages))
            if messages[-1]["content"] == "模拟丢回执":
                raise provider.error("hosted_receipt_unknown")
            reply = (
                '{"decision":"ready"}'
                if messages[-1]["content"] == "输出 JSON"
                else f"需要提供订单号。{key}"
            )
            return {
                "status": "received",
                "reply": reply,
                "finish": "stop",
                "usage": {"input_tokens": 21, "output_tokens": 8},
            }

        monkeypatch.setattr(provider, "models", available)
        monkeypatch.setattr(provider, "complete", complete)
        service = HostedService(engine, settings)
        assert (
            service.connect(owner, ConnectionChange(api_key=PERSONAL, expected_generation=0))[
                "key_suffix"
            ]
            == PERSONAL[-4:]
        )
        version = service.publish(
            owner,
            PublishVersion(
                name="订单问答",
                system_prompt="需要先核对订单号。",
                model="deepseek-test",
            ),
        )
        yield SimpleNamespace(
            engine=engine,
            settings=settings,
            owner=owner,
            second=second,
            service=service,
            version=version,
            calls=provider_calls,
            chat=HostedConversations(engine, settings),
        )


def turn(ctx, text, *, session_id=None, expected_turns=0):
    return SendTurn(
        session_id=session_id or uuid4(),
        request_id=uuid4(),
        version_id=ctx.version["id"],
        text=text,
        expected_turns=expected_turns,
    )


@INTEGRATION
def test_quick_test_is_owner_scoped_and_reuses_its_version_without_platform_approval(context):
    c = context
    with Session(c.engine) as db, db.begin():
        db.get(User, c.owner).model_calls_enabled = False
        db.get(ModelCallPolicy, 1).enabled = False
    body = QuickTestVersion(model="deepseek-test", expected_generation=1)
    first = c.service.quick_test(c.owner, body)
    assert first["name"] == "个人模型测试" and first["runnable"]
    assert c.service.quick_test(c.owner, body)["id"] == first["id"]
    assert c.calls == []
    with pytest.raises(AgentError) as other:
        c.service.quick_test(c.second, body)
    assert other.value.code == "hosted_key_missing"
    received = c.chat.send(
        c.owner, turn(c, "查询订单").model_copy(update={"version_id": first["id"]})
    )
    assert received["turns"][0]["status"] == "received" and c.calls[0][0] == PERSONAL
    c.service.connect(c.owner, ConnectionChange(api_key=ROTATED, expected_generation=1))
    with pytest.raises(AgentError) as stale:
        c.service.quick_test(c.owner, body)
    assert stale.value.code == "hosted_key_changed"
    assert c.service.quick_test(c.owner, body.model_copy(update={"expected_generation": 2}))[
        "id"
    ] == first["id"]


@INTEGRATION
def test_owned_key_rotation_and_original_unknown_receipt(context):
    c = context
    with Session(c.engine) as db:
        row = db.get(HostedConnection, (c.owner, "deepseek"))
        assert PERSONAL not in row.ciphertext and row.generation == 1
    assert c.service.overview(c.second)["versions"] == []
    with pytest.raises(AgentError, match="找不到"):
        c.service.detail(c.second, c.version["id"])
    fresh = turn(c, "查询订单")
    original = c.chat.send(c.owner, fresh)
    assert c.chat.send(c.owner, fresh) == original
    assert len(c.calls) == 1 and PERSONAL not in json.dumps(original)
    with pytest.raises(AgentError) as conflict:
        c.chat.send(c.owner, fresh.model_copy(update={"text": "不同输入"}))
    assert conflict.value.code == "hosted_receipt_conflict"
    with pytest.raises(AgentError, match="找不到"):
        c.chat.read(c.second, original["id"])
    unknown = turn(c, "模拟丢回执", session_id=fresh.session_id, expected_turns=1)
    response = c.chat.send(c.owner, unknown)
    assert response["turns"][-1]["status"] == "unknown"
    assert c.chat.send(c.owner, unknown) == response
    with pytest.raises(AgentError) as blocked:
        c.chat.send(c.owner, turn(c, "继续", session_id=fresh.session_id, expected_turns=2))
    assert blocked.value.code == "hosted_receipt_blocked"
    c.service.connect(c.owner, ConnectionChange(api_key=ROTATED, expected_generation=1))
    assert c.service.detail(c.owner, c.version["id"])["config_hash"] == c.version["config_hash"]
    assert len(c.calls) == 2
    c.chat.send(c.owner, turn(c, "输出 JSON"))
    assert c.calls[-1][0] == ROTATED and len(c.calls[-1][1]) == 2
    c.service.revoke(c.owner, RevokeConnection(expected_generation=2))
    with pytest.raises(AgentError) as missing:
        c.chat.send(c.owner, turn(c, "再发"))
    assert missing.value.code == "hosted_key_missing" and len(c.calls) == 3


def trial_workflow(c):
    async def readiness(_):
        required = ["api", "mysql", "schema", "redis", "worker", "dispatcher"]
        unavailable = ["checkpoints", "version", "credential", "executor_budget"]
        checks = [
            observation(
                key,
                key,
                "ready" if key in required else "blocked",
                "control",
                "synthetic readiness",
                "control",
                observed_mode="real_provider",
            )
            for key in required + unavailable
        ]
        now = datetime.now(UTC)
        return ReadinessReport(
            checked_at=now,
            expires_at=now + timedelta(seconds=60),
            checks=checks,
            operations=[
                OperationReadiness(
                    id="batch",
                    label="batch",
                    status="blocked",
                    required_checks=required + unavailable,
                    blockers=unavailable,
                    note="synthetic readiness only",
                    destination="/workbench",
                )
            ],
        )

    workflow = WorkflowService(c.engine, c.settings, readiness=readiness)
    memory = PlanMemory()
    workflow.client = lambda: memory
    return workflow, memory


def private_case(c, text):
    return save_case(
        c.engine,
        c.settings,
        c.owner,
        SaveCase(
            request_id=uuid4(),
            version_id=c.version["id"],
            title="输出 JSON 验证",
            turns=[text],
            assertions=[
                {"type": "reply_json_equals", "path": ["decision"], "value": "ready"},
            ],
        ),
    )


@INTEGRATION
def test_trial_same_approved_plan_runs_once_and_persists_rule_evidence(context):
    c = context
    with Session(c.engine) as db, db.begin():
        db.get(User, c.owner).model_calls_enabled = False
        db.get(ModelCallPolicy, 1).enabled = False
    c.service.connect(
        c.owner, ConnectionChange(api_key=ROTATED, provider="anthropic", expected_generation=0)
    )
    c.version = c.service.quick_test(
        c.owner,
        QuickTestVersion(model="claude-sonnet-test", provider="anthropic", expected_generation=1),
    )
    case = private_case(c, "输出 JSON")
    visible = WorkbenchService(c.engine, c.settings)
    assert case["id"] in {row["id"] for row in visible.cases(c.owner)["items"]}
    assert case["id"] not in {row["id"] for row in visible.cases(c.second)["items"]}
    workflow, _ = trial_workflow(c)
    cards = TrialCards(workflow)
    suggestion = cards.suggest(
        c.owner, SuggestTrial(goal="验证输出 JSON", version_id=c.version["id"])
    )
    assert suggestion["recommended"] == [case["id"]]
    preview = asyncio.run(
        cards.preview(
            c.owner,
            PreviewTrial(
                goal="验证输出 JSON",
                version_id=c.version["id"],
                request_id=uuid4(),
                case_ids=[case["id"]],
            ),
        )
    )
    assert preview["ready"] and c.calls == []
    approval = CommitPlan(plan_id=preview["plan_id"], request_id=preview["request_id"])
    with pytest.raises(AgentError) as separate:
        asyncio.run(workflow.commit(c.owner, approval))
    assert separate.value.code == "trial_approval_required"
    with pytest.raises(AgentError):
        asyncio.run(workflow.commit(c.second, approval, trial_approved=True))
    assert workflow.resolve_trial(c.owner, approval)["state"] == "pending"
    first = asyncio.run(workflow.commit(c.owner, approval, trial_approved=True))
    assert c.calls == []
    replay = asyncio.run(workflow.commit(c.owner, approval, trial_approved=True))
    assert first["run_id"] == replay["run_id"] and replay["receipt_reused"]
    from app.executors.service import RunService

    run = RunService(c.engine, c.settings).read(c.owner, first["run_id"])
    assert run["manifest"]["workflow"]["trial"]["approved_by"] == c.owner
    assert run["manifest"]["roles"]["agent"]["provider"] == "anthropic"
    assert PERSONAL not in json.dumps(run) and PLATFORM not in json.dumps(run)
    identifier = run["executions"][0]["execution_id"]
    assert RunService(c.engine, c.settings).can_consume(identifier)
    stale = {**run["manifest"], "evaluation": {"version": "retired"}}
    assert not RunService(c.engine, c.settings).configuration_matches(stale, owner=c.owner)
    assert run_execution(c.engine, None, c.settings, identifier)["status"] == "passed"
    assert run_execution(c.engine, None, c.settings, identifier) == {"claimed": False}
    result = cards.result(c.owner, first["run_id"])
    assert result["terminal"] and result["items"][0]["status"] == "passed"
    assert workflow.resolve_trial(c.owner, approval)["state"] == "created"
    assert len(c.calls) == 1
    with Session(c.engine) as db:
        assert list(db.scalars(select(AssertionResult.verdict))) == ["passed", "passed"]

    from app.copilot.execution_analysis import execution_evidence
    from app.reports.service import ReportService

    reports = ReportService(c.engine, c.settings)
    comparison = reports.comparison(c.owner, first["run_id"], first["run_id"])
    assert comparison["conditions_match"], comparison["checks"]
    assert comparison["reliability_rate_delta"] == 0.0
    with Session(c.engine) as db, db.begin():
        db.get(User, c.owner).role = "operator"
    analysis = execution_evidence(c.engine, c.owner, first["run_id"], identifier)
    assert analysis["complete"], analysis["gaps"]
    assert analysis["business"] == {
        "kind": "hosted",
        "status": "not_applicable",
        "turns": 1,
        "received": 1,
        "unknown": 0,
    }
    assert len(c.calls) == 1


@INTEGRATION
def test_copilot_message_runs_once_and_reopens_the_same_receipt(context, monkeypatch):
    c = context
    workflow, _ = trial_workflow(c)
    monkeypatch.setattr(tasks, "WorkflowService", lambda *_: workflow)
    with Session(c.engine) as database, database.begin():
        database.get(User, c.owner).role = "operator"
    case = private_case(c, "输出 JSON")
    redis = Redis.from_url(c.settings.redis_url, socket_timeout=5)
    copilot = CopilotService(c.engine, redis, c.settings)
    created = copilot.create(
        c.owner, "control-browser",
        CopilotCreate(page="workbench", request_id=uuid4(), catalog_hash=catalog()[1]),
    )
    sid = created["session_id"]
    body = CopilotAsk(
        request_id=uuid4(), context_hash=created["context_hash"],
        question=f"帮我运行 {case['case_key']}",
    )
    try:
        first = copilot.ask(c.owner, "control-browser", sid, body)
        assert "task" in first, (first.get("error_code"), first.get("error"))
        assert first["task"]["state"] == "queued" and first["calls"] == [] and c.calls == []
        assert "task_operation" not in first
        assert copilot.ask(c.owner, "control-browser", sid, body)["task"] == first["task"]
        with pytest.raises(AgentError) as conflict:
            changed = body.model_copy(update={"question": "帮我运行 T13-N010"})
            copilot.ask(c.owner, "control-browser", sid, changed)
        assert conflict.value.code == "copilot_request_conflict"
        with pytest.raises(AgentError):
            copilot.read_turn(c.second, "control-browser", sid, body.request_id)
        identifier = first["task"]["items"][0]["id"]
        assert run_execution(c.engine, None, c.settings, identifier)["status"] == "passed"
        done = copilot.read_turn(c.owner, "control-browser", sid, body.request_id)["task"]
        assert done["state"] == "completed" and not done["active"] and len(c.calls) == 1
        assert done["run_id"] == first["task"]["run_id"]
        assert done["items"][0]["status"] == "passed"
    finally:
        redis.delete(copilot.key(sid), copilot.turn_key(sid, body.request_id),
                     copilot.key(sid) + ":history")
        redis.close()


@INTEGRATION
def test_copilot_recovers_saved_case_after_response_is_interrupted(context, monkeypatch):
    c = context
    with Session(c.engine) as database, database.begin():
        database.get(User, c.owner).role = "operator"
    chat = c.chat.send(c.owner, turn(c, "查询订单"))
    redis = Redis.from_url(c.settings.redis_url, socket_timeout=5)
    copilot = CopilotService(c.engine, redis, c.settings)
    created = copilot.create(
        c.owner,
        "control-browser",
        CopilotCreate(page="interactive", request_id=uuid4(), catalog_hash=catalog()[1]),
    )
    sid = created["session_id"]
    body = CopilotAsk(
        request_id=uuid4(),
        context_hash=created["context_hash"],
        question="期望包含「订单号」",
        hosted_session_id=chat["id"],
    )
    start = body.model_copy(update={"request_id": uuid4(), "question": "把这段对话保存为用例"})

    def interrupted(*args):
        save_case(*args)
        raise SystemExit("simulate interruption after transaction commit")

    monkeypatch.setattr(tasks, "save_case", interrupted)
    try:
        waiting = copilot.ask(c.owner, "control-browser", sid, start)
        assert waiting["task"]["state"] == "needs_input"
        assert "检查项" in waiting["task"]["summary"]
        with pytest.raises(SystemExit):
            copilot.ask(c.owner, "control-browser", sid, body)
        first = copilot.read_turn(c.owner, "control-browser", sid, body.request_id)
        assert first["status"] == "completed" and first["task"]["state"] == "saved"
        assert copilot.ask(c.owner, "control-browser", sid, body)["task"] == first["task"]
        assert len(c.calls) == 1 and "task_operation" not in first
    finally:
        redis.delete(copilot.key(sid), copilot.turn_key(sid, body.request_id),
                     copilot.turn_key(sid, start.request_id), copilot.key(sid) + ":history")
        redis.close()


@INTEGRATION
def test_preview_binds_generation_and_expired_missing_commit_can_be_resolved(context):
    c = context
    case = private_case(c, "输出 JSON")
    workflow, plans = trial_workflow(c)
    preview = asyncio.run(
        TrialCards(workflow).preview(
            c.owner,
            PreviewTrial(
                goal="验证输出 JSON",
                version_id=c.version["id"],
                request_id=uuid4(),
                case_ids=[case["id"]],
            ),
        )
    )
    approval = CommitPlan(plan_id=preview["plan_id"], request_id=preview["request_id"])
    c.service.connect(c.owner, ConnectionChange(api_key=ROTATED, expected_generation=1))
    with pytest.raises(AgentError) as changed:
        asyncio.run(workflow.commit(c.owner, approval, trial_approved=True))
    assert changed.value.code == "run_configuration_changed" and c.calls == []
    plans.clear()
    assert workflow.resolve_trial(c.owner, approval)["state"] == "expired"


@INTEGRATION
@pytest.mark.parametrize(
    ("text", "tokens", "status", "first_code", "skip_code", "calls"),
    [
        (
            "模拟丢回执",
            30_000,
            "inconclusive",
            "hosted_receipt_unknown",
            "hosted_receipt_unknown",
            1,
        ),
        ("x" * 3000, 2000, "error", "hosted_token_limit", "trial_limit_reached", 0),
    ],
)
def test_trial_stop_condition_skips_remaining_paid_cases(
    context, text, tokens, status, first_code, skip_code, calls
):
    from app.executors.service import RunService

    c = context
    first, second = private_case(c, text), private_case(c, "输出 JSON")
    workflow, _ = trial_workflow(c)
    cards = TrialCards(workflow)
    preview = asyncio.run(
        cards.preview(
            c.owner,
            PreviewTrial(
                goal="检查停手条件",
                version_id=c.version["id"],
                request_id=uuid4(),
                case_ids=[first["id"], second["id"]],
                max_tokens=tokens,
            ),
        )
    )
    approval = CommitPlan(plan_id=preview["plan_id"], request_id=preview["request_id"])
    run_id = asyncio.run(workflow.commit(c.owner, approval, trial_approved=True))["run_id"]
    executions = RunService(c.engine, c.settings).read(c.owner, run_id)["executions"]
    assert (
        run_execution(c.engine, None, c.settings, executions[0]["execution_id"])["status"] == status
    )
    assert run_execution(c.engine, None, c.settings, executions[1]["execution_id"]) == {
        "claimed": False
    }
    assert len(c.calls) == calls
    result = cards.result(c.owner, run_id)
    assert [item["status"] for item in result["items"]] == [status, "skipped"]
    assert [item["code"] for item in result["items"]] == [first_code, skip_code]
