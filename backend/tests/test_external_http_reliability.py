"""Mapped HTTP acceptance on isolated SQL/Redis and a separate loopback Agent API."""
# ruff: noqa: F811

import json
import os
from datetime import timedelta
from http.server import ThreadingHTTPServer
from threading import Event, Thread
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_reports import lab  # noqa: F401

from app.agents.errors import AgentError
from app.evidence.reader import TraceReader
from app.executors.runner import run_execution
from app.executors.service import RunService
from app.external import otel, self_service
from app.external.cases import CaseFile
from app.external.receipts import reconcile
from app.external.registry import entry_for
from app.external.service import ExternalService
from app.external.transport import saved_diagnostic
from app.main import create_app
from app.models import TestExecution, TraceEvent, User
from app.reports.service import ReportService
from app.schemas.reports import ExportReport
from app.schemas.runs import CreateRun
from app.workbench.workflow import WorkflowService
from examples.external_http.server import POLICY, Helpdesk, handler

pytestmark = pytest.mark.skipif(
    os.getenv("AC_INTEGRATION") != "1", reason="isolated MySQL and Redis"
)


def case_for(entry):
    key = "EXT-" + uuid4().hex[:12].upper()
    return CaseFile.model_validate(
        {
            "target_kind": f"external_http:{entry}",
            "case": {
                "schema_version": "external-reliability-1",
                "case_key": key,
                "revision": 1,
                "family_key": key,
                "category": "normal",
                "dataset_split": "dev",
                "reference_clock": "2026-11-20T12:00:00+08:00",
                "turns": [{"user": "查退货政策"}, {"user": "创建工单"}],
                "assertions": [
                    {"type": "reply_literals", "contains": ["工单已创建"]},
                    {
                        "type": "external_retrieval_top_k",
                        "k": 1,
                        "document_ids": [POLICY],
                        "turn": 1,
                    },
                    {
                        "type": "external_tool_sequence",
                        "steps": [
                            {"name": "lookup_policy", "arguments": {"policy_id": POLICY}},
                            {"name": "create_ticket", "arguments": {"category": "return"}},
                        ],
                    },
                    {"type": "external_fact_equals", "path": "write_count", "value": 1},
                ],
            },
        }
    )


@pytest.fixture
def mapped(lab, tmp_path, monkeypatch, request):
    engine, redis, original, *_ = lab
    registry = tmp_path / "registry.json"
    policy = tmp_path / "policy.json"
    policy.write_text('{"profiles":[]}', encoding="utf-8")
    settings = original.model_copy(
        update={
            "app_env": "test",
            "mysql_database": engine.url.database,
            "external_agent_calls_enabled": True,
            "external_agent_web_policy_path": str(policy),
            "external_agent_self_service_key": SecretStr(Fernet.generate_key().decode()),
            "external_agent_registry_path": str(registry),
        }
    )
    monkeypatch.setattr("app.api.external_agents.get_settings", lambda: settings)
    credential = uuid4().hex
    monkeypatch.setenv("AGENTCHAOS_EXTERNAL_HELPDESK", credential)
    export_enabled = {"value": True}
    with TestClient(create_app()) as client:

        def export(payload, dify):
            if not export_enabled["value"]:
                return
            token = otel.exporter_token(settings, 1, "dify-test" if dify else "mapped-test")
            response = client.post(
                "/api/v1/external-agents/otlp/v1/traces",
                headers={"Authorization": "Bearer " + token},
                json=payload,
            )
            assert response.status_code == 200, response.text

        store = Helpdesk(tmp_path / "tickets.sqlite")
        override = {}

        class TestAgent(handler(store, credential, export)):
            def do_POST(self):
                post = override.get("post")
                if post is None:
                    super().do_POST()
                elif self.allowed():
                    self.rfile.read(int(self.headers["Content-Length"]))
                    post(self)

        server = ThreadingHTTPServer(("127.0.0.1", 0), TestAgent)
        port = server.server_address[1]
        common = {
            "pinned_ip": "127.0.0.1",
            "network_zone": "approved_private",
            "credential_env": "AGENTCHAOS_EXTERNAL_HELPDESK",
            "timeout_seconds": getattr(request, "param", 20),
            "author_relation": "project_example",
            "enabled": True,
            "cost_upper_microusd": 2,
        }
        targets = [
            {
                **common,
                "endpoint": f"http://127.0.0.1:{port}/chat",
                "id": "mapped-test",
                "http": {
                    "session_field": "session_id",
                    "session_path": "session_id",
                    "retrieval_path": "metadata.documents",
                    "readback_path": "/facts",
                    "sandbox_tool_fault": True,
                },
                "card": {
                    "protocol": "http-json",
                    "name": "Standalone HTTP",
                    "revision": "v1",
                    "billing": "external_account",
                },
            },
            {
                **common,
                "endpoint": f"http://127.0.0.1:{port}/v1/chat-messages",
                "id": "dify-test",
                "http": {
                    "message_field": "query",
                    "session_field": "conversation_id",
                    "session_path": "conversation_id",
                    "retrieval_path": "metadata.retriever_resources",
                    "readback_path": "/facts",
                    "body_fields": {"inputs": {}, "response_mode": "streaming"},
                },
                "card": {
                    "protocol": "dify",
                    "name": "Standalone Dify shape",
                    "revision": "v1",
                    "billing": "external_account",
                },
            },
        ]
        registry.write_text(
            json.dumps({"schema_version": "agentchaos-external-registry-1", "targets": targets}),
            encoding="utf-8",
        )
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield engine, redis, settings, store, export_enabled, override
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=4)


def queue_case(run_service, version, case_id, fault=None):
    identifier = run_service.create(
        1,
        CreateRun(
            request_id=uuid4(),
            target_version_id=version,
            case_revision_ids=[case_id],
            external_fault=fault,
        ),
    )
    execution = run_service.read(1, identifier)["executions"][0]["execution_id"]
    return identifier, execution


def run_case(engine, redis, settings, run_service, version, case_id, fault=None):
    identifier, execution = queue_case(run_service, version, case_id, fault)
    result = run_execution(engine, redis, settings, execution)
    return identifier, execution, result


def test_http_evidence_fault_pairs_and_readback_without_resending(mapped):
    engine, redis, settings, sandbox, _, _ = mapped
    service = ExternalService(engine, settings)
    inspection = service.inspect(1, "mapped-test")
    assert inspection["configuration_valid"] and not inspection["connected"]
    item = service.register(1, "mapped-test", inspection["config_hash"])
    draft = service.import_case(1, case_for("mapped-test"))
    service.review(2, draft["id"], draft["content_hash"], "approved")
    runs, reports = RunService(engine, settings), ReportService(engine, settings)
    outcomes = {}
    for fault in (None, "response_timeout", "tool_error"):
        run, execution, result = run_case(
            engine,
            redis,
            settings,
            runs,
            item["version_id"],
            draft["id"],
            fault,
        )
        assert result["status"] == ("inconclusive" if fault == "response_timeout" else "passed"), (
            result
        )
        report = reports.read(1, run)
        record = report["executions"][0]
        assert record["before"]["data"]["write_count"] == 0
        assert record["after"]["data"]["write_count"] == 1
        assert record["after"]["data"]["request_count"] == 1
        assert report["run"]["manifest"]["external_fault"] == fault
        evidence = record["output"]["external_evidence"]
        assert evidence["rounds"][0]["documents"] == [POLICY]
        assert evidence["rounds"][1]["trace"]["complete"]
        if fault == "tool_error":
            assert evidence["transport"]["tool_fault_observed"]
        if fault == "response_timeout":
            assert record["output"]["assistant_text"] is None
            assert report["run"]["summary"]["external"]["held_upper"] == 0
            transport = evidence["transport"]
            intents = runs.read(1, run)["executions"][0]["timing"]["external_intents"]
            diagnostic = intents[transport["request_id"]]["transport_error"]
            assert diagnostic["status"] == "receipt_timeout"
            assert diagnostic["error_kind"] == "simulated_timeout"
            assert "http_status" not in diagnostic
            receipt = reconcile(engine, settings, 1, run, execution)
            assert (
                receipt["inputs_resent"] == 0 and receipt["items"][0]["status"] == "fact_observed"
            )
            fact = receipt["items"][0]["fact"]["data"]
            assert sandbox.facts(fact["request_id"], fact["session_id"])["request_count"] == 1
            assert runs.read(1, run)["executions"][0]["status"] == "inconclusive"
        outcomes[fault] = run
    pair = reports.fault_comparison(1, outcomes[None], outcomes["response_timeout"])
    assert pair["conditions_match"] and pair["pairs"][0]["fault"]["transport"] == "receipt_timeout"
    assert len(reports.export(1, outcomes[None], ExportReport(request_id=uuid4()))["items"]) == 3


@pytest.mark.parametrize(("fault", "sent"), [("http_429", 0), ("http_503", 0),
                                             ("truncated_response", 1), ("latency_spike", 2)])
def test_external_fault_worker_keeps_requested_round_and_actual_usage(mapped, fault, sent):
    engine, redis, settings, _, _, _ = mapped
    service = ExternalService(engine, settings)
    checked = service.inspect(1, "mapped-test")
    item = service.register(1, "mapped-test", checked["config_hash"])
    draft = service.import_case(1, case_for("mapped-test"))
    service.review(2, draft["id"], draft["content_hash"], "approved")
    runs = RunService(engine, settings)
    values = CreateRun(
        request_id=uuid4(), target_version_id=item["version_id"], case_revision_ids=[draft["id"]],
        external_fault=fault, external_fault_turn=1,
    )
    with pytest.raises(AgentError) as out_of_range:
        runs.create(1, values.model_copy(update={"external_fault_turn": 3}))
    assert out_of_range.value.code == "external_fault_turn_out_of_range"
    run = runs.create(1, values)
    execution = runs.read(1, run)["executions"][0]["execution_id"]
    assert run_execution(engine, redis, settings, execution)["status"] in {
        "passed", "failed", "inconclusive",
    }
    reports = ReportService(engine, settings)
    report = reports.read(1, run)
    saved = report["executions"][0]
    assert saved["observed_external_fault_turn"] == 1
    assert saved["usage"]["external"]["calls_started"] == sent
    summary = report["run"]["summary"]["external"]
    assert summary["held_upper"] == 0
    assert summary["charged_upper"] == sent * report["run"]["manifest"]["target"]["external"][
        "cost_upper_microusd"
    ]
    reproduction = WorkflowService(engine, settings).source(1, run)
    assert reproduction["configuration"]["external_fault_turn"] == 1
    if not sent:
        transport = saved["output"]["external_evidence"]["transport"]
        assert transport["status"] == "simulated_no_request"
        assert reconcile(engine, settings, 1, run, execution)["items"] == []


@pytest.mark.parametrize("mapped", [2], indirect=True)
@pytest.mark.parametrize(
    ("response", "http_status", "content_type", "kind", "message"),
    [
        ("rejected", 400, "application/json", "http_status", "请核对必填字段"),
        ("interrupted", 400, "application/json", "http_status", "请核对必填字段"),
        ("upstream_error", 502, "application/problem+json", "http_status", "非预期"),
        ("missing_reply", 200, "application/json", "answer_mapping", "请核对回复路径"),
        ("dify_missing_session", 200, "text/event-stream", "session_mapping", "会话字段映射"),
        ("timeout", None, None, "timeout", "响应超时"),
        ("partial_timeout", 200, "application/json", "timeout", "响应超时"),
        ("html", 200, "text/html", "media_type", "不支持的响应类型"),
        ("other_media_type", 200, None, "media_type", "不支持的响应类型"),
        ("bad_json", 200, "application/json", "invalid_response", "无法解析"),
        ("oversized", 200, "application/json", "invalid_response", "无法解析"),
        ("unsupported_encoding", 200, "application/json", "encoding", "不支持的响应编码"),
        ("local_error", None, None, "unknown", "保留原请求标识"),
    ],
)
def test_http_response_diagnostics(
    mapped, response, http_status, content_type, kind, message, monkeypatch
):
    engine, redis, settings, _, _, override = mapped
    requests = []
    stop = Event()
    secret_echo = os.environ["AGENTCHAOS_EXTERNAL_HELPDESK"]
    private_header = "synthetic-private-header-" + uuid4().hex
    private_body = "synthetic-private-body-" + uuid4().hex
    endpoint = "dify-test" if response == "dify_missing_session" else "mapped-test"

    def write_response(handler, body, *, media_type=None, encoding=None, partial=False):
        handler.send_response(http_status)
        handler.send_header("Content-Type", media_type or f"{content_type}; name={private_header}")
        handler.send_header("Set-Cookie", "synthetic=" + private_header)
        if encoding:
            handler.send_header("Content-Encoding", encoding)
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body[:8] if partial else body)
        if partial:
            stop.wait(5)

    def post(handler):
        requests.append(handler.headers["X-Request-ID"])
        if response == "timeout":
            stop.wait(5)
        elif response == "other_media_type":
            write_response(handler, b"", media_type="application/x-" + secret_echo)
        elif response == "dify_missing_session":
            body = b"".join(
                b"data: " + json.dumps(event).encode() + b"\n\n"
                for event in [
                    {"event": "message", "answer": private_body},
                    {"event": "message_end"},
                ]
            )
            write_response(handler, body)
        elif response == "bad_json":
            write_response(handler, private_body.encode())
        elif response == "oversized":
            write_response(handler, private_body.encode().ljust(262145, b"x"))
        else:
            write_response(
                handler,
                json.dumps({"detail": private_body, "authorization": secret_echo}).encode(),
                encoding="gzip" if response == "unsupported_encoding" else None,
                partial=response == "partial_timeout",
            )

    if response == "local_error":

        def unavailable(*args, **kwargs):
            raise AgentError(private_header, private_body, 503)

        monkeypatch.setattr("app.external.http_runner.HttpPort.send", unavailable)

    override["post"] = post
    service = ExternalService(engine, settings)
    inspection = service.inspect(1, endpoint)
    item = service.register(1, endpoint, inspection["config_hash"])
    content = case_for(endpoint).model_dump(mode="json")
    content["case"]["turns"] = content["case"]["turns"][:1]
    content["case"]["assertions"] = [{"type": "reply_literals", "contains": ["预期回答"]}]
    draft = service.import_case(1, CaseFile.model_validate(content))
    service.review(2, draft["id"], draft["content_hash"], "approved")
    runs = RunService(engine, settings)
    run, execution = queue_case(runs, item["version_id"], draft["id"])
    try:
        if response == "interrupted":

            class WorkerStopped(BaseException):
                pass

            def stop_worker(*args, **kwargs):
                raise WorkerStopped

            with monkeypatch.context() as patch:
                patch.setattr("app.external.http_runner.otel.collect", stop_worker)
                with pytest.raises(WorkerStopped):
                    run_execution(engine, redis, settings, execution)
            with Session(engine) as db, db.begin():
                row = db.scalar(
                    select(TestExecution).where(TestExecution.execution_uuid == execution)
                )
                intent = row.timing_json["external_intents"][requests[0]]
                assert intent["state"] == "unknown"
                assert intent["transport_error"]["http_status"] == 400
                row.lease_until -= timedelta(seconds=settings.executor_lease_seconds + 1)
        result = run_execution(engine, redis, settings, execution)
    finally:
        stop.set()
    assert result["status"] == "inconclusive"
    report = ReportService(engine, settings).read(1, run)
    saved = report["executions"][0]
    transport = saved["output"]["external_evidence"]["transport"]
    sent = [] if response == "local_error" else [transport["request_id"]]
    assert requests == sent
    assert transport["status"] == "unknown"
    assert transport["error_kind"] == kind
    assert message in transport["reason"]
    assert transport.get("http_status") == http_status
    assert transport.get("content_type") == content_type
    diagnostic = {key: value for key, value in transport.items() if key != "event_id"}
    with Session(engine) as db:
        row = db.scalar(select(TestExecution).where(TestExecution.execution_uuid == execution))
        events = list(
            db.scalars(select(TraceEvent.payload_json).where(TraceEvent.execution_id == row.id))
        )
        assert (
            row.timing_json["external_intents"][transport["request_id"]]["transport_error"]
            == diagnostic
        )
        assert row.final_output_json["external_evidence"]["transport"] == transport
        summaries = [
            event["payload"].get("summary", {})
            for event in events
            if event["payload"]["kind"] == "state.changed"
        ]
        [evidence_event] = [
            item for item in summaries if item.get("kind") == "external_http_evidence"
        ]
        assert {key: evidence_event[key] for key in diagnostic} == diagnostic
        serialized = json.dumps(
            [row.timing_json, row.final_output_json, events, report], ensure_ascii=False
        )
        assert all(
            secret not in serialized for secret in (secret_echo, private_header, private_body)
        )
    snapshot = TraceReader(engine, settings).snapshot(1, run)
    assert (
        snapshot["executions"][0]["timing"]["external_intents"][transport["request_id"]][
            "transport_error"
        ]
        == diagnostic
    )
    receipt = reconcile(engine, settings, 1, run, execution)
    assert receipt["inputs_resent"] == 0 and requests == sent
    assert [item["request_id"] for item in receipt["items"]] == [transport["request_id"]]
    assert runs.read(1, run)["executions"][0]["status"] == "inconclusive"


def test_saved_diagnostic_projects_legacy_fields_and_rejects_unrelated_requests():
    request_id = str(uuid4())
    legacy = {
        "request_id": request_id,
        "status": "unknown",
        "http_status": 400,
        "content_type": "application/json; secret=fixture-only",
        "reason": "fixture-only",
        "code": "fixture-only",
        "raw_headers": {"Authorization": "fixture-only"},
    }
    assert saved_diagnostic(legacy, str(uuid4())) is None
    value = saved_diagnostic(legacy, request_id)
    assert value["error_kind"] == "http_status" and value["http_status"] == 400
    assert "fixture-only" not in json.dumps(value)
    assert "content_type" not in value and "raw_headers" not in value


def test_dify_wire_session_and_missing_traces_produce_evidence_insufficient(mapped):
    engine, redis, settings, _, enabled, _ = mapped
    enabled["value"] = False
    service = ExternalService(engine, settings)
    inspection = service.inspect(1, "dify-test")
    assert inspection["connected"]
    version = service.register(1, "dify-test", inspection["config_hash"])
    draft = service.import_case(1, case_for("dify-test"))
    service.review(2, draft["id"], draft["content_hash"], "approved")
    run, _, result = run_case(
        engine, redis, settings, RunService(engine, settings), version["version_id"], draft["id"]
    )
    assert result["status"] == "inconclusive", result
    checks = ReportService(engine, settings).read(1, run)["executions"][0]["assertions"]
    verdicts = {item["metric"]: item["verdict"] for item in checks}
    assert verdicts["external_retrieval_top_k"] == "passed"
    assert verdicts["external_tool_sequence"] == "inconclusive"
    assert verdicts["external_fact_equals"] == "passed"
    answers = RunService(engine, settings).read(1, run)["executions"][0]["output"]
    assert answers["assistant_text"].count("工单已创建") == 1


def test_ordinary_account_keeps_own_mapped_agent_and_cases_private(mapped, monkeypatch):
    engine, _, settings, _, _, _ = mapped
    with Session(engine) as db, db.begin():
        member = User(
            username="mapped_member", role="user", password_hash=db.get(User, 1).password_hash
        )
        db.add(member)
        db.flush()
        owner = member.id
    monkeypatch.setattr(self_service, "pin_ip", lambda *_: "93.184.216.34")
    port = ExternalService(engine, settings)
    form = self_service.Connect(
        endpoint="https://standalone.example.org/chat",
        name="Personal HTTP",
        revision="v1",
        protocol="http-json",
        access_token=uuid4().hex,
        http={"session_field": "conversation", "session_path": "conversation"},
    )
    result = port.connect(owner, form)
    entry = entry_for(settings, "external_http:" + result["registered_id"], owner=owner)
    assert port.definitions(owner)["items"][0]["protocol"] == "http-json"
    assert port.definitions(1)["items"] and not any(
        item["registered_id"] == entry.id for item in port.definitions(1)["items"]
    )
    record = port.import_case(owner, case_for(entry.id))
    assert record["runnable"]
    with pytest.raises(AgentError):
        port.trace_setup(1, entry.id)
    run = RunService(engine, settings).create(
        owner,
        CreateRun(
            request_id=uuid4(),
            target_version_id=result["version_id"],
            case_revision_ids=[record["id"]],
        ),
    )
    with pytest.raises(AgentError):
        RunService(engine, settings).read(1, run)
