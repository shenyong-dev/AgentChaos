"""Unit tests for Phase 2 S01 (routing, thinking, retries, JSON) and A02 (dev config)."""

import json
import time
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from pydantic import SecretStr, ValidationError

from app.agents.errors import AgentError
from app.agents.gateway import ModelGateway, _ThinkingDeepSeek
from app.agents.json_output import parse_json_object
from app.cases.budget import GenerationBudget, casegen_policy
from app.copilot.budget import CopilotBudget
from app.copilot.budget import authorized as copilot_authorized
from app.copilot.service import CopilotService
from app.core.config import Settings
from app.core.model_routing import (
    DEV_OPEN_AUTHORIZATION,
    INIT_DEV_LEDGER,
    dev_ledger_key,
    dev_open_access,
    normalize_base_url,
    resolve_role_config,
    resolve_role_model,
)
from app.executors.budget import executor_configured, executor_policy
from app.interactive.budget import InteractionBudget
from app.interactive.budget import authorized as interactive_authorized
from app.judging.budget import authorization as judge_authorization
from app.judging.protocol import parse_response
from app.services import readiness as r
from app.workbench.workflow import WorkflowService


def clean_settings(**extra) -> Settings:
    return Settings(_env_file=None, **extra)


class FakeBudget:
    def __init__(self):
        self.reserved: list[str] = []
        self.settled: list[str] = []
        self.unknowns: list[str] = []

    def reserve(self, prompt_bytes, max_output):
        call_id = f"call-{len(self.reserved) + 1}"
        self.reserved.append(call_id)
        return {
            "call_id": call_id,
            "upper_microusd": 100,
            "input_token_upper": prompt_bytes * 2 + 8192,
            "max_output_tokens": max_output,
        }

    def settle(self, ticket, usage):
        self.settled.append(ticket["call_id"])
        return 5

    def unknown(self, ticket):
        self.unknowns.append(ticket["call_id"])


def test_s01_base_url_validation_allows_openai_compatible_in_dev_and_hardens_prod():
    assert normalize_base_url("https://api.deepseek.com/", app_env="production") == "https://api.deepseek.com"
    assert normalize_base_url("https://api.openai.com/v1/", app_env="production") == "https://api.openai.com/v1"
    assert normalize_base_url("http://127.0.0.1:11434/v1/", app_env="development") == "http://127.0.0.1:11434/v1"

    for bad in (
        "ftp://api.example.com",
        "https://user:pass@api.example.com/v1",
        "https://api.example.com/v1?x=1",
        "https://api.example.com/v1#frag",
        "not-a-url",
        "",
    ):
        with pytest.raises(ValidationError):
            clean_settings(deepseek_base_url=bad)

    for prod_bad in (
        "http://api.openai.com/v1",
        "https://127.0.0.1:8080/v1",
        "https://localhost/v1",
        "https://10.0.0.4/v1",
        "https://[::1]/v1",
        "https://provider.example:99999/v1",
    ):
        with pytest.raises(ValidationError):
            clean_settings(app_env="production", deepseek_base_url=prod_bad)


def test_s01_tiered_model_routing_and_explicit_overrides():
    default = clean_settings()
    assert resolve_role_model(default, "agent") == "deepseek-flash"
    assert resolve_role_model(default, "judge") == "deepseek-flash"

    tiered = clean_settings(model_fast="gpt-4o-mini", model_reasoning="deepseek-reasoner")
    assert resolve_role_model(tiered, "agent") == "gpt-4o-mini"
    assert resolve_role_model(tiered, "copilot") == "gpt-4o-mini"
    assert resolve_role_model(tiered, "case_generator") == "deepseek-reasoner"
    assert resolve_role_model(tiered, "judge") == "deepseek-reasoner"

    override = clean_settings(
        model_fast="gpt-4o-mini",
        model_reasoning="deepseek-reasoner",
        copilot_model="qwen-turbo",
        agent_model="auto:reasoning",
    )
    assert resolve_role_model(override, "copilot") == "qwen-turbo"
    assert resolve_role_model(override, "agent") == "deepseek-reasoner"
    assert resolve_role_config(override, "agent")["tier"] == "reasoning"
    assert resolve_role_config(override, "judge")["tier"] == "reasoning"


def test_s01_effective_model_changes_observation_and_worker_identity():
    from app.core.deployment import execution_fingerprint
    from app.core.model_probe import identity

    routed = clean_settings(model_fast="qwen-local")
    explicit = routed.model_copy(update={"agent_model": "deepseek-flash"})
    assert routed.agent_model == explicit.agent_model
    assert identity(routed)["model"] == "qwen-local"
    assert identity(explicit)["model"] == "deepseek-flash"
    assert execution_fingerprint(routed) != execution_fingerprint(explicit)


def test_s01_gateway_supports_thinking_custom_base_url_and_budgeted_retries(monkeypatch, tmp_path):
    seen_kwargs: list[dict] = []
    call_count = 0

    class Transient503(Exception):
        status_code = 503

    class FakeClient:
        def __init__(self, **kwargs):
            seen_kwargs.append(kwargs)

        def stream(self, messages, stream_usage=True):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise Transient503("temporary upstream error")

            def gen():
                yield AIMessageChunk(
                    content='{"ok": true}',
                    additional_kwargs={"reasoning_content": "step-by-step check"},
                    response_metadata={"model_name": "deepseek-reasoner", "finish_reason": "stop"},
                    usage_metadata={"input_tokens": 12, "output_tokens": 8, "total_tokens": 20},
                )

            return gen()

    monkeypatch.setattr("app.agents.gateway.ChatDeepSeek", FakeClient)
    budget = FakeBudget()
    s = clean_settings(
        deepseek_api_key=SecretStr("sk-synthetic-secret-value"),
        deepseek_base_url="https://gateway.example.invalid/v1",
        judge_model="deepseek-reasoner",
        judge_thinking="enabled",
        model_max_retries=2,
    )
    gateway = ModelGateway(s, budget, role="judge", audit_directory=tmp_path)
    gateway.retry_backoff_base = 0.01
    msg, record = gateway.invoke([HumanMessage(content="evaluate")], [])

    assert msg.content == '{"ok": true}'
    assert len(seen_kwargs) == 2
    assert all(k["max_retries"] == 0 for k in seen_kwargs)
    assert seen_kwargs[0]["api_base"] == "https://gateway.example.invalid/v1"
    assert seen_kwargs[0]["extra_body"] == {"thinking": {"type": "enabled"}}
    # Attempt 1 stayed unknown (never refunded); Attempt 2 reserved and settled separately.
    assert budget.reserved == ["call-1", "call-2"]
    assert budget.unknowns == ["call-1"]
    assert budget.settled == ["call-2"]
    assert record["model_requests"] == 2
    assert record["prior_call_ids"] == ["call-1"]
    assert record["thinking"] == "enabled"
    assert record["pricing"]["reference_only"] is True
    assert record["response"]["reasoning_content"] == "step-by-step check"
    audit_1 = json.loads((tmp_path / "call-1.json").read_text(encoding="utf-8"))
    audit_2 = json.loads((tmp_path / "call-2.json").read_text(encoding="utf-8"))
    assert audit_1["retrying"] is True
    assert audit_2["status"] == "completed"
    assert "sk-synthetic-secret-value" not in (tmp_path / "call-2.json").read_text(encoding="utf-8")


def test_s01_gateway_omits_deepseek_extra_body_for_third_party_non_thinking_and_never_retries_4xx(
    monkeypatch, tmp_path
):
    seen_kwargs: list[dict] = []

    class Client400(Exception):
        status_code = 400

    class FakeClient:
        def __init__(self, **kwargs):
            seen_kwargs.append(kwargs)

        def stream(self, messages, stream_usage=True):
            raise Client400("bad request")

    monkeypatch.setattr("app.agents.gateway.ChatDeepSeek", FakeClient)
    budget = FakeBudget()
    s = clean_settings(
        deepseek_api_key=SecretStr("sk-synthetic"),
        deepseek_base_url="http://127.0.0.1:11434/v1",
        agent_model="qwen2.5:14b",
        agent_thinking="disabled",
        model_max_retries=3,
    )
    gateway = ModelGateway(s, budget, role="agent", audit_directory=tmp_path)
    gateway.retry_backoff_base = 0.01
    with pytest.raises(AgentError) as caught:
        gateway.invoke([HumanMessage(content="hi")], [])

    assert caught.value.code == "model_service_error"
    assert len(seen_kwargs) == 1
    assert "extra_body" not in seen_kwargs[0]
    assert budget.reserved == ["call-1"]
    assert budget.unknowns == ["call-1"]


def test_s01_gateway_stops_retry_when_deadline_too_short(monkeypatch, tmp_path):
    class Transient503(Exception):
        status_code = 503

    class FakeClient:
        def __init__(self, **kwargs):
            pass

        def stream(self, messages, stream_usage=True):
            raise Transient503("timeout")

    monkeypatch.setattr("app.agents.gateway.ChatDeepSeek", FakeClient)
    budget = FakeBudget()
    s = clean_settings(deepseek_api_key=SecretStr("sk-synthetic"), model_max_retries=3)
    gateway = ModelGateway(s, budget, role="agent", audit_directory=tmp_path)
    with pytest.raises(AgentError):
        gateway.invoke([HumanMessage(content="hi")], [], deadline=time.monotonic() + 0.2)
    assert budget.reserved == ["call-1"]


def test_s01_thinking_continuation_preserves_tool_pair_on_locked_sdk():
    model = _ThinkingDeepSeek(
        model="deepseek-flash", api_key="synthetic", api_base="https://api.deepseek.com",
        max_retries=0,
    )
    try:
        previous = AIMessage(
            content="",
            tool_calls=[{"name": "get_date", "args": {}, "id": "call-date"}],
            additional_kwargs={"reasoning_content": "check the date"},
        )
        payload = model._get_request_payload([
            HumanMessage(content="What date is it?"),
            previous,
            ToolMessage(content="2026-12-09", tool_call_id="call-date"),
        ])
        assert payload["messages"][1]["reasoning_content"] == "check the date"
        assert payload["messages"][1]["tool_calls"][0]["id"] == "call-date"
        assert payload["messages"][2]["tool_call_id"] == "call-date"
    finally:
        model.root_client.close()


def test_s01_copilot_retries_share_turn_limit_and_keeps_each_receipt(monkeypatch, tmp_path):
    budget = FakeBudget()
    context_checks = []
    http_requests = []

    class Transient503(Exception):
        status_code = 503

    class AsyncClient:
        def __init__(self, **kwargs):
            assert kwargs["max_retries"] == 0
            self.call_id = budget.reserved[-1]

        async def astream(self, _messages, stream_usage=True):
            saved = json.loads((tmp_path / (self.call_id + ".json")).read_bytes())
            assert saved["status"] == "reserved"
            http_requests.append(self.call_id)
            if self.call_id != "call-2":
                raise Transient503
            yield AIMessageChunk(content="ok", usage_metadata={"input_tokens": 2,
                                  "output_tokens": 1, "total_tokens": 3})

    monkeypatch.setattr("app.agents.gateway.ChatDeepSeek", AsyncClient)
    monkeypatch.setattr("app.copilot.service.TURN_CALL_LIMIT", 3)
    gateway = ModelGateway(
        clean_settings(deepseek_api_key="synthetic", model_max_retries=3),
        budget, role="copilot", audit_directory=tmp_path,
    )
    gateway.retry_backoff_base = 0.01
    result = {"calls": []}

    def invoke():
        return CopilotService.invoke_model(
            gateway, [HumanMessage(content="hello")], [], result,
            deadline=time.monotonic() + 5, check=lambda: context_checks.append(True),
        )

    assert invoke().content == "ok"
    with pytest.raises(AgentError, match="模型请求未完成"):
        invoke()
    with pytest.raises(AgentError) as stopped:
        invoke()
    assert stopped.value.code == "copilot_turn_call_limit"
    assert http_requests == budget.reserved == ["call-1", "call-2", "call-3"]
    assert budget.unknowns == ["call-1", "call-3"]
    assert budget.settled == ["call-2"]
    assert len(context_checks) == 3
    assert [(c["call_id"], c["status"]) for c in result["calls"]] == [
        ("call-1", "error"), ("call-2", "completed"), ("call-3", "error"),
    ]


def test_s01_failed_first_attempt_is_visible_when_next_reservation_is_blocked(
    monkeypatch, tmp_path
):
    class DepletedBudget(FakeBudget):
        def reserve(self, prompt_bytes, max_output):
            if self.reserved:
                raise AgentError("model_budget_exhausted", "额度已用完。", 429)
            return super().reserve(prompt_bytes, max_output)

    class Transient503(Exception):
        status_code = 503

    class UnavailableClient:
        def __init__(self, **_kwargs):
            pass

        def stream(self, _messages, **_kwargs):
            raise Transient503

    monkeypatch.setattr("app.agents.gateway.ChatDeepSeek", UnavailableClient)
    budget = DepletedBudget()
    gateway = ModelGateway(
        clean_settings(deepseek_api_key="synthetic"), budget, audit_directory=tmp_path
    )
    gateway.retry_backoff_base = 0.01
    with pytest.raises(AgentError) as blocked:
        gateway.invoke([HumanMessage(content="hello")], [])
    assert blocked.value.code == "model_budget_exhausted"
    assert blocked.value.agent_record["model_requests"] == 1
    assert blocked.value.agent_record["call_id"] == "call-1"
    assert budget.reserved == budget.unknowns == ["call-1"]


def test_s01_real_sdk_does_not_follow_redirects_or_send_the_key_elsewhere(monkeypatch, tmp_path):
    import httpx2
    from openai import DefaultHttpxClient

    hosts = []

    def upstream(request):
        hosts.append(request.url.host)
        return httpx2.Response(302, headers={"Location": "https://other.example.invalid/"})

    monkeypatch.setattr(
        "app.agents.gateway.DefaultHttpxClient",
        lambda **kwargs: DefaultHttpxClient(transport=httpx2.MockTransport(upstream), **kwargs),
    )
    budget = FakeBudget()
    gateway = ModelGateway(
        clean_settings(
            deepseek_api_key="synthetic",
            deepseek_base_url="https://gateway.example.invalid/v1",
        ),
        budget,
        audit_directory=tmp_path,
    )
    with pytest.raises(AgentError):
        gateway.invoke([HumanMessage(content="hello")], [])
    assert hosts == ["gateway.example.invalid"]
    assert budget.reserved == budget.unknowns == ["call-1"]


def test_s01_settlement_failure_cannot_retry_a_received_response(monkeypatch, tmp_path):
    class UnavailableLedger(FakeBudget):
        def settle(self, _ticket, _usage):
            raise TimeoutError

    class ReplyClient:
        def __init__(self, **_kwargs):
            pass

        def stream(self, _messages, **_kwargs):
            yield AIMessageChunk(content="received")

    monkeypatch.setattr("app.agents.gateway.ChatDeepSeek", ReplyClient)
    budget = UnavailableLedger()
    gateway = ModelGateway(
        clean_settings(deepseek_api_key="synthetic"),
        budget,
        audit_directory=tmp_path,
    )
    with pytest.raises(AgentError) as failed:
        gateway.invoke([HumanMessage(content="hello")], [])
    assert failed.value.code == "budget_settlement_failed"
    assert failed.value.agent_record["response"]["content"] == "received"
    assert budget.reserved == budget.unknowns == ["call-1"]


def test_s01_json_output_strips_clean_fences_and_still_rejects_corruption():
    assert parse_json_object('```json\n{"a": 1, "b": [2, 3]}\n```') == {"a": 1, "b": [2, 3]}
    assert parse_json_object('```\n{"ok": true}\n```') == {"ok": True}
    assert parse_response('```JSON\n{"support": {"label": "supported"}}\n```') == {
        "support": {"label": "supported"}
    }

    for invalid in (
        " ",
        "{} trailing",
        '```json\n{"a": 1}\n``` trailing',
        '```json\n{"x": 1, "x": 2}\n```',
        '```json\n{"v": NaN}\n```',
        '```json\n{"v": Infinity}\n```',
        '{"v": [1e9999]}',
        "```json\n{}\n```\n\n```json\n{}\n```",
        '```python\n{"a": 1}\n```',
    ):
        with pytest.raises(ValueError):
            parse_json_object(invalid)


def test_a02_dev_open_model_access_is_dev_only_finite_and_isolated():
    dev = clean_settings(
        app_env="development",
        dev_open_model_access=True,
        dev_budget_usd=3.5,
        model_fast="gpt-4o-mini",
        model_reasoning="deepseek-reasoner",
        agent_thinking="enabled",
        copilot_thinking="enabled",
    )
    assert dev_open_access(dev) is True
    assert interactive_authorized(dev) is True
    assert executor_configured(dev) is True
    assert executor_policy(dev)["authorization_id"] == DEV_OPEN_AUTHORIZATION
    assert executor_policy(dev)["limit_microusd"] == 3_500_000
    assert executor_policy(dev)["redis_key"] == dev_ledger_key("agent")
    assert casegen_policy(dev)["enabled"] is True
    assert casegen_policy(dev)["limit_microusd"] == 3_500_000
    assert judge_authorization(dev) is True
    assert copilot_authorized(dev) is True

    # Sealed T17B calibration batches never accept dev_open_model_access.
    with pytest.raises(AgentError) as caught:
        judge_authorization(dev, schema_version="T17B-v2")
    assert caught.value.code == "judge_task_authorization"

    # Production, test, cloud deployments, and zero budget strictly disable dev_open_model_access.
    for blocked in (
        clean_settings(app_env="production", dev_open_model_access=True, dev_budget_usd=5.0),
        clean_settings(app_env="test", dev_open_model_access=True, dev_budget_usd=5.0),
        clean_settings(
            app_env="development",
            cloud_deployment_id="0" * 32,
            dev_open_model_access=True,
            dev_budget_usd=5.0,
        ),
        clean_settings(app_env="development", dev_open_model_access=True, dev_budget_usd=0),
        clean_settings(dev_open_model_access=True, dev_budget_usd=0.0000001),
    ):
        assert dev_open_access(blocked) is False
        assert interactive_authorized(blocked) is False
        assert executor_configured(blocked) is False
        assert copilot_authorized(blocked) is False


def test_a02_casegen_budget_usd_is_actively_enforced():
    finite_cg = clean_settings(
        casegen_allow_paid_model_calls=True,
        casegen_budget_unlimited=False,
        casegen_budget_authorization_id="DEV-CASEGEN-FINITE",
        casegen_budget_usd=0.75,
    )
    policy = casegen_policy(finite_cg)
    assert policy["enabled"] is True
    assert policy["authorized"] is True
    assert policy["limit_microusd"] == 750_000
    assert policy["dev_open"] is False

    zero_cg = finite_cg.model_copy(update={"casegen_budget_usd": 0})
    assert casegen_policy(zero_cg)["authorized"] is False


def test_a02_offline_workflow_rejects_dev_open_model_access():
    dev = clean_settings(
        mysql_database="agentchaos_t17h_verify_test",
        dev_open_model_access=True,
        dev_budget_usd=5.0,
    )
    with pytest.raises(AgentError) as caught:
        WorkflowService(SimpleNamespace(), dev, mode="offline_test_double")
    assert caught.value.code == "workflow_control_not_allowed"


def test_a02_readiness_stays_read_only_for_dev_open_and_budget_initializes_once_on_reserve(
    monkeypatch,
):
    writes = []
    store: dict[str, dict[bytes, bytes]] = {}

    class MemoryRedis:
        def hgetall(self, key):
            return dict(store.get(key, {}))

        def eval(self, script, _key_count, key, *args):
            if script == INIT_DEV_LEDGER and key not in store:
                value, = args
                writes.append((key, "limit", value))
                store[key] = {b"limit": str(value).encode()}
            return 1

        def close(self):
            pass

    redis = MemoryRedis()
    monkeypatch.setattr(r.Redis, "from_url", lambda *a, **k: redis)
    dev = clean_settings(
        app_env="development",
        dev_open_model_access=True,
        dev_budget_usd=4.0,
        model_fast="gpt-4o-mini",
        model_reasoning="deepseek-reasoner",
        agent_thinking="enabled",
    )
    checks = {c.id: c for c in r.budget_checks(dev)}
    assert writes == []  # Readiness never writes to Redis.
    for cid in (
        "interactive_budget",
        "executor_budget",
        "casegen_budget",
        "judge_budget",
        "copilot",
    ):
        assert checks[cid].status == "ready"
        assert checks[cid].facts["remaining_microusd"] == 4_000_000

    # Reserve initializes the isolated ledger without resetting an existing balance.
    cg_budget = GenerationBudget(redis, dev, str(uuid4()), lambda *_: None)
    cg_budget.reserve(64, 512)
    assert (dev_ledger_key("case_generator"), "limit", 4_000_000) in writes
    # Simulate prior spend and verify readiness reflects actual ledger balance.
    store[dev_ledger_key("case_generator")][b"charged_estimate"] = b"1500000"
    checks_after = {c.id: c for c in r.budget_checks(dev)}
    assert checks_after["casegen_budget"].facts["remaining_microusd"] == 2_500_000

    # Interactive and Copilot budgets target isolated dev keys too.
    assert InteractionBudget(redis, dev, "s1").key == dev_ledger_key("agent")
    assert CopilotBudget(redis, dev, "s1").key == dev_ledger_key("copilot")


def test_a02_dev_first_use_access_is_read_only_for_booking_refund_and_copilot(monkeypatch):
    from app.copilot import service as copilot_module
    from app.interactive import refund, service

    reads = []

    class LedgerReadOnly:
        def hgetall(self, key):
            reads.append(key)
            return {}

    settings = clean_settings(dev_open_model_access=True, deepseek_api_key="synthetic")
    for module in (service, refund, copilot_module):
        monkeypatch.setattr(module, "Session", lambda _: nullcontext())
    for module in (service, refund):
        monkeypatch.setattr(module, "denied_call", lambda *_: None)
    monkeypatch.setattr(
        copilot_module.CaseService, "role", lambda *_: SimpleNamespace(role="operator")
    )

    booking = service.InteractionService.__new__(service.InteractionService)
    refund_service = refund.RefundInteractionService.__new__(refund.RefundInteractionService)
    copilot = CopilotService.__new__(CopilotService)
    for instance in (booking, refund_service, copilot):
        instance.engine = None
        instance.redis = LedgerReadOnly()
        instance.settings = settings
        instance.binding = "binding"
        instance.gateway_factory = None
    booking.runtime = lambda _: SimpleNamespace(version_id=1, manifest={"config_hash": "digest"})
    refund_service.current = lambda _: ({"config_hash": "digest"}, 1)
    copilot.store = SimpleNamespace(enabled=False)
    assert booking.access(1)["model_actions_available"]
    assert refund_service.access(1)["model_actions_available"]
    assert copilot.access(1)["enabled"]
    assert copilot.access(1)["limits"]["total_calls"] == 60
    assert reads == [dev_ledger_key("agent")] * 2 + [dev_ledger_key("copilot")] * 2


def test_s01_a02_public_config_reflects_tiered_models_provider_and_dev_open():
    from fastapi.testclient import TestClient

    from app.core.config import get_settings
    from app.main import create_app

    dev = clean_settings(
        app_env="development",
        deepseek_api_key=SecretStr("sk-public-config-secret-never-leak"),
        deepseek_base_url="http://127.0.0.1:11434/v1",
        model_fast="qwen2.5:14b",
        model_reasoning="deepseek-reasoner",
        copilot_model="auto:reasoning",
        judge_thinking="enabled",
        model_max_retries=2,
        dev_open_model_access=True,
        dev_budget_usd=6.0,
    )
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: dev
    try:
        with TestClient(app) as client:
            resp = client.get("/api/v1/system/config")
        assert resp.status_code == 200
        assert "sk-public-config-secret-never-leak" not in resp.text
        data = resp.json()["data"]
        assert data["model_provider"] == "OpenAI 兼容 API"
        assert data["dev_open_model_access"] is True
        assert data["model_max_retries"] == 2
        assert data["paid_calls_enabled"] is True
        assert data["executor_paid_calls_enabled"] is True
        assert data["casegen_paid_calls_enabled"] is True
        assert data["judge_paid_calls_enabled"] is True
        roles = {item["role"]: item for item in data["roles"]}
        assert roles["agent"]["model"] == "qwen2.5:14b"
        assert roles["agent"]["tier"] == "fast"
        assert roles["judge"]["model"] == "deepseek-reasoner"
        assert roles["judge"]["tier"] == "reasoning"
        assert roles["judge"]["thinking"] == "enabled"
        assert roles["copilot"]["model"] == "deepseek-reasoner"
        assert roles["copilot"]["tier"] == "reasoning"
    finally:
        app.dependency_overrides.clear()
