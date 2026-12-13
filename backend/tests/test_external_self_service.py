"""Personal onboarding guards and the shared scheduler path."""
# ruff: noqa: F811

import json
import os
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_database import TEST_PASSWORD
from test_external_agents import TOKEN, remote  # noqa: F401
from test_reports import lab  # noqa: F401

from app.agents.errors import AgentError
from app.api.auth import get_session_service
from app.api.cases import get_case_service
from app.api.external_agents import get_external_service
from app.auth.service import SessionService
from app.cases.service import CaseService
from app.core.config import Settings
from app.executors.dispatch import dispatch_pending
from app.executors.runner import run_execution
from app.executors.service import RunService
from app.external import self_service as personal
from app.external.cases import CaseFile
from app.external.dify import input_form, validate_inputs
from app.external.registry import credential, entry_for
from app.external.service import ExternalService
from app.external.transport import Client
from app.main import create_app
from app.models import TargetVersion, TestExecution, TestRun, User
from app.schemas.runs import CreateRun
from app.workbench.service import WorkbenchService

URL = "https://my-agent.example.org/agentchaos/v1"
PUBLIC_IP = "93.184.216.34"


@pytest.fixture
def agent_settings(tmp_path):
    return Settings(
        _env_file=None,
        app_env="test",
        external_agent_calls_enabled=True,
        external_agent_web_policy_path=str(tmp_path / "policy.json"),
        external_agent_self_service_key=Fernet.generate_key().decode(),
    )


@pytest.mark.parametrize(
    "address",
    [
        "http://my-agent.example.org/agentchaos/v1",
        "https://127.0.0.1/agentchaos/v1",
        "https://test.internal/agentchaos/v1",
        "https://my-agent.example.org:8443/agentchaos/v1",
        "https://my-agent.example.org/admin",
        "https://my-agent.example.org/../agentchaos/v1",
        "https://my-agent.example.org/agentchaos/v1?token=hidden",
        "https://example.org@my-agent.example.org/agentchaos/v1",
        "https://my-agent.example.org/agentchaos/v1#x",
    ],
)
def test_only_https_protocol_address(address):
    with pytest.raises(AgentError, match="公网 HTTPS"):
        personal.endpoint(address)


def dns_fixture(settings, monkeypatch, owner, addresses):
    queries = []
    proof = personal.challenge(settings, owner, URL)

    def resolve(name, kind, *, lifetime, search):
        assert lifetime == 3 and search is False
        queries.append((name, kind))
        if kind == "TXT":
            return [SimpleNamespace(strings=(proof["value"].encode(),))]
        return [SimpleNamespace(address=address) for address in addresses]

    monkeypatch.setattr(personal, "resolve", resolve)
    return queries


def test_dns_proof_is_bound_to_account_and_rejects_mixed_address_sets(agent_settings, monkeypatch):
    queries = dns_fixture(agent_settings, monkeypatch, 1, [PUBLIC_IP, "10.0.0.1"])
    with pytest.raises(AgentError) as wrong_account:
        personal.pin_ip(agent_settings, 2, URL)
    assert wrong_account.value.code == "external_dns_unverified"
    assert queries == [("_agentchaos.my-agent.example.org.", "TXT")]
    with pytest.raises(AgentError) as mixed:
        personal.pin_ip(agent_settings, 1, URL)
    assert mixed.value.code == "external_dns_address"
    assert personal.challenge(agent_settings, 1, URL) != personal.challenge(
        agent_settings, 1, "https://my-agent.example.org/team/agentchaos/v1"
    )


def test_saved_token_encrypted_and_owner_and_deployment_bound(
    agent_settings, monkeypatch, tmp_path
):
    dns_fixture(agent_settings, monkeypatch, 1, [PUBLIC_IP])
    monkeypatch.setattr(personal, "limited", lambda *_args: None)
    form = personal.Connect(endpoint=URL, name="Mine", revision="v1", access_token=TOKEN)
    record, exists = personal.candidate(agent_settings, 1, form)
    assert not exists
    personal.save(agent_settings, record)
    path = next(tmp_path.rglob("*.agent"))
    assert TOKEN.encode() not in path.read_bytes()
    found, exists = personal.candidate(agent_settings, 1, form)
    assert exists and found == record
    entry = entry_for(agent_settings, "external_http:" + record.entry.id, owner=1)
    assert credential(entry, agent_settings, owner=1) == TOKEN
    other_path = path.parent.parent / "2" / path.name
    other_path.parent.mkdir()
    other_path.write_bytes(path.read_bytes())
    with pytest.raises(AgentError) as mismatched_owner:
        credential(entry, agent_settings, owner=2)
    assert mismatched_owner.value.code == "external_self_store"
    mismatched = agent_settings.model_copy(update={"executor_namespace": "different"})
    assert personal.read(mismatched, 1, entry.id) is None
    with pytest.raises(AgentError):
        personal.candidate(agent_settings, 1, form.model_copy(update={"name": "Changed"}))


@pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="needs disposable MySQL/Redis")
def test_operator_self_onboards_and_uses_scheduler_without_reviewer(
    lab, remote, monkeypatch, tmp_path
):
    engine, redis, base, *_ = lab
    local_entry, local_settings, _ = remote
    settings = base.model_copy(
        update={
            "app_env": "test",
            "mysql_database": engine.url.database,
            "external_agent_calls_enabled": True,
            "external_agent_registry_path": "",
            "external_agent_web_policy_path": str(tmp_path / "policy.json"),
            "external_agent_self_service_key": agent_secret(),
        }
    )
    (tmp_path / "policy.json").write_text('{"profiles":[]}', encoding="utf-8")
    queries = dns_fixture(settings, monkeypatch, 1, [PUBLIC_IP])
    operations = []
    original = Client.call

    def network(self, body, *, deadline=None):
        assert self.owner == 1
        assert self.entry.endpoint == URL and self.entry.pinned_ip == PUBLIC_IP
        received = self._access_token or credential(self.entry, self.settings, owner=self.owner)
        assert received == TOKEN
        operations.append(body["operation"])
        return original(Client(local_entry, local_settings), body, deadline=deadline)

    monkeypatch.setattr(Client, "call", network)

    with Session(engine) as session:
        other = session.scalar(select(User.id).where(User.username == "t15_other"))
        reviewer = session.scalar(select(User.id).where(User.role == "reviewer"))
    svc = ExternalService(engine, settings)
    form = personal.Connect(
        endpoint=URL,
        name=local_entry.card.name,
        revision=local_entry.card.revision,
        access_token=TOKEN,
    )
    assert svc.definitions(1)["self_service_enabled"] is True
    with pytest.raises(AgentError):
        svc.connect(other, form)
    assert operations == []
    app = create_app()
    app.dependency_overrides[get_case_service] = lambda: CaseService(engine, redis, settings)
    app.dependency_overrides[get_external_service] = lambda: svc
    with TestClient(app) as api:
        endpoint = "/api/v1/external-agents/self-service"
        auth = ("demo_operator", TEST_PASSWORD)
        body = {**form.model_dump(exclude={"access_token"}), "access_token": TOKEN}
        assert api.post(endpoint + "/connect", json=body).status_code == 401
        challenge = api.post(endpoint + "/challenge", json={"endpoint": URL}, auth=auth)
        assert challenge.status_code == 200
        assert challenge.json()["data"]["name"] == "_agentchaos.my-agent.example.org"
        response = api.post(endpoint + "/connect", json=body, auth=auth)
        assert response.status_code == 200 and TOKEN not in response.text
        registered = response.json()["data"]
    assert registered["created"]
    assert not svc.connect(1, form)["created"]
    assert not svc.definitions(other)["items"]
    assert not svc.definitions(reviewer)["self_service_enabled"]
    with pytest.raises(AgentError):
        svc.inspect(other, registered["registered_id"])
    assert operations == ["capabilities"]
    assert [q[1] for q in queries] == ["TXT", "TXT", "A"]

    kind = "external_http:" + registered["registered_id"]
    dsl = CaseFile.model_validate(
        {
            "target_kind": kind,
            "case": {
                "case_key": "PERSONAL-" + uuid4().hex[:12].upper(),
                "revision": 1,
                "family_key": "personal-case",
                "category": "normal",
                "dataset_split": "dev",
                "reference_clock": "2026-11-19T10:00:00+08:00",
                "turns": [{"user": "你好"}, {"user": "请核对第二轮"}],
                "assertions": [{"type": "reply_literals", "contains": ["收到"], "excludes": []}],
            },
        }
    )
    with pytest.raises(AgentError):
        svc.import_case(other, dsl)
    case = svc.import_case(1, dsl)
    assert case["review_status"] == "draft" and case["runnable"]
    assert svc.cases(1)["items"][0]["id"] == case["id"]
    assert not svc.cases(reviewer)["items"] and not svc.cases(other)["items"]
    assert any(c["id"] == case["id"] for c in WorkbenchService(engine, settings).cases(1)["items"])
    assert not any(
        c["id"] == case["id"] for c in WorkbenchService(engine, settings).cases(other)["items"]
    )

    runs = RunService(engine, settings)
    args = CreateRun(
        request_id=uuid4(),
        target_version_id=registered["version_id"],
        case_revision_ids=[case["id"]],
    )
    with pytest.raises(AgentError):
        runs.create(other, args)
    run = runs.create(1, args)
    execution = runs.read(1, run)["executions"][0]["execution_id"]
    with Session(engine) as session:
        original_run = session.scalar(select(TestRun).where(TestRun.run_uuid == run))
        original_execution = session.scalar(
            select(TestExecution).where(TestExecution.execution_uuid == execution)
        )
        for owner, content_hash in [(other, case["content_hash"]), (1, "f" * 64)]:
            with (
                pytest.raises(OperationalError, match="approved_case_required"),
                session.begin_nested(),
            ):
                attempt = TestRun(
                    run_uuid=str(uuid4()),
                    created_by=owner,
                    target_version_id=original_run.target_version_id,
                    manifest_json=original_run.manifest_json,
                    manifest_hash=original_run.manifest_hash,
                    budget_json=original_run.budget_json,
                )
                session.add(attempt)
                session.flush()
                session.add(
                    TestExecution(
                        execution_uuid=str(uuid4()),
                        run_id=attempt.id,
                        case_revision_id=case["id"],
                        repeat_no=1,
                        seed=0,
                        scope_id="test:" + str(uuid4()),
                        session_id=str(uuid4()),
                        input_snapshot_json={
                            **original_execution.input_snapshot_json,
                            "content_hash": content_hash,
                        },
                    )
                )
                session.flush()
    assert runs.can_consume(execution)
    published = []
    assert dispatch_pending(engine, settings, publisher=published.append)["published"] == 1
    assert published == [execution]
    result = run_execution(engine, redis, settings, execution)
    assert result["status"] == "passed"
    assert operations == ["capabilities", "capabilities", "prepare", "execute", "execute"]
    assert TOKEN not in str(runs.read(1, run))


def agent_secret():
    from pydantic import SecretStr

    return SecretStr(Fernet.generate_key().decode())


def test_dify_required_fields_are_projected_without_remote_defaults():
    schema = input_form(
        {
            "user_input_form": [
                {
                    "text-input": {
                        "variable": "topic",
                        "label": "主题",
                        "required": True,
                        "max_length": 10,
                        "default": "synthetic-private-default",
                    }
                },
                {"paragraph": {"variable": "context", "required": True}},
                {"number": {"variable": "count", "required": True}},
                {"select": {"variable": "team", "required": True, "options": ["a", "b"]}},
                {"checkbox": {"variable": "confirmed", "required": True}},
                {"file": {"variable": "optional_file", "required": False}},
            ]
        }
    )
    assert schema == {
        "status": "available",
        "fields": [
            {"variable": "topic", "label": "主题", "type": "text-input", "max_length": 10},
            {"variable": "context", "label": "context", "type": "paragraph"},
            {"variable": "count", "label": "count", "type": "number"},
            {"variable": "team", "label": "team", "type": "select", "options": ["a", "b"]},
            {"variable": "confirmed", "label": "confirmed", "type": "checkbox"},
        ],
    }
    inputs = {"topic": "测试", "context": "示例", "count": 0, "team": "b", "confirmed": False}
    validate_inputs(schema, inputs)
    for key, invalid in [
        ("topic", "   "),
        ("topic", "x" * 11),
        ("context", None),
        ("count", True),
        ("count", "0"),
        ("count", float("inf")),
        ("team", "unknown"),
        ("confirmed", "false"),
    ]:
        with pytest.raises(AgentError, match=key):
            validate_inputs(schema, {**inputs, key: invalid})
    assert input_form({"user_input_form": []}) == {"status": "available", "fields": []}


@pytest.mark.parametrize(
    ("form", "reason"),
    [
        (None, "invalid_form"),
        ([{"text-input": {"variable": "a"}}], "invalid_form"),
        ([{"text-input": {"variable": "a", "required": "false"}}], "invalid_form"),
        ([{"text-input": {"variable": "__proto__", "required": True}}], "invalid_form"),
        (
            [
                {"text-input": {"variable": "a", "required": True}},
                {"number": {"variable": "a", "required": False}},
            ],
            "invalid_form",
        ),
        ([{"select": {"variable": "a", "required": True, "options": ["a", "a"]}}], "invalid_form"),
        (
            [{"select": {"variable": "a", "required": True, "options": ["[REDACTED]"]}}],
            "invalid_form",
        ),
        ([{"text-input": {"variable": "a", "required": True, "hide": True}}], "unsupported_field"),
        ([{"file": {"variable": "file", "required": True}}], "unsupported_field"),
    ],
)
def test_dify_discovery_does_not_guess_an_uncertain_form(form, reason):
    assert input_form({"user_input_form": form}) == {"status": "unavailable", "reason": reason}


@pytest.mark.parametrize("inputs", [None, [], "{}", True])
def test_invalid_dify_inputs_shape_stops_before_dns(agent_settings, monkeypatch, inputs):
    monkeypatch.setattr(personal, "pin_ip", lambda *_: pytest.fail("Invalid inputs triggered DNS"))
    form = personal.Connect(
        protocol="dify",
        endpoint="https://api.dify.ai/v1",
        name="Dify",
        revision="v1",
        access_token=TOKEN,
        http=personal.HttpProfile(body_fields={"inputs": inputs}),
    )
    with pytest.raises(AgentError, match="JSON 对象"):
        personal.candidate(agent_settings, 1, form)


def test_dify_inputs_cannot_copy_the_connection_secret(agent_settings, monkeypatch):
    monkeypatch.setattr(
        personal, "pin_ip", lambda *_: pytest.fail("Copied credentials triggered DNS")
    )
    token = 'synthetic-key-with-"and\\'
    form = personal.Connect(
        protocol="dify",
        endpoint="https://api.dify.ai/v1",
        name="Dify",
        revision="v1",
        access_token=token,
        http=personal.HttpProfile(body_fields={"inputs": {"topic": token}}),
    )
    with pytest.raises(AgentError, match="字段映射") as error:
        personal.candidate(agent_settings, 1, form)
    assert token not in str(error.value)


@pytest.fixture
def dify_probe(lab, monkeypatch, tmp_path):
    engine, redis, base, *_ = lab
    settings = base.model_copy(
        update={
            "app_env": "test",
            "mysql_database": engine.url.database,
            "external_agent_calls_enabled": True,
            "external_agent_registry_path": "",
            "external_agent_web_policy_path": str(tmp_path / "policy.json"),
            "external_agent_self_service_key": agent_secret(),
        }
    )
    (tmp_path / "policy.json").write_text('{"profiles":[]}', encoding="utf-8")
    service = ExternalService(engine, settings)
    app = create_app()
    browser_sessions = SessionService(engine, redis, settings)
    monkeypatch.setattr("app.auth.service.get_session_service", lambda: browser_sessions)
    app.dependency_overrides[get_session_service] = lambda: browser_sessions
    app.dependency_overrides[get_case_service] = lambda: CaseService(engine, redis, settings)
    app.dependency_overrides[get_external_service] = lambda: service
    limits, queries, requests = [], [], []
    reply = {"status": 200, "body": {"user_input_form": []}}

    def resolve(name, kind, *, lifetime, search):
        assert lifetime == 3 and search is False
        queries.append((name, kind))
        if kind == "TXT":
            return [SimpleNamespace(strings=(reply["proof"].encode(),))]
        assert kind == "A"
        return [SimpleNamespace(address=PUBLIC_IP)]

    class ParametersPool:
        def __init__(self, *, retries, network_backend, **_):
            assert retries == 0 and network_backend.ip == PUBLIC_IP

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        @contextmanager
        def stream(self, method, url, *, headers, content, **_):
            assert method == "GET" and url == reply["url"] and not content
            assert headers["Authorization"] == "Bearer " + TOKEN
            requests.append(url)
            yield SimpleNamespace(
                status=reply["status"],
                headers=[(b"Content-Type", b"application/json")],
                iter_stream=lambda: iter([json.dumps(reply["body"]).encode()]),
            )

    monkeypatch.setattr(personal, "resolve", resolve)
    monkeypatch.setattr(personal, "limited", lambda _settings, owner: limits.append(owner))
    monkeypatch.setattr("app.external.transport.httpcore.ConnectionPool", ParametersPool)
    with TestClient(app) as api:
        yield api, settings, reply, queries, requests, limits


@pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="needs disposable MySQL/Redis")
def test_member_can_register_manage_and_archive_own_workflow(dify_probe):
    api, settings, upstream, _, _, _ = dify_probe
    service = api.app.dependency_overrides[get_external_service]()
    owner_name, peer_name = [f"member_{uuid4().hex[:10]}" for _ in range(2)]
    with Session(service.engine) as db, db.begin():
        for name in (owner_name, peer_name):
            db.add(User(username=name, role="user", enabled=True,
                        password_hash=db.get(User, 1).password_hash))

    def login(client, username):
        origin = "http://testserver"
        client.headers.update({"Origin": origin, "X-AC-Origin": origin})
        response = client.post("/api/v1/auth/login", json={
            "username": username, "password": TEST_PASSWORD,
        })
        assert response.status_code == 200, response.text
        record = response.json()["data"]
        client.headers["X-CSRF-Token"] = record["csrf_token"]
        return record["user_id"]

    owner = login(api, owner_name)
    endpoint = "https://dify.example.org/v1"
    upstream.update(
        url=endpoint + "/parameters",
        proof=personal.challenge(settings, owner, endpoint, protocol="dify-workflow")["value"],
        body={"user_input_form": [
            {"text-input": {"variable": "question", "required": True}},
            {"text-input": {"variable": "department", "required": True}},
        ]},
    )
    prefix = "/api/v1/external-agents/self-service"
    body = {
        "protocol": "dify-workflow", "endpoint": endpoint, "name": "接待流程",
        "revision": "v1", "access_token": TOKEN,
        "http": {"message_field": "question", "body_fields": {"inputs": {"department": "服务台"}}},
    }
    discovery = api.post(prefix + "/dify-inputs", json=body)
    assert discovery.status_code == 200, discovery.text
    connected = api.post(prefix + "/connect", json={
        **body, "expected_inputs_hash": discovery.json()["data"]["schema_hash"],
    })
    assert connected.status_code == 200, connected.text
    record = connected.json()["data"]
    identity, previous_version = record["registered_id"], record["version_id"]
    path = f"{prefix}/{identity}"
    with TestClient(api.app) as peer:
        login(peer, peer_name)
        assert peer.patch(path, json={"enabled": False}).status_code == 404
        assert peer.delete(path).status_code == 404

    with Session(service.engine) as db:
        frozen = db.get(TargetVersion, previous_version).model_config_json
    updated = api.patch(path, json={"name": "接待助手", "timeout_seconds": 55, "enabled": False})
    assert updated.status_code == 200, updated.text
    change = updated.json()["data"]
    assert change["name"] == "接待助手" and change["version_id"] != previous_version
    stored = personal.read(settings, owner, identity)
    assert stored.entry.card.name == "接待流程" and stored.entry.timeout_seconds == 55
    assert api.patch(path, json={"enabled": True}).status_code == 200
    assert api.delete(path).status_code == 200
    assert api.delete(path).status_code == 200
    assert personal.read(settings, owner, identity) is None
    rejected = api.post(prefix + "/connect", json=body)
    assert rejected.json()["error"]["code"] == "external_self_archived"
    with Session(service.engine) as db:
        assert db.get(TargetVersion, previous_version).model_config_json == frozen
        assert db.get(TargetVersion, change["version_id"]).model_config_json != frozen


@pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="needs disposable MySQL/Redis")
def test_dify_discovery_and_save_share_guarded_parameters_read(dify_probe, tmp_path):
    api, settings, reply, queries, requests, limits = dify_probe
    endpoint = "https://dify.example.org/team/v1"
    auth = ("demo_operator", TEST_PASSWORD)
    prefix = "/api/v1/external-agents/self-service"
    body = {
        "protocol": "dify",
        "endpoint": endpoint,
        "name": "我的 Dify",
        "revision": "v1",
        "access_token": TOKEN,
    }
    reply["url"] = endpoint + "/parameters"
    reply["body"] = {
        "user_input_form": [
            {
                "text-input": {
                    "variable": "topic",
                    "label": "主题",
                    "required": True,
                    "default": "upstream-private-default",
                }
            }
        ],
        "opening_statement": TOKEN,
    }
    assert api.post(prefix + "/dify-inputs", json=body).status_code == 401
    assert (
        api.post(
            prefix + "/dify-inputs", json={**body, "protocol": "http-json"}, auth=auth
        ).status_code
        == 400
    )
    reply["proof"] = "invalid-dns-proof"
    rejected = api.post(prefix + "/dify-inputs", json=body, auth=auth)
    assert rejected.json()["error"]["code"] == "external_dns_unverified"
    assert requests == []
    reply["proof"] = personal.challenge(settings, 1, endpoint, protocol="dify")["value"]
    result = api.post(prefix + "/dify-inputs", json=body, auth=auth)
    assert (
        result.status_code == 200
        and TOKEN not in result.text
        and "upstream-private-default" not in result.text
    )
    schema = result.json()["data"]
    assert schema["fields"] == [{"variable": "topic", "label": "主题", "type": "text-input"}]
    assert requests == [reply["url"]] and not list(tmp_path.rglob("*.agent"))
    invalid = api.post(prefix + "/connect", json=body, auth=auth)
    assert invalid.json()["error"]["code"] == "external_dify_inputs_invalid"
    payload = {
        **body,
        "expected_inputs_hash": schema["schema_hash"],
        "http": {"body_fields": {"inputs": {"topic": "测试用语"}}},
    }
    reply["body"]["user_input_form"].append({"number": {"variable": "new_count", "required": True}})
    changed = api.post(prefix + "/connect", json=payload, auth=auth)
    assert changed.json()["error"]["code"] == "external_dify_inputs_changed"
    assert not list(tmp_path.rglob("*.agent"))
    reply["body"]["user_input_form"].pop()
    accepted = api.post(prefix + "/connect", json=payload, auth=auth)
    assert accepted.status_code == 200 and TOKEN not in accepted.text
    record = personal.read(settings, 1, accepted.json()["data"]["registered_id"])
    assert record.entry.http.body_fields["inputs"] == {"topic": "测试用语"}
    assert set(requests) == {reply["url"]} and len(requests) == 4
    assert queries[0] == ("_agentchaos.dify.example.org.", "TXT") and limits == [1] * 5


@pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="needs disposable MySQL/Redis")
@pytest.mark.parametrize(
    ("parameters", "reason"),
    [
        (
            {"user_input_form": [{"file": {"variable": "file", "required": True}}]},
            "unsupported_field",
        ),
        ({"opening_statement": "", "system_parameters": {"file_size_limit": 10}}, "invalid_form"),
    ],
)
def test_dify_manual_fallback_still_requires_a_valid_parameters_response(
    dify_probe, tmp_path, parameters, reason
):
    api, settings, reply, queries, requests, _ = dify_probe
    auth = ("demo_operator", TEST_PASSWORD)
    prefix = "/api/v1/external-agents/self-service"
    body = {
        "protocol": "dify",
        "endpoint": "https://api.dify.ai/v1",
        "name": "Dify Cloud",
        "revision": "v1",
        "access_token": TOKEN,
        "http": {
            "body_fields": {
                "inputs": {
                    "file": {
                        "transfer_method": "local_file",
                        "upload_file_id": "sample-fixture-id",
                    },
                }
            }
        },
    }
    reply.update(status=401, body={"message": TOKEN}, url="https://api.dify.ai/v1/parameters")
    unauthorized = api.post(prefix + "/dify-inputs", json=body, auth=auth)
    assert unauthorized.status_code == 503 and TOKEN not in unauthorized.text
    assert api.post(prefix + "/connect", json=body, auth=auth).status_code == 503
    assert not list(tmp_path.rglob("*.agent"))
    reply.update(status=200, body=parameters)
    result = api.post(prefix + "/dify-inputs", json=body, auth=auth)
    assert result.json()["data"]["reason"] == reason
    accepted = api.post(prefix + "/connect", json=body, auth=auth)
    assert accepted.status_code == 200
    assert (
        personal.read(settings, 1, accepted.json()["data"]["registered_id"]).entry.http.body_fields[
            "inputs"
        ]
        == body["http"]["body_fields"]["inputs"]
    )
    assert queries == [("api.dify.ai.", "A")] * 4 and len(requests) == 4
