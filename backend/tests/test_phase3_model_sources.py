"""Phase 3 regressions for per-entry model source switching (Copilot / Booking / Refund)."""

import json
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.mysql import BIGINT, LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.agents.errors import AgentError
from app.agents.gateway import ModelGateway
from app.copilot.service import CopilotService
from app.core.config import Settings
from app.core.model_sources import (
    ModelRouteRequest,
    PersonalCallBudget,
    compatible_provider,
    filter_chat_models,
    model_options,
    normalize_saved_route,
    resolve_model_route,
    verify_continuation_route,
)
from app.guidance.service import catalog
from app.hosted.vault import cipher
from app.interactive.refund import RefundInteractionService
from app.interactive.service import InteractionService
from app.models import (
    CopilotSessionRecord,
    CopilotTurnRecord,
    HostedConnection,
    Target,
    TargetVersion,
    User,
)
from app.schemas.copilot import CopilotAsk, CopilotCreate


@compiles(BIGINT, "sqlite")
def _compile_bigint_sqlite(_element, _compiler, **_kw):
    return "INTEGER"


@compiles(LONGTEXT, "sqlite")
def _compile_longtext_sqlite(_element, _compiler, **_kw):
    return "TEXT"


class _MemLock:
    def __init__(self, owned=True):
        self._held = False
        self._owned = owned

    def acquire(self, blocking=False, **_kwargs):
        _ = blocking
        if self._held:
            return False
        self._held = True
        return True

    def owned(self):
        return self._held and self._owned

    def release(self):
        self._held = False


class _MemPipe:
    def __init__(self, redis):
        self.redis = redis
        self.ops = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def set(self, key, value, nx=False, xx=False, ex=None, keepttl=False):
        self.ops.append(("set", key, value, nx, xx, ex))
        return self

    def rpush(self, key, value):
        self.ops.append(("rpush", key, value))
        return self

    def ltrim(self, key, start, stop):
        self.ops.append(("ltrim", key, start, stop))
        return self

    def expire(self, key, ex):
        self.ops.append(("expire", key, ex))
        return self

    def execute(self):
        out = []
        for op in self.ops:
            kind = op[0]
            if kind == "set":
                _, k, v, nx, xx, ex = op
                out.append(self.redis.set(k, v, nx=nx, xx=xx, ex=ex))
            elif kind == "rpush":
                _, k, v = op
                out.append(self.redis.rpush(k, v))
            elif kind == "ltrim":
                _, k, s, e = op
                out.append(self.redis.ltrim(k, s, e))
            elif kind == "expire":
                out.append(True)
        return out


class MemRedis:
    def __init__(self):
        self.kv: dict[str, bytes] = {}
        self.hashes: dict[str, dict[bytes, bytes]] = {}
        self.lists: dict[str, list[bytes]] = {}
        self.zsets: dict[str, dict[bytes, float]] = {}
        self.locks: dict[str, _MemLock] = {}

    def get(self, key):
        return self.kv.get(key)

    def exists(self, *keys):
        return sum(1 for k in keys if k in self.kv or k in self.hashes or k in self.lists)

    def set(self, key, value, ex=None, nx=False, xx=False, keepttl=False):
        _ = (ex, keepttl)
        if nx and key in self.kv:
            return False
        if xx and key not in self.kv:
            return False
        self.kv[key] = value.encode() if isinstance(value, str) else value
        return True

    def delete(self, *keys):
        for k in keys:
            self.kv.pop(k, None)
            self.hashes.pop(k, None)
            self.lists.pop(k, None)
        return len(keys)

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def rpush(self, key, *values):
        bucket = self.lists.setdefault(key, [])
        for val in values:
            bucket.append(val.encode() if isinstance(val, str) else val)
        return len(bucket)

    def lrange(self, key, start, end):
        items = self.lists.get(key, [])
        length = len(items)
        if start < 0:
            start = max(0, length + start)
        if end < 0:
            end = length + end
        return items[start : end + 1] if end >= start else []

    def ltrim(self, key, start, end):
        sliced = self.lrange(key, start, end)
        self.lists[key] = list(sliced)
        return True

    def zadd(self, key, mapping):
        z = self.zsets.setdefault(key, {})
        for member, score in mapping.items():
            m = member.encode() if isinstance(member, str) else member
            z[m] = score
        return len(mapping)

    def lock(self, name, timeout=30, blocking_timeout=0, thread_local=False):
        _ = (timeout, blocking_timeout, thread_local)
        return self.locks.setdefault(name, _MemLock())

    def pipeline(self):
        return _MemPipe(self)

    def scan_iter(self, match=None):
        import fnmatch

        pat = match or "*"
        for k in list(self.kv):
            if fnmatch.fnmatch(k, pat):
                yield k

    def eval(self, script, numkeys, *args):
        _ = (script, numkeys)
        key = args[0]
        if len(args) == 2 and key in self.kv:
            raw = self.kv[key].decode()
            if raw == str(args[1]):
                self.kv.pop(key, None)
                return 1
            return 0
        # Refund atomic script: KEYS[1]=meta, KEYS[2]=receipt, token=ARGV[1], m=ARGV[2], r=ARGV[3]
        if len(args) >= 5 and numkeys == 2:
            meta_k, receipt_k, token, meta_json, receipt_json = args[:5]
            cur = json.loads(self.kv.get(meta_k) or b"{}")
            if not cur.get("inflight") or cur["inflight"].get("token") != token:
                return 0
            self.kv[meta_k] = meta_json.encode()
            self.kv[receipt_k] = receipt_json.encode()
            return 1
        return 1


def _sqlite_engine():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _compat(dbapi_conn, _record):
        dbapi_conn.create_collation("utf8mb4_bin", lambda a, b: (a > b) - (a < b))

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _ddl(conn, cursor, statement, parameters, context, executemany):
        if "CURRENT_TIMESTAMP(6)" in statement:
            statement = statement.replace("CURRENT_TIMESTAMP(6)", "CURRENT_TIMESTAMP")
        return statement, parameters

    for tbl in (
        User.__table__,
        Target.__table__,
        TargetVersion.__table__,
        HostedConnection.__table__,
        CopilotSessionRecord.__table__,
        CopilotTurnRecord.__table__,
    ):
        tbl.create(engine, checkfirst=True)
    return engine


def _settings(**overrides):
    return Settings(
        _env_file=None,
        hosted_model_encryption_key=SecretStr(Fernet.generate_key().decode()),
        **overrides,
    )


def _encrypt(settings, owner_id, provider, generation, raw_secret):
    token = f"{owner_id}:{provider}:{generation}:{raw_secret}".encode("ascii")
    return cipher(settings).encrypt(token).decode("ascii")


def _seed_users_and_connections(engine, settings):
    u1_secret = "sk-user1-dashscope-secret-9988"
    with Session(engine) as db, db.begin():
        db.add_all(
            [
                User(id=1, username="op_one", password_hash="x", role="operator", enabled=True),
                User(id=2, username="op_two", password_hash="x", role="operator", enabled=True),
                User(id=3, username="rev_one", password_hash="x", role="reviewer", enabled=True),
                User(id=4, username="basic_one", password_hash="x", role="user", enabled=True),
            ]
        )
        db.add_all(
            [
                HostedConnection(
                    owner_id=1,
                    provider="dashscope",
                    generation=1,
                    base_url=None,
                    label="个人百炼",
                    ciphertext=_encrypt(settings, 1, "dashscope", 1, u1_secret),
                    key_suffix="9988",
                    models_json=["qwen-plus", "text-embedding-v4", "bge-reranker", "qwen-max"],
                ),
                HostedConnection(
                    owner_id=1,
                    provider="anthropic",
                    generation=1,
                    base_url=None,
                    label=None,
                    ciphertext=_encrypt(settings, 1, "anthropic", 1, "sk-ant-secret-1234"),
                    key_suffix="1234",
                    models_json=["claude-3-7-sonnet"],
                ),
                HostedConnection(
                    owner_id=1,
                    provider="custom",
                    generation=2,
                    base_url="http://127.0.0.1:11434/v1",
                    label="本地 Ollama",
                    ciphertext=_encrypt(settings, 1, "custom", 2, "sk-local-ollama-5566"),
                    key_suffix=None,
                    models_json=[],
                ),
            ]
        )
    return u1_secret


def test_model_options_filtering_cross_owner_and_role_isolation():
    engine = _sqlite_engine()
    settings = _settings(app_env="development")
    u1_secret = _seed_users_and_connections(engine, settings)

    # Filter helper drops embedding/rerank/tts/audio models.
    assert filter_chat_models(
        ["qwen-plus", "text-embedding-v4", "bge-m3", "tts-1", "gpt-4o"]
    ) == ["qwen-plus", "gpt-4o"]
    assert compatible_provider("dashscope") == (True, None)
    assert compatible_provider("anthropic")[0] is False

    # Owner 1 sees dashscope (with chat models only), custom, and incompatible anthropic.
    opts1 = model_options(engine, settings, 1, role="copilot", platform_available=True)
    raw_dump = json.dumps(opts1, ensure_ascii=False)
    assert u1_secret not in raw_dump
    assert "sk-ant" not in raw_dump
    assert opts1["default_source"] == "platform"
    assert opts1["personal"]["available"] is True
    assert opts1["personal"]["setup_route"] == "/hosted-agents"
    by_provider = {c["provider"]: c for c in opts1["personal"]["connections"]}
    assert by_provider["dashscope"]["models"] == ["qwen-plus", "qwen-max"]
    assert by_provider["dashscope"]["compatible"] is True
    assert by_provider["anthropic"]["compatible"] is False
    assert "Claude" in by_provider["anthropic"]["incompatible_reason"]
    assert by_provider["custom"]["compatible"] is True
    assert by_provider["custom"]["base_url"] == "http://127.0.0.1:11434/v1"

    # Owner 2 sees zero personal connections and cannot resolve Owner 1's provider.
    opts2 = model_options(engine, settings, 2, role="copilot", platform_available=False)
    assert opts2["personal"]["available"] is False
    assert opts2["personal"]["connections"] == []
    with pytest.raises(AgentError) as missing:
        resolve_model_route(
            engine,
            settings,
            2,
            {"source": "personal", "provider": "dashscope", "model": "qwen-plus"},
            role="copilot",
        )
    assert missing.value.code == "hosted_key_missing"

    # Reviewer role has role_restricted=True and cannot use personal credentials.
    opts_rev = model_options(engine, settings, 3, role="copilot", platform_available=True)
    assert opts_rev["personal"]["role_restricted"] is True
    assert opts_rev["personal"]["setup_route"] is None
    with pytest.raises(AgentError) as rev_err:
        resolve_model_route(
            engine,
            settings,
            3,
            {"source": "personal", "provider": "dashscope", "model": "qwen-plus"},
            role="copilot",
        )
    assert rev_err.value.code == "hosted_role_required"

    # Reject incompatible provider or non-chat model explicitly.
    with pytest.raises(AgentError) as bad_provider:
        resolve_model_route(
            engine,
            settings,
            1,
            {"source": "personal", "provider": "anthropic", "model": "claude-3-7-sonnet"},
            role="copilot",
        )
    assert bad_provider.value.code == "model_source_incompatible"
    with pytest.raises(AgentError) as bad_model:
        resolve_model_route(
            engine,
            settings,
            1,
            {"source": "personal", "provider": "dashscope", "model": "text-embedding-v4"},
            role="copilot",
        )
    assert bad_model.value.code == "model_source_incompatible"

    # Legacy saved route normalizes safely back to platform defaults.
    legacy = normalize_saved_route(None, settings, "copilot")
    assert legacy["source"] == "platform" and legacy["billing"] == "platform"


def test_personal_gateway_uses_owner_key_keeps_platform_ledger_untouched_and_never_falls_back(
    monkeypatch, tmp_path
):
    engine = _sqlite_engine()
    settings = _settings(
        deepseek_api_key=SecretStr(""),  # Platform key deliberately empty!
        model_max_retries=0,
    )
    u1_secret = _seed_users_and_connections(engine, settings)

    route = resolve_model_route(
        engine,
        settings,
        1,
        {"source": "personal", "provider": "dashscope", "model": "qwen-plus"},
        role="agent",
    )

    seen_calls = []

    class TrackingBudget:
        def __init__(self):
            self.called = False

        def reserve(self, *_args):
            self.called = True
            raise AssertionError("Platform budget must never be charged for personal route")

    class FakePersonalLLM:
        def __init__(self, **kwargs):
            seen_calls.append(kwargs)
            assert kwargs["api_key"] == u1_secret
            assert kwargs["model"] == "qwen-plus"
            assert kwargs["base_url"] == "https://dashscope.aliyuncs.com/compatible-mode/v1"
            assert kwargs["max_tokens"] == 1024

        def stream(self, _messages, stream_usage=True):
            from langchain_core.messages import AIMessageChunk

            _ = stream_usage
            yield AIMessageChunk(
                content="个人模型回复",
                usage_metadata={"input_tokens": 12, "output_tokens": 5, "total_tokens": 17},
                response_metadata={"model_name": "qwen-plus", "finish_reason": "stop"},
            )

    monkeypatch.setattr("app.agents.gateway._PersonalOpenAI", FakePersonalLLM)
    platform_budget = TrackingBudget()
    gateway = ModelGateway(
        settings, platform_budget, role="agent", audit_directory=tmp_path, route=route
    )
    msg, rec = gateway.invoke([AIMessage(content="hi")], [])
    assert msg.content == "个人模型回复"
    assert not platform_budget.called
    assert rec["model_source"] == "personal"
    assert rec["provider"] == "dashscope"
    assert rec["billing"] == "personal"
    assert rec["key_suffix"] == "9988"
    assert rec["model_requested"] == "qwen-plus"
    assert rec["estimated_peak_microusd"] is None
    audit_text = (tmp_path / f"{rec['call_id']}.json").read_text(encoding="utf-8")
    assert u1_secret not in audit_text

    # Test real _PersonalOpenAI payload sends max_tokens (not max_completion_tokens) for DashScope.
    monkeypatch.undo()
    from app.agents.gateway import _PersonalOpenAI

    seen_http = []

    def mock_handler(request):
        seen_http.append(json.loads(request.content))
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    client = httpx.Client(transport=httpx.MockTransport(mock_handler))
    p_llm = _PersonalOpenAI(
        model="qwen-plus",
        api_key=u1_secret,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        max_tokens=512,
        max_retries=0,
        http_client=client,
        http_socket_options=(),
        personal_provider="dashscope",
    )
    payload = p_llm._get_request_payload(["hello"])
    assert payload.get("max_tokens") == 512 and "max_completion_tokens" not in payload
    client.close()

    # Test real ModelGateway + _PersonalOpenAI 401 rejection -> hosted_provider_credential.
    def mock_401(request):
        _ = request
        return httpx.Response(401, json={"error": {"message": "invalid api key"}})

    monkeypatch.setattr(
        "app.agents.gateway._open_gateway_clients",
        lambda *_args: (
            httpx.Client(
                transport=httpx.MockTransport(mock_401), follow_redirects=False, trust_env=False
            ),
            None,
        ),
    )
    gateway2 = ModelGateway(
        settings, platform_budget, role="agent", audit_directory=tmp_path, route=route
    )
    with pytest.raises(AgentError) as cred_err:
        gateway2.invoke([AIMessage(content="hi")], [])
    assert cred_err.value.code == "hosted_provider_credential"
    assert not platform_budget.called

    # Also test real ModelGateway copilot SSE stream with personal DashScope route!
    copilot_route = resolve_model_route(
        engine,
        settings,
        1,
        {"source": "personal", "provider": "dashscope", "model": "qwen-plus"},
        role="copilot",
    )
    deltas = []

    def mock_copilot_sse(request):
        body = json.loads(request.content)
        assert body.get("response_format") == {"type": "json_object"}
        assert body.get("max_tokens") == 1536 and "max_completion_tokens" not in body
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'data: {"id":"c1","object":"chat.completion.chunk","model":"qwen-plus",'
                b'"choices":[{"index":0,"delta":{"role":"assistant",'
                b'"content":"{\\"facts\\":[],\\"possible_causes\\":[],\\"missing_evidence\\":[],'
                b'\\"next_steps\\":[],\\"action_ids\\":[],\\"certainty\\":\\"insufficient\\"}"},'
                b'"finish_reason":"stop"}],"usage":{"prompt_tokens":8,"completion_tokens":12,"total_tokens":20}}\n\n'
                b"data: [DONE]\n\n"
            ),
        )

    monkeypatch.setattr(
        "app.agents.gateway._open_gateway_clients",
        lambda *_args: (
            httpx.Client(
                transport=httpx.MockTransport(mock_copilot_sse),
                follow_redirects=False,
                trust_env=False,
            ),
            httpx.AsyncClient(
                transport=httpx.MockTransport(mock_copilot_sse),
                follow_redirects=False,
                trust_env=False,
            ),
        ),
    )
    gateway_copilot = ModelGateway(
        settings, platform_budget, role="copilot", audit_directory=tmp_path, route=copilot_route
    )
    c_msg, c_rec = gateway_copilot.invoke(
        [AIMessage(content="json")],
        [],
        on_delta=lambda text: deltas.append(text),
    )
    assert c_rec["billing"] == "personal" and c_rec["provider"] == "dashscope"
    assert c_rec["usage"]["input_tokens"] == 8
    assert deltas and "insufficient" in c_msg.content
    assert not platform_budget.called


def test_copilot_per_turn_model_switching_receipt_and_key_failure_isolation(
    monkeypatch, tmp_path
):
    engine = _sqlite_engine()
    settings = _settings(
        deepseek_api_key=SecretStr("sk-platform-secret-0000"),
        dev_open_model_access=True,
    )
    u1_secret = _seed_users_and_connections(engine, settings)
    redis = MemRedis()
    _, cat_hash = catalog()

    # Seed dev-open copilot ledger with balance so platform mode is enabled too.
    redis.hashes["ac:dev-open:budget:copilot"] = {b"limit": b"5000000"}

    svc = CopilotService(engine, redis, settings)
    # Use isolated temp audit directory
    invoked_routes = []

    def fake_invoke(self, messages, tools, **_kw):
        active = self._active_route()
        invoked_routes.append(
            (active.source, active.provider, active.model, active.billing)
        )
        if active.source == "personal" and active.secret_resolver:
            assert active.secret_resolver() == u1_secret
        payload_msg = next(
            m for m in reversed(messages) if m.content.lstrip().startswith("{")
        )
        payload_sources = json.loads(payload_msg.content)["source"]
        cite = payload_sources[0]["citation_key"]
        return (
            AIMessage(
                json.dumps(
                    {
                        "facts": [{"text": f"来自 {active.provider_label}。", "citations": [cite]}],
                        "possible_causes": [],
                        "missing_evidence": [],
                        "next_steps": [],
                        "action_ids": [],
                        "certainty": "limited",
                    },
                    ensure_ascii=False,
                )
            ),
            {
                "call_id": str(uuid4()),
                "role": "copilot",
                "model_source": active.source,
                "provider": active.provider,
                "provider_label": active.provider_label,
                "billing": active.billing,
                "key_suffix": active.key_suffix,
                "model_requested": active.model,
                "usage": {"input_tokens": 10, "output_tokens": 5},
                "estimated_peak_microusd": None if active.source == "personal" else 100,
                "status": "completed",
                "elapsed_ms": 10.0,
                "error_code": None,
                "prior_attempts": [],
            },
        )

    monkeypatch.setattr(ModelGateway, "invoke", fake_invoke)

    created = svc.create(
        1,
        "basic:1",
        CopilotCreate(request_id=uuid4(), page="workspace", catalog_hash=cat_hash),
    )
    sid = created["session_id"]
    chash = created["context_hash"]

    # Turn 1: Default platform route
    r1 = str(uuid4())
    t1 = svc.ask(
        1,
        "basic:1",
        sid,
        CopilotAsk(request_id=r1, context_hash=chash, question="平台怎么创建运行？"),
    )
    assert t1["status"] == "completed"
    assert t1["model_route"]["source"] == "platform"
    assert t1["model_route"]["billing"] == "platform"
    assert invoked_routes[-1] == ("platform", "deepseek", "deepseek-flash", "platform")

    # Turn 2: Same discussion switches cleanly to personal API key!
    r2 = str(uuid4())
    t2 = svc.ask(
        1,
        "basic:1",
        sid,
        CopilotAsk(
            request_id=r2,
            context_hash=chash,
            question="工作台页面还有什么按钮？",
            model_route=ModelRouteRequest(
                source="personal", provider="dashscope", model="qwen-plus"
            ),
        ),
    )
    assert t2["status"] == "completed"
    assert t2["model_route"]["source"] == "personal"
    assert t2["model_route"]["billing"] == "personal"
    assert t2["model_route"]["provider"] == "dashscope"
    assert t2["model_route"]["key_suffix"] == "9988"
    assert t2["calls"][-1]["billing"] == "personal"
    assert invoked_routes[-1] == ("personal", "dashscope", "qwen-plus", "personal")

    # Idempotency conflict: reusing r2 with different model_route must fail with 409!
    with pytest.raises(AgentError) as conflict:
        svc.ask(
            1,
            "basic:1",
            sid,
            CopilotAsk(
                request_id=r2,
                context_hash=chash,
                question="工作台页面还有什么按钮？",
                model_route=ModelRouteRequest(source="platform"),
            ),
        )
    assert conflict.value.code == "copilot_request_conflict"

    # Rotate key & verify reading saved turn r2 (and idempotent replay of r2) STILL works!
    with Session(engine) as db, db.begin():
        conn = db.get(HostedConnection, (1, "dashscope"))
        conn.generation = 2
        conn.ciphertext = _encrypt(settings, 1, "dashscope", 2, "sk-new-secret-1111")
    replayed = svc.ask(
        1,
        "basic:1",
        sid,
        CopilotAsk(
            request_id=r2,
            context_hash=chash,
            question="工作台页面还有什么按钮？",
            model_route=ModelRouteRequest(
                source="personal", provider="dashscope", model="qwen-plus"
            ),
        ),
    )
    assert replayed["model_route"]["connection_generation"] == 1
    assert replayed["calls"][-1]["model_requested"] == "qwen-plus"

    # Simulate provider rejection (401) on a new personal request: must end failed without fallback!
    def fail_401(self, *_args, **_kw):
        active = self._active_route()
        assert active.source == "personal"
        err = AgentError(
            "hosted_provider_credential",
            "个人模型密钥无效或被厂商拒绝，请前往个人模型配置修复，或手动切换为平台 DeepSeek。",
            409,
        )
        err.agent_record = {
            "call_id": str(uuid4()),
            "role": "copilot",
            "model_source": active.source,
            "provider": active.provider,
            "provider_label": active.provider_label,
            "billing": active.billing,
            "key_suffix": active.key_suffix,
            "model_requested": active.model,
            "status": "error",
            "prior_attempts": [],
        }
        raise err

    monkeypatch.setattr(ModelGateway, "invoke", fail_401)
    r3 = str(uuid4())
    t3 = svc.ask(
        1,
        "basic:1",
        sid,
        CopilotAsk(
            request_id=r3,
            context_hash=chash,
            question="这页有哪些入口？",
            model_route=ModelRouteRequest(
                source="personal", provider="dashscope", model="qwen-plus"
            ),
        ),
    )
    assert t3["status"] == "failed"
    assert t3["error_code"] == "hosted_provider_credential"
    assert t3["retryable_question"] is True
    assert t3["model_route"]["source"] == "personal"


def test_continuation_route_guards_and_booking_refund_route_isolation(monkeypatch):
    engine = _sqlite_engine()
    settings = _settings(dev_open_model_access=True, deepseek_api_key=SecretStr("sk-plat"))
    _seed_users_and_connections(engine, settings)

    # verify_continuation_route blocks switching during resume/decision/retry
    saved = {
        "source": "personal",
        "billing": "personal",
        "provider": "dashscope",
        "provider_label": "阿里云百炼",
        "model": "qwen-plus",
        "connection_generation": 1,
    }
    req, gen, base = verify_continuation_route(saved, None)
    assert req.source == "personal" and gen == 1 and base is None
    with pytest.raises(AgentError) as mismatch:
        verify_continuation_route(saved, {"source": "platform"})
    assert mismatch.value.code == "model_route_mismatch"
    with pytest.raises(AgentError) as model_mismatch:
        verify_continuation_route(
            saved, {"source": "personal", "provider": "dashscope", "model": "qwen-max"}
        )
    assert model_mismatch.value.code == "model_route_mismatch"

    # Legacy InteractionService & RefundInteractionService access still expose platform + personal
    redis = MemRedis()
    booking = InteractionService.__new__(InteractionService)
    booking.engine = engine
    booking.redis = redis
    booking.settings = settings
    booking.binding = "b1"
    booking.prefix = "ac:test:b1"
    booking.gateway_factory = None
    booking.runtime = lambda _: SimpleNamespace(version_id=1, manifest={"config_hash": "c" * 64})
    b_access = booking.access(1)
    assert b_access["model_options"]["default_source"] == "platform"
    assert b_access["model_options"]["personal"]["available"] is True
    # Also confirm PersonalCallBudget never touches redis ledgers
    pb = PersonalCallBudget(redis)
    ticket = pb.reserve(512, 1024)
    assert pb.settle(ticket, {"input_tokens": 5, "output_tokens": 2}) is None

    refund = RefundInteractionService.__new__(RefundInteractionService)
    refund.engine = engine
    refund.redis = redis
    refund.settings = settings
    refund.binding = "r1"
    refund.prefix = "ac:test:r1"
    refund.gateway_factory = None
    refund.current = lambda _owner: ({"config_hash": "d" * 64}, 2)
    r_access = refund.access(1)
    assert r_access["model_options"]["default_source"] == "platform"
    assert {c["provider"] for c in r_access["model_options"]["personal"]["connections"]} == {
        "dashscope",
        "anthropic",
        "custom",
    }


def test_booking_and_refund_runtime_route_propagation_continuation_and_legacy_read(
    monkeypatch, tmp_path
):
    from contextlib import nullcontext

    from app.interactive import refund as refund_mod
    from app.interactive import service as booking_mod

    engine = _sqlite_engine()
    settings = _settings(dev_open_model_access=True, deepseek_api_key=SecretStr("sk-plat"))
    _seed_users_and_connections(engine, settings)
    redis = MemRedis()

    # Fake minimal stateful booking runtime that checks gateway.use_route() & audit persistence.
    sessions_state = {}

    class FakeGateway:
        def __init__(self, svc_settings):
            self.settings = svc_settings
            self.route = None
            self.active_history = []

        @contextmanager
        def use_route(self, route):
            self.route = route
            self.active_history.append((route.source, route.provider, route.model, route.billing))
            yield

    fake_gw = FakeGateway(settings)

    class FakeBookingRuntime:
        version_id = 11
        manifest = {"config_hash": "c" * 64}
        gateway = fake_gw

        def _key(self, sid):
            return f"ac:test:b1:{sid}"

        def create(self, user_id, *, scope_id, session_id):
            meta = {
                "session_id": str(session_id),
                "owner_id": user_id,
                "scope_id": scope_id,
                "actor_key": f"user:{user_id}",
                "version_id": 11,
                "config_hash": "c" * 64,
                "revision": 0,
                "created_at": "2026-12-11T00:00:00+00:00",
                "last_error": None,
            }
            redis.set(self._key(session_id), json.dumps(meta))
            sessions_state[str(session_id)] = {
                "interrupts": False,
                "next": (),
                "audit": [],
            }

        def _metadata(self, user_id, session_id, read_previous_version=False):
            _ = (user_id, read_previous_version)
            return json.loads(redis.get(self._key(session_id)))

        def snapshot(self, user_id, session_id, read_previous_version=False):
            meta = self._metadata(user_id, session_id, read_previous_version)
            st = sessions_state[str(session_id)]
            snap = SimpleNamespace(
                interrupts=(SimpleNamespace(value={}),) if st["interrupts"] else (),
                next=st["next"],
            )
            return meta, st, snap

        def view(self, user_id, session_id, read_previous_version=False):
            meta, st, _ = self.snapshot(user_id, session_id, read_previous_version)
            return {
                "session_id": str(session_id),
                "revision": meta["revision"],
                "version_id": meta["version_id"],
                "config_hash": meta["config_hash"],
                "scope_id": meta["scope_id"],
                "status": "waiting_confirmation" if st["interrupts"] else "ready",
                "assistant_text": "已为您查询并生成草稿。",
                "fields": {},
                "pending_draft": {"draft_id": str(uuid4())} if st["interrupts"] else None,
                "confirmation_state": "pending" if st["interrupts"] else "idle",
                "confirmation_revision": 1 if st["interrupts"] else 0,
                "trace": st["audit"],
                "last_error": meta.get("last_error"),
                "next_nodes": list(st["next"]),
            }

        def act(self, user_id, session_id, body, kind="message", bound_model_route=None):
            meta = self._metadata(user_id, session_id)
            if body["expected_revision"] != meta["revision"]:
                raise AgentError("session_revision_conflict", "fixture revision conflict", 409)
            st = sessions_state[str(session_id)]
            active = fake_gw.route
            st["audit"].append(
                {
                    "type": "model",
                    "model_source": active.source,
                    "provider": active.provider,
                    "provider_label": active.provider_label,
                    "billing": active.billing,
                    "model_requested": active.model,
                }
            )
            if kind == "message":
                st["interrupts"] = True
                st["next"] = ("human_confirm",)
            elif kind == "resume":
                st["interrupts"] = False
                st["next"] = ()
            meta["model_route"] = bound_model_route
            meta["tool_chain_route"] = bound_model_route if st["interrupts"] else None
            meta["revision"] += 1
            redis.set(self._key(session_id), json.dumps(meta))

    monkeypatch.setattr(booking_mod, "initialize_fixture", lambda *_: None)
    booking = InteractionService.__new__(InteractionService)
    booking.engine = engine
    booking.redis = redis
    booking.settings = settings
    booking.binding = "b1"
    booking.prefix = "ac:test:b1"
    booking.gateway_factory = None
    booking._runtimes = {}
    booking._runtime_lock = nullcontext()
    booking_rt = FakeBookingRuntime()
    booking.runtime = lambda _sid: booking_rt

    # Create with personal route (idempotent create checks None == platform conflict vs match)
    req_create = str(uuid4())
    personal_req = {"source": "personal", "provider": "dashscope", "model": "qwen-plus"}
    view = booking.create(
        1, {"request_id": req_create, "version_id": 11, "model_route": personal_req}
    )
    assert view["model_route"]["source"] == "personal"
    assert view["model_route"]["billing"] == "personal"
    assert view["model_route"]["key_suffix"] == "9988"

    # Reusing same create request_id with platform route must conflict 409!
    with pytest.raises(AgentError) as create_conflict:
        booking.create(
            1, {"request_id": req_create, "version_id": 11, "model_route": {"source": "platform"}}
        )
    assert create_conflict.value.code == "session_request_conflict"

    # Turn 1 creates pending_draft -> tool_chain_route locked to dashscope/qwen-plus gen=1
    m1 = str(uuid4())
    view_draft = booking.act(
        1,
        view["session_id"],
        {"request_id": m1, "expected_revision": 0, "text": "约 A101", "model_route": personal_req},
        "message",
    )
    assert view_draft["personal_calls"] == 1
    assert view_draft["tool_chain_route"]["provider"] == "dashscope"
    assert fake_gw.active_history[-1] == ("personal", "dashscope", "qwen-plus", "personal")

    # Resuming pending_draft with switched route must raise model_route_mismatch!
    with pytest.raises(AgentError) as switch_err:
        booking.act(
            1,
            view["session_id"],
            {
                "request_id": str(uuid4()),
                "expected_revision": view_draft["revision"],
                "decision": "confirm",
                "draft_id": str(uuid4()),
                "draft_hash": "a" * 64,
                "confirmation_revision": 1,
                "model_route": {"source": "platform"},
            },
            "resume",
        )
    assert switch_err.value.code == "model_route_mismatch"
    with pytest.raises(AgentError) as text_mismatch:
        booking.act(
            1,
            view["session_id"],
            {
                "request_id": str(uuid4()),
                "expected_revision": view_draft["revision"],
                "text": "把人数改为 6 人",
                "model_route": {"source": "platform"},
            },
            "message",
        )
    assert text_mismatch.value.code == "model_route_mismatch"
    assert booking.view(1, view["session_id"])["tool_chain_route"] == view_draft["tool_chain_route"]

    # Resuming with matching route succeeds & clears tool_chain_route, so Turn 2 can use platform.
    view_done = booking.act(
        1,
        view["session_id"],
        {
            "request_id": str(uuid4()),
            "expected_revision": view_draft["revision"],
            "decision": "confirm",
            "draft_id": str(uuid4()),
            "draft_hash": "a" * 64,
            "confirmation_revision": 1,
            "model_route": personal_req,
        },
        "resume",
    )
    assert view_done["tool_chain_route"] is None
    assert booking.receipt(1, view["session_id"], m1)["model_route"]["billing"] == "personal"
    with pytest.raises(AgentError) as stale:
        booking.act(
            1,
            view["session_id"],
            {
                "request_id": str(uuid4()),
                "expected_revision": view_draft["revision"],
                "text": "再查下",
                "model_route": {"source": "platform"},
            },
            "message",
        )
    assert stale.value.code == "session_revision_conflict"
    assert booking.view(1, view["session_id"])["model_route"] == view_done["model_route"]

    # Switch back to platform on Turn 2!
    view_plat = booking.act(
        1,
        view["session_id"],
        {
            "request_id": str(uuid4()),
            "expected_revision": view_done["revision"],
            "text": "再查下",
            "model_route": {"source": "platform"},
        },
        "message",
    )
    assert view_plat["model_route"]["source"] == "platform"
    assert fake_gw.active_history[-1] == ("platform", "deepseek", "deepseek-flash", "platform")

    # Verify legacy session without model_route normalizes cleanly to platform
    legacy_sid = str(uuid4())
    redis.set(
        booking_rt._key(legacy_sid),
        json.dumps(
            {
                "session_id": legacy_sid,
                "owner_id": 1,
                "scope_id": "test:legacy",
                "actor_key": "user:1",
                "version_id": 11,
                "config_hash": "c" * 64,
                "revision": 1,
                "created_at": "2026-11-20T00:00:00+00:00",
                "last_error": None,
            }
        ),
    )
    sessions_state[legacy_sid] = {"interrupts": False, "next": (), "audit": []}
    assert booking.view(1, legacy_sid)["model_route"]["billing"] == "platform"

    # Refund InteractionService personal routing, pending_route lock & failed key blocking
    refund_store_dir = tmp_path / "refund-scopes"

    class StubStore:
        def __init__(self, scope):
            self.path = refund_store_dir / f"{scope.replace(':', '_')}.json"

        def order(self, _oid):
            return {"id": "O-1001", "owner": 1, "amount_fen": 1000, "refundable": 1000}

    class StubAdapter:
        def manifest(self):
            return {
                "config_hash": "d" * 64,
                "prompt_hash": "p" * 64,
                "model_requested": "deepseek-flash",
            }

        def store(self, scope, _owner):
            return StubStore(scope)

        def prepare(self, scope, _owner):
            s = StubStore(scope)
            s.path.parent.mkdir(parents=True, exist_ok=True)
            s.path.write_text("{}", encoding="utf-8")

        def snapshot(self, _scope, _owner):
            return []

    refund_svc = RefundInteractionService.__new__(RefundInteractionService)
    refund_svc.engine = engine
    refund_svc.redis = redis
    refund_svc.settings = settings
    refund_svc.adapter = StubAdapter()
    refund_svc.binding = "r1"
    refund_svc.prefix = "ac:refund:test:r1"
    refund_svc.gateway_factory = None
    refund_svc.locked = lambda _sid: nullcontext((None, "lock"))
    refund_svc.active = lambda _sid: False

    class FakeRefundCtrl:
        def __init__(self, *args, **kwargs):
            self.deadline = 10**9

        def check(self):
            return True

    monkeypatch.setattr(refund_mod, "RefundControl", FakeRefundCtrl)
    refund_invocations = []

    class FakeRefundAgent:
        def __init__(self, _store, gw, observer, _ctrl, _ctx):
            self.gw = gw
            self.observer = observer
            self.state = {
                "pending_draft": None,
                "confirmation_state": "idle",
            }
            self.messages = []

        def turn(self, text, *, deadline):
            _ = deadline
            route = self.gw.route
            refund_invocations.append((route.source, route.provider, route.model, route.billing))
            started = self.observer.emit("model.started", requested_model=route.model)
            if "401" in text:
                err = AgentError(
                    "hosted_provider_credential",
                    "个人模型密钥无效或被厂商拒绝，请前往配置修复，或手动切换为平台 DeepSeek。",
                    409,
                )
                self.observer.model_end(started, {}, error=err.code)
                raise err
            draft_id = str(uuid4())
            self.state = {
                "pending_draft": {
                    "draft_id": draft_id,
                    "draft_hash": "f" * 64,
                    "revision": 1,
                    "order_id": "O-1001",
                    "amount_fen": 1000,
                    "request_key": str(uuid4()),
                    "operation": "refund",
                },
                "confirmation_state": "pending",
            }
            self.observer.model_end(started, {"usage": {"input_tokens": 9, "output_tokens": 4}})
            return {"assistant_text": "已生成退款草稿。"}

    monkeypatch.setattr(refund_mod, "RefundAgent", FakeRefundAgent)
    monkeypatch.setattr(refund_svc, "current", lambda _o: (refund_svc.adapter.manifest(), 2))

    r_create = refund_svc.create(
        1, {"request_id": str(uuid4()), "version_id": 2, "model_route": personal_req}
    )
    assert r_create["model_route"]["billing"] == "personal"

    r_act = refund_svc.act(
        1,
        r_create["session_id"],
        {
            "request_id": str(uuid4()),
            "expected_revision": 0,
            "text": "退 O-1001",
            "model_route": personal_req,
        },
        "message",
    )
    assert r_act["receipt"]["status"] == "completed"
    assert r_act["receipt"]["model_route"]["provider"] == "dashscope"
    assert r_act["view"]["pending_route"]["provider"] == "dashscope"
    assert r_act["view"]["personal_calls"] == 1
    assert refund_invocations[-1] == ("personal", "dashscope", "qwen-plus", "personal")

    # Trying to decide pending_draft with platform route raises model_route_mismatch!
    with pytest.raises(AgentError) as r_mismatch:
        refund_svc.act(
            1,
            r_create["session_id"],
            {
                "request_id": str(uuid4()),
                "expected_revision": r_act["view"]["revision"],
                "decision": "confirm",
                "draft_id": r_act["view"]["pending_draft"]["draft_id"],
                "draft_hash": "f" * 64,
                "model_route": {"source": "platform"},
            },
            "decision",
        )
    assert r_mismatch.value.code == "model_route_mismatch"
    with pytest.raises(AgentError) as r_text_mismatch:
        refund_svc.act(
            1,
            r_create["session_id"],
            {
                "request_id": str(uuid4()),
                "expected_revision": r_act["view"]["revision"],
                "text": "核对退款草稿金额",
                "model_route": {"source": "platform"},
            },
            "message",
        )
    assert r_text_mismatch.value.code == "model_route_mismatch"
    after_mismatch = refund_svc.view(1, r_create["session_id"])
    assert after_mismatch["pending_route"] == r_act["view"]["pending_route"]

    # Key failure in new refund session ends blocked with personal error message & no fallback!
    r_fail_sess = refund_svc.create(
        1, {"request_id": str(uuid4()), "version_id": 2, "model_route": personal_req}
    )
    r_failed = refund_svc.act(
        1,
        r_fail_sess["session_id"],
        {
            "request_id": str(uuid4()),
            "expected_revision": 0,
            "text": "trigger 401",
            "model_route": personal_req,
        },
        "message",
    )
    assert r_failed["receipt"]["status"] == "failed"
    assert r_failed["view"]["status"] == "blocked"
    assert r_failed["view"]["error"]["code"] == "hosted_provider_credential"
    assert "平台 DeepSeek" in r_failed["view"]["error"]["message"]
    assert refund_invocations[-1][0] == "personal"
