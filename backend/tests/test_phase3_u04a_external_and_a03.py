"""Regressions for U04-A (external direct connect, gzip, auth, Dify Workflow, lifecycle) & A03."""

import base64
import gzip
import json
from types import SimpleNamespace
from uuid import uuid4

import httpcore
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from app.agents.errors import AgentError
from app.core.config import Settings
from app.external import dify, http_runner, self_service
from app.external.http_port import HttpPort
from app.external.schema import HttpCard, HttpEntry, HttpProfile
from app.external.transport import Client, HttpReceiptError
from app.reports.analysis import compare_external_faults
from app.schemas.runs import EXTERNAL_FAULTS, CreateRun


def _settings(tmp_path, *, app_env="development"):
    policy = tmp_path / "web-policy.json"
    policy.write_text("{}", encoding="utf-8")
    return Settings(
        app_env=app_env,
        deepseek_api_key=SecretStr("sk-test-key"),
        external_agent_calls_enabled=True,
        external_agent_web_policy_path=str(policy),
        external_agent_self_service_key=SecretStr(Fernet.generate_key().decode("ascii")),
    )


def test_u04a_dev_direct_connect_allowed_in_dev_and_blocked_in_production(tmp_path):
    dev = _settings(tmp_path, app_env="development")
    prod = _settings(tmp_path, app_env="production")

    # Dev allows localhost/private HTTP with custom port and skips DNS TXT
    proof = self_service.challenge(dev, 1, "http://127.0.0.1:8090/chat", protocol="http-json")
    assert proof == {"managed": True, "dev_direct": True}
    assert (
        self_service.pin_ip(dev, 1, "http://127.0.0.1:8090/chat", protocol="http-json")
        == "127.0.0.1"
    )

    # Production strictly rejects private/HTTP endpoints
    with pytest.raises(AgentError) as exc:
        self_service.challenge(prod, 1, "http://127.0.0.1:8090/chat", protocol="http-json")
    assert exc.value.code == "external_invalid_endpoint"
    assert exc.value.status_code == 400


def test_u04a_gzip_decompression_zip_bomb_guard_and_custom_auth_headers(monkeypatch, tmp_path):
    settings = _settings(tmp_path, app_env="development")
    seen_headers = []

    def _run_with(auth_type, auth_header, token, raw_bytes, encoding=b"gzip"):
        entry = HttpEntry(
            id="user-" + "a" * 32,
            endpoint="http://127.0.0.1:8090/chat",
            pinned_ip="127.0.0.1",
            network_zone="approved_private",
            credential_env="AGENTCHAOS_EXTERNAL_SELF",
            auth_type=auth_type,
            auth_header=auth_header,
            enabled=True,
            timeout_seconds=15,
            author_relation="external_developer",
            card=HttpCard(name="DevAgent", protocol="http-json", revision="v1", billing="free"),
            http=HttpProfile(message_field="message", answer_path="answer"),
        )

        class FakeResponse:
            status = 200
            headers = [(b"content-type", b"application/json"), (b"content-encoding", encoding)]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def iter_stream(self):
                yield raw_bytes

        class FakePool:
            def __init__(self, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def stream(self, method, url, headers=None, **kw):
                seen_headers.append(headers)
                return FakeResponse()

        monkeypatch.setattr(httpcore, "ConnectionPool", FakePool)
        return Client(entry, settings, access_token=token).json("POST", body={"message": "hi"})

    # 1. Valid gzip + X-API-Key custom header
    gz = gzip.compress(json.dumps({"answer": "ok-gzip"}).encode("utf-8"))
    res = _run_with("x-api-key", "X-Custom-Key", "my-secret-key-123456", gz)
    assert res == {"answer": "ok-gzip"}
    assert seen_headers[-1]["X-Custom-Key"] == "my-secret-key-123456"
    assert "Authorization" not in seen_headers[-1]

    # 2. Basic Auth encodes user:pass
    res_basic = _run_with("basic", None, "alice:secretpass12345", gz)
    assert res_basic == {"answer": "ok-gzip"}
    expected_b64 = base64.b64encode(b"alice:secretpass12345").decode("ascii")
    assert seen_headers[-1]["Authorization"] == f"Basic {expected_b64}"
    reflected = gzip.compress(json.dumps({
        "answer": f"Basic {expected_b64}",
        "echo": expected_b64,
    }).encode())
    assert _run_with("basic", None, "alice:secretpass12345", reflected) == {
        "answer": "[REDACTED]", "echo": "[REDACTED]",
    }

    with pytest.raises(HttpReceiptError) as truncated:
        _run_with("bearer", None, "fixture-access-token", gz[:-4])
    assert truncated.value.kind == "encoding"

    # 3. Zip bomb exceeding response_limit (65536 bytes) is rejected cleanly
    bomb = gzip.compress(b'{"answer":"' + b"A" * 70000 + b'"}')
    with pytest.raises(HttpReceiptError) as exc_bomb:
        _run_with("bearer", None, "bearer-token-12345678", bomb)
    assert exc_bomb.value.kind == "invalid_response"


def test_u04a_dify_workflow_endpoint_and_sse_parser():
    url, host = self_service.endpoint("https://api.dify.ai/v1", "dify-workflow")
    assert url == "https://api.dify.ai/v1/workflows/run"
    assert host == "api.dify.ai"
    assert self_service.managed_dify(url, "dify-workflow") is True

    stream = [
        b'data: {"event":"workflow_started","workflow_run_id":"wf-1"}\n\n',
        b'data: {"event":"text_chunk","data":{"text":"\xe4\xbd\xa0\xe5\xa5\xbd"}}\n\n',
        b'data: {"event":"workflow_finished","workflow_run_id":"wf-1",'
        b'"data":{"status":"succeeded","outputs":'
        b'{"text":"Workflow \xe5\xae\x8c\xe6\x88\x90"}}}\n\n',
    ]
    parsed = dify.workflow_result(stream)
    assert parsed["answer"] == "Workflow 完成"
    assert parsed["workflow_run_id"] == "wf-1"


@pytest.mark.parametrize("mode", ["json", "stream"])
def test_workflow_port_maps_named_input_and_requires_final_output(mode, monkeypatch, tmp_path):
    settings = _settings(tmp_path)
    form = self_service.Connect(
        endpoint="http://127.0.0.1:8090/v1", protocol="dify-workflow",
        name="Local Workflow", revision="v1", access_token="fixture-access-token",
        http=HttpProfile(message_field="question", body_fields={"inputs": {"department": "help"}}),
    )
    monkeypatch.setattr(self_service, "limited", lambda *_: None)
    saved, _ = self_service.candidate(settings, 1, form)
    event = {
        "event": "workflow_finished", "workflow_run_id": "workflow-a",
        "data": {"status": "succeeded", "outputs": {"text": "已核对"}},
    }

    def send(_client, method, *, body, event_reader, **_):
        assert method == "POST"
        assert body["inputs"] == {"question": "帮我查一下", "department": "help"}
        assert body["response_mode"] == "streaming"
        assert body["user"].startswith("ac-")
        if mode == "stream":
            chunks = [b"data: " + json.dumps(event).encode() + b"\n\n"]
            return event_reader(chunks), "text/event-stream"
        return event, "application/json"

    monkeypatch.setattr(Client, "json", send)
    port = HttpPort(saved.entry, settings, 1)
    request = {
        "request_id": str(uuid4()), "binding": {"tenant": "test", "session_id": str(uuid4())},
        "data": {"text": "帮我查一下", "expected_revision": 0},
    }
    result = port.send(request, None, [], None, deadline=10.0, include_raw=True)
    assert result["assistant_text"] == "已核对"
    assert json.loads(result["raw_preview"])["workflow_run_id"] == "workflow-a"
    event["data"]["outputs"] = {}
    with pytest.raises(HttpReceiptError) as missing:
        port.send(request, None, [], None, deadline=10.0)
    assert missing.value.kind == "answer_mapping"


def test_u04a_self_service_lifecycle_update_and_delete_frees_quota(tmp_path):
    settings = _settings(tmp_path, app_env="development")
    identity = "user-" + "d" * 32
    entry = HttpEntry(
        id=identity,
        endpoint="http://127.0.0.1:9001/chat",
        pinned_ip="127.0.0.1",
        network_zone="approved_private",
        credential_env="AGENTCHAOS_EXTERNAL_SELF",
        enabled=True,
        timeout_seconds=15,
        author_relation="external_developer",
        card=HttpCard(name="OldName", protocol="http-json", revision="v1", billing="free"),
        http=HttpProfile(message_field="message", answer_path="answer"),
    )
    saved = self_service.Saved(
        owner=1, entry=entry, access_token=SecretStr("token-value-1234567890")
    )
    self_service.save(settings, saved)
    assert len(list(self_service.owned(settings, 1))) == 1

    # Replace the encrypted settings while preserving the registered protocol card.
    self_service.write(
        settings, saved.model_copy(update={
            "entry": entry.model_copy(update={"enabled": False, "timeout_seconds": 45}),
        }),
    )
    updated = self_service.read(settings, 1, identity)
    assert updated.entry.enabled is False
    assert updated.entry.timeout_seconds == 45
    assert updated.entry.card.name == "OldName"
    production = settings.model_copy(update={"app_env": "production"})
    assert self_service.read(production, 1, identity) is None

    # Remove deletes file and frees quota slot
    assert self_service.remove(settings, 1, identity) is True
    assert list(self_service.owned(settings, 1)) == []


def test_a03_extended_external_faults_and_compare_compatibility(monkeypatch, tmp_path):
    monkeypatch.setattr(http_runner, "trace_context", lambda *_a, **_k: (None, None))
    settings = _settings(tmp_path, app_env="development")
    # CreateRun accepts all 6 fault types and optional external_fault_turn
    for fault in EXTERNAL_FAULTS:
        req = CreateRun(
            request_id=uuid4(),
            target_version_id=1,
            case_revision_ids=[1],
            external_fault=fault,
            external_fault_turn=2,
        )
        assert req.external_fault == fault
        assert req.external_fault_turn == 2

    # Stubbed perform() verifies http_429, http_503, truncated_response, and latency_spike
    emitted = []
    recorded = []
    sent_calls = []

    class FakeControl:
        def check(self):
            pass

    class FakeRecorder:
        def emit(self, event_type, **payload):
            emitted.append((event_type, payload))

    class FakeCalls:
        def record(self, original, response=None, **kw):
            recorded.append((response, kw))

    class FakePort:
        def send(self, *a, **kw):
            sent_calls.append(kw)
            return {
                "assistant_text": "normal reply",
                "conversation_id": None,
                "retrieved_documents": None,
            }

    entry = HttpEntry(
        id="user-" + "e" * 32,
        endpoint="http://127.0.0.1:9002/chat",
        pinned_ip="127.0.0.1",
        network_zone="approved_private",
        credential_env="AGENTCHAOS_EXTERNAL_SELF",
        enabled=True,
        timeout_seconds=15,
        author_relation="external_developer",
        card=HttpCard(name="FaultTarget", protocol="http-json", revision="v1", billing="free"),
        http=HttpProfile(message_field="message", answer_path="answer"),
    )
    spec = {"turns": [{"user": "hello"}], "assertions": []}
    original = {"request_id": str(uuid4()), "data": {"text": "hello"}}

    # 1. http_429 does NOT call upstream port.send() and records simulated_429
    out_429 = http_runner.perform(
        {"_fresh": True, "state": "pending", "response": None},
        original,
        entry,
        FakePort(),
        settings,
        None,
        1,
        FakeControl(),
        FakeCalls(),
        FakeRecorder(),
        spec,
        1,
        1,
        None,
        [],
        9999999999.0,
        fault="http_429",
    )
    assert out_429["response"] is None
    assert out_429["transport"]["error_kind"] == "simulated_429"
    assert out_429["transport"]["simulated_http_status"] == 429
    assert "http_status" not in out_429["transport"]
    assert recorded == []
    assert len(sent_calls) == 0
    assert any(
        ev[0] == "external.fault.injected" and ev[1]["fault_type"] == "http_429"
        for ev in emitted
    )

    # 2. truncated_response calls upstream once and truncates at boundary
    out_trunc = http_runner.perform(
        {"_fresh": True, "state": "pending", "response": None},
        original,
        entry,
        FakePort(),
        settings,
        None,
        1,
        FakeControl(),
        FakeCalls(),
        FakeRecorder(),
        spec,
        1,
        1,
        None,
        [],
        9999999999.0,
        fault="truncated_response",
    )
    assert out_trunc["response"] is None
    assert out_trunc["transport"]["error_kind"] == "simulated_truncated"
    assert out_trunc["transport"]["http_status"] == 200
    assert len(sent_calls) == 1

    # A short external service timeout also includes the injected delay.
    sleeps = []
    monkeypatch.setattr(
        http_runner, "time", SimpleNamespace(monotonic=lambda: 10.0, sleep=sleeps.append)
    )
    http_runner.perform(
        {"_fresh": True, "state": "pending", "response": None},
        original,
        entry.model_copy(update={"timeout_seconds": 1}),
        FakePort(),
        settings,
        None,
        1,
        FakeControl(),
        FakeCalls(),
        FakeRecorder(),
        spec,
        1,
        1,
        None,
        [],
        30.0,
        fault="latency_spike",
    )
    assert sleeps == [0.75]
    assert sent_calls[-1]["deadline"] == 11.0

    # 3. compare_external_faults accepts http_429 without fault_design mismatch
    base_manifest = {
        "target_version_id": 1,
        "repetitions": 1,
        "seed": 0,
        "limits": {},
        "evaluation": {},
        "target": {"config_hash": "h1"},
        "cases": [],
        "external_fault": None,
    }
    fault_manifest = {**base_manifest, "external_fault": "http_429"}
    cmp_res = compare_external_faults(
        {"run": {"run_id": "run-base", "manifest": base_manifest, "budget": {}}, "executions": []},
        {"run": {"run_id": "run-429", "manifest": fault_manifest, "budget": {}}, "executions": []},
    )
    assert cmp_res["conditions_match"] is True
    assert cmp_res["fault"] == "http_429"
