"""Phase 3 Copilot context, citations and asynchronous judging regressions."""

import json
import os
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5

import pytest
from langchain_core.messages import AIMessage, ToolMessage, messages_to_dict
from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.copilot.budget import COPILOT_CONTEXT_BYTES, TURN_CALL_LIMIT
from app.copilot.service import (
    CopilotService,
    _compact_tool_messages,
    _prefetch_explicit_run_sources,
)
from app.copilot.sources import SourceTools
from app.core.config import Settings
from app.core.roles import basic_route
from app.hosted import MODE as HOSTED_MODE
from app.judging.assistant.executions import AssistantExecutionService
from app.models import (
    Artifact,
    AssertionResult,
    Target,
    TargetVersion,
    TestExecution,
    TestRun,
    TraceEvent,
    User,
)
from app.schemas.judging import ExecutionJudgeRequest, RunAssistantJudgeRequest


class MemoryRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ex=None, nx=False, xx=False, keepttl=False):
        if (nx and key in self.store) or (xx and key not in self.store):
            return False
        self.store[key] = value
        return True

    @contextmanager
    def pipeline(self):
        commands = []
        yield SimpleNamespace(
            set=lambda *args, **kwargs: commands.append((args, kwargs)),
            execute=lambda: [self.set(*args, **kwargs) for args, kwargs in commands],
        )


def _sqlite_engine():
    engine = create_engine("sqlite:///:memory:")

    @event.listens_for(engine, "connect")
    def _compat(dbapi_conn, _record):
        dbapi_conn.create_collation("utf8mb4_bin", lambda a, b: (a > b) - (a < b))

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _ddl(conn, cursor, statement, parameters, context, executemany):
        if "CURRENT_TIMESTAMP(6)" in statement:
            statement = statement.replace("CURRENT_TIMESTAMP(6)", "CURRENT_TIMESTAMP")
        return statement, parameters

    @compiles(BIGINT, "sqlite")
    def _bigint(element, compiler, **kw):
        return "INTEGER"

    for tbl in (
        User.__table__,
        Target.__table__,
        TargetVersion.__table__,
        TestRun.__table__,
        TestExecution.__table__,
        AssertionResult.__table__,
        TraceEvent.__table__,
        Artifact.__table__,
    ):
        tbl.create(engine, checkfirst=True)
    return engine


def _seed_dev_runs(engine):
    run_wait = str(uuid4())
    run_fail = str(uuid4())
    run_holdout = str(uuid4())
    exec_wait = str(uuid4())
    exec_fail = str(uuid4())
    exec_pass = str(uuid4())
    now = datetime.now(UTC)
    dev_manifest = {
        "adapter_type": "langgraph_booking",
        "cases": [{"case_key": "T13-N001", "content": {"dataset_split": "dev"}}],
    }
    holdout_manifest = {
        "adapter_type": "langgraph_booking",
        "cases": [{"case_key": "H-001", "content": {"dataset_split": "holdout"}}],
    }
    with Session(engine) as db, db.begin():
        u1 = User(id=1, username="op_one", password_hash="x", role="operator", enabled=True)
        u2 = User(id=2, username="op_two", password_hash="x", role="operator", enabled=True)
        db.add_all([u1, u2])
        target = Target(
            id=10,
            name="Booking",
            adapter_type="langgraph_booking",
            owner_id=1,
            capabilities_json={},
            description="test",
        )
        db.add(target)
        ver = TargetVersion(
            id=20,
            target_id=10,
            version_no=1,
            model_config_json={},
            config_hash="a" * 64,
            prompt_hash="b" * 64,
            graph_revision="v1",
            kb_manifest_json={},
            tool_revision="v1",
            adapter_revision="v1",
        )
        db.add(ver)
        r1 = TestRun(
            id=100,
            run_uuid=run_fail,
            created_by=1,
            target_version_id=20,
            status="completed",
            manifest_json=dev_manifest,
            manifest_hash="c" * 64,
            budget_json={},
            summary_json={},
            created_at=now,
        )
        r2 = TestRun(
            id=101,
            run_uuid=run_wait,
            created_by=1,
            target_version_id=20,
            status="running",
            manifest_json=dev_manifest,
            manifest_hash="d" * 64,
            budget_json={},
            summary_json={},
            created_at=now,
        )
        r3 = TestRun(
            id=102,
            run_uuid=run_holdout,
            created_by=1,
            target_version_id=20,
            status="completed",
            manifest_json=holdout_manifest,
            manifest_hash="e" * 64,
            budget_json={},
            summary_json={},
            created_at=now,
        )
        db.add_all([r1, r2, r3])
        db.add_all(
            [
                TestExecution(
                    id=200,
                    execution_uuid=exec_fail,
                    run_id=100,
                    case_revision_id=1,
                    repeat_no=1,
                    attempt_no=1,
                    seed=0,
                    status="failed",
                    scope_id="s1",
                    session_id=str(uuid4()),
                    input_snapshot_json={
                        "case_key": "T13-N001",
                        "content": {"dataset_split": "dev"},
                    },
                    attempt_history_json=[],
                    usage_json={},
                    timing_json={},
                ),
                TestExecution(
                    id=201,
                    execution_uuid=exec_pass,
                    run_id=100,
                    case_revision_id=2,
                    repeat_no=1,
                    attempt_no=1,
                    seed=0,
                    status="passed",
                    scope_id="s2",
                    session_id=str(uuid4()),
                    input_snapshot_json={
                        "case_key": "T13-N002",
                        "content": {"dataset_split": "dev"},
                    },
                    attempt_history_json=[],
                    usage_json={},
                    timing_json={},
                ),
                TestExecution(
                    id=202,
                    execution_uuid=exec_wait,
                    run_id=101,
                    case_revision_id=1,
                    repeat_no=1,
                    attempt_no=1,
                    seed=0,
                    status="waiting_input",
                    scope_id="s3",
                    session_id=str(uuid4()),
                    input_snapshot_json={
                        "case_key": "T13-N001",
                        "content": {"dataset_split": "dev"},
                    },
                    attempt_history_json=[],
                    usage_json={},
                    timing_json={},
                ),
            ]
        )
    return run_wait, run_fail, run_holdout, exec_wait, exec_fail, exec_pass


def test_copilot_context_limit_bug_fix_preserves_citations():
    assert COPILOT_CONTEXT_BYTES == 65_536
    bulky = {
        "source_id": "read_execution_full_trace:abc123456789012345678901",
        "tool": "read_execution_full_trace",
        "title": "执行链路摘录",
        "content_hash": "f" * 64,
        "content": {
            "status": "failed",
            "verdict": "failed",
            "events": [{"seq": i, "payload": "长日志内容" * 300} for i in range(30)],
            "long_note": "详细信息" * 1000,
        },
    }
    raw = json.dumps(bulky, ensure_ascii=False)
    assert len(raw.encode()) > 32_768
    messages = [ToolMessage(raw, tool_call_id="call_1")]
    _compact_tool_messages(messages, str_limit=480, list_limit=8)
    compacted = json.loads(messages[0].content)
    assert len(messages[0].content.encode()) < 16_000
    assert compacted["source_id"] == bulky["source_id"]
    assert compacted["content_hash"] == bulky["content_hash"]
    assert compacted["content"]["status"] == "failed"
    assert compacted["_context_compacted"] is True


def test_s02_proactive_alerts_and_compare_two_runs_tool(monkeypatch):
    engine = _sqlite_engine()
    run_wait, run_fail, run_holdout, exec_wait, _, _ = _seed_dev_runs(engine)
    settings = Settings(_env_file=None)
    redis = MemoryRedis()

    svc = CopilotService(engine, redis, settings)
    alerts = svc.proactive_alerts(1)
    kinds = [a["kind"] for a in alerts["items"]]
    assert "waiting_input" in kinds
    assert "run_failures" in kinds
    wait_alert = next(a for a in alerts["items"] if a["kind"] == "waiting_input")
    assert exec_wait in wait_alert["route"]
    # Owner 2 has no runs -> empty alerts
    assert svc.proactive_alerts(2)["items"] == []

    # Ordinary account route allows GET /api/v1/copilot/alerts
    req = SimpleNamespace(
        method="GET",
        scope={"route": SimpleNamespace(path="/api/v1/copilot/alerts")},
    )
    assert basic_route(req)

    # compare_two_runs tool registered & blocks holdout runs
    assert "compare_two_runs" in SourceTools.GLOBAL_INPUTS
    tools = SourceTools.__new__(SourceTools)
    tools.engine = engine
    tools.settings = settings
    tools.owner = 1
    tools.observation = {"catalog_hash": "0" * 64}
    tools.allowed_actions = []
    tools.sources = {}
    tools.trace = []
    tools.started = datetime.now(UTC)

    with pytest.raises(AgentError) as exc:
        tools.compare_two_runs(run_fail, run_holdout)
    assert exc.value.code == "copilot_protected_dataset"

    from test_phase0_fixes import _base_report

    from app.reports.analysis import statistics
    from app.reports.service import ReportService

    kind = "hosted_dialogue:" + uuid4().hex
    before = _base_report(kind, {
        "adapter_type": kind,
        "provider": "deepseek",
        "model_requested": "deepseek-chat",
        "retrieval": {"mode": "not_applicable", "documents": []},
        "tools": [],
        "hosted": {"name": "v1", "temperature": 0.2, "max_output_tokens": 1024},
    }, gateway_mode=HOSTED_MODE)
    before["run"]["manifest"].update(credential_generation=1, repetitions=3)
    before["target"].update(version_id=20, version_no=1)
    after = deepcopy(before)
    for report, run_id, prefix, labels in (
        (before, run_fail, "e-l", ["passed", "failed", "passed"]),
        (after, run_wait, "e-r", ["failed", "passed", "failed"]),
    ):
        report["run"]["run_id"] = run_id
        example = report["executions"].pop()
        for index, label in enumerate(labels, 1):
            execution = deepcopy(example)
            execution.update(execution_id=f"{prefix}{index}", repeat_no=index)
            execution["assertions"][0]["verdict"] = label
            execution["evidence_integrity"]["complete"] = index < 3
            report["executions"].append(execution)
        report["statistics"] = statistics(report["executions"])

    monkeypatch.setattr(
        ReportService,
        "_snapshot",
        lambda self, session, owner, run, **_: (
            None, {run_fail: before, run_wait: after}[str(run)], None,
        ),
    )
    source = tools.compare_two_runs(run_fail, run_wait)
    assert source["tool"] == "compare_two_runs"
    assert source["content"]["counts"] == {
        "paired": 3,
        "regressed": 1,
        "improved": 1,
        "still_failing": 0,
        "unresolved": 1,
    }
    assert source["content"]["regressed_cases"][0]["case_key"] == "CASE-001"
    assert source["content"]["regressed_cases"][0]["right_execution_id"] == "e-r1"
    assert source["content"]["summary"]["delta_pp"] == 0
    assert source["content"]["summary"]["left"]["denominator"] == 2
    after["run"]["manifest"]["seed"] += 1
    assert tools.compare_two_runs(run_fail, run_wait)["content"]["summary"]["delta_pp"] is None

    with Session(engine) as db, db.begin():
        db.scalar(select(TestRun).where(TestRun.run_uuid == run_wait)).created_by = 2
        db.scalar(select(TestRun).where(TestRun.run_uuid == run_holdout)).manifest_json = {
            "cases": [{"case_key": "CAL-1", "content": {"dataset_split": "calibration"}}],
        }
    with pytest.raises(AgentError) as calibrated:
        tools.compare_two_runs(run_holdout, run_fail)
    assert calibrated.value.code == "copilot_protected_dataset"
    with pytest.raises(AgentError) as foreign:
        tools.compare_two_runs(run_fail, run_wait)
    assert foreign.value.status_code == 404


def test_s04_async_batch_judge_idempotency_and_worker(monkeypatch):
    monkeypatch.setattr("app.judging.assistant.executions.advisory", lambda *_: nullcontext())
    engine = _sqlite_engine()
    _, run_fail, _, _, exec_fail, _ = _seed_dev_runs(engine)
    settings = Settings(_env_file=None)
    redis = MemoryRedis()
    dispatched = []

    svc = AssistantExecutionService(engine, redis, settings, gateway_factory=lambda batch: None)
    req_id = uuid4()
    body = RunAssistantJudgeRequest(request_id=req_id, only_failed=True, max_executions=10)

    first = svc.start_async_batch(
        1, UUID(run_fail), body, dispatch=lambda o, r, j: dispatched.append((o, r, j))
    )
    assert first["status"] == "queued"
    assert first["total"] == 1
    assert first["remaining"] == 1
    assert len(dispatched) == 1
    summary = svc.run_assistant_summary(1, UUID(run_fail), include_latest_job=True)
    assert summary["latest_job"]["job_id"] == first["job_id"]

    # Duplicate request_id returns exact same job without dispatching again
    again = svc.start_async_batch(
        1, UUID(run_fail), body, dispatch=lambda o, r, j: dispatched.append((o, r, j))
    )
    assert again["job_id"] == first["job_id"]
    assert len(dispatched) == 1

    # Conflicting parameters with same request_id raises 409
    with pytest.raises(AgentError) as conflict:
        svc.start_async_batch(
            1,
            UUID(run_fail),
            RunAssistantJudgeRequest(request_id=req_id, only_failed=False, max_executions=10),
            dispatch=lambda *_: None,
        )
    assert conflict.value.code == "judge_batch_request_conflict"

    # Cross-owner cannot read job
    with pytest.raises(AgentError) as forbidden:
        svc.get_async_batch(2, UUID(run_fail), UUID(first["job_id"]))
    assert forbidden.value.status_code == 404

    # Worker job runs through selected failed executions and updates Redis progress
    evaluated_ids = []
    monkeypatch.setattr(
        svc,
        "evaluate",
        lambda owner, ident, req: (evaluated_ids.append(str(ident)), {"status": "passed"})[1],
    )
    finished = svc.run_async_batch_job(1, run_fail, first["job_id"])
    assert finished["status"] == "completed"
    assert finished["processed"] == 1 and finished["completed"] == 1
    assert evaluated_ids == [exec_fail]
    assert svc.get_async_batch(1, UUID(run_fail), UUID(first["job_id"]))["status"] == "completed"
    assert svc.run_async_batch_job(1, run_fail, first["job_id"]) == finished
    assert evaluated_ids == [exec_fail]


def test_s04_async_batch_recovers_publish_and_checkpoints(monkeypatch):
    monkeypatch.setattr("app.judging.assistant.executions.advisory", lambda *_: nullcontext())
    engine = _sqlite_engine()
    _, run_fail, _, _, exec_fail, exec_pass = _seed_dev_runs(engine)
    redis = MemoryRedis()
    svc = AssistantExecutionService(engine, redis, Settings(_env_file=None),
                                    gateway_factory=lambda _: None)
    body = RunAssistantJudgeRequest(request_id=uuid4())
    dispatched = []

    def unclear_dispatch(*args):
        dispatched.append(args)
        raise ConnectionError("broker response lost")

    with pytest.raises(AgentError) as rejected:
        svc.start_async_batch(1, run_fail, body, dispatch=unclear_dispatch)
    assert rejected.value.code == "judge_queue_unavailable"
    job_id = dispatched[0][2]
    assert svc.get_async_batch(1, run_fail, job_id)["can_retry"]
    with pytest.raises(AgentError) as active:
        svc.start_async_batch(1, run_fail, RunAssistantJudgeRequest(request_id=uuid4()))
    assert active.value.code == "judge_batch_in_progress"
    assert svc.start_async_batch(1, run_fail, body, dispatch=lambda *args: dispatched.append(args))[
        "job_id"
    ] == job_id
    assert dispatched == [(1, run_fail, job_id)] * 2

    visited = []

    def crash_after_first(_owner, identifier, _request):
        visited.append(str(identifier))
        if str(identifier) == exec_pass:
            raise ConnectionError("worker lost after first checkpoint")
        return {"status": "passed"}

    monkeypatch.setattr(svc, "evaluate", crash_after_first)
    with pytest.raises(ConnectionError):
        svc.run_async_batch_job(1, run_fail, job_id)
    checkpoint = svc.get_async_batch(1, run_fail, job_id)
    assert checkpoint["status"] == "running" and checkpoint["processed"] == 1
    job_key = svc._job_key(1, run_fail, job_id)
    req_key = svc._job_req_key(1, run_fail, body.request_id)
    old = (datetime.now(UTC) - timedelta(minutes=6)).isoformat()
    redis.set(job_key, json.dumps({**json.loads(redis.get(job_key)), "updated_at": old}))
    redis.set(req_key, json.dumps({**json.loads(redis.get(req_key)), "published_at": old}))
    assert svc.get_async_batch(1, run_fail, job_id)["can_retry"]
    svc.start_async_batch(1, run_fail, body, dispatch=lambda *args: dispatched.append(args))
    assert dispatched == [(1, run_fail, job_id)] * 3

    def unknown(_owner, identifier, _request):
        visited.append(str(identifier))
        raise AgentError("judge_execution_incomplete", "保留未知回执", 409)

    monkeypatch.setattr(svc, "evaluate", unknown)
    result = svc.run_async_batch_job(1, run_fail, job_id)
    assert result["status"] == "partial" and result["processed"] == 2
    assert result["completed"] == 1 and result["remaining"] == 0
    assert result["errors"][0]["code"] == "judge_execution_incomplete"
    assert visited == [exec_fail, exec_pass, exec_pass]


def test_s04_only_failed_uses_latest_rule_version():
    engine = _sqlite_engine()
    _, run_id, _, _, exec_fail, exec_pass = _seed_dev_runs(engine)
    service = AssistantExecutionService(engine, MemoryRedis(), Settings(_env_file=None))
    request = RunAssistantJudgeRequest(request_id=uuid4(), only_failed=True)

    def assertion(version, verdict, key="test"):
        return AssertionResult(
            execution_id=201, assertion_key=key, metric_name="test", evaluator_kind="rule",
            evaluator_version=version, verdict=verdict, expected_json={}, actual_json={},
            evidence_refs_json=[], reason="fixture",
        )

    with Session(engine) as db, db.begin():
        db.add_all([assertion("v1", "failed"), assertion("v2", "passed")])
    assert service._select_batch_executions(1, run_id, request) == ([exec_fail], 1, None)

    with Session(engine) as db, db.begin():
        db.add_all([assertion("v3", "failed"), assertion("v3", "passed", "other_rule")])
    assert service._select_batch_executions(1, run_id, request) == (
        [exec_fail, exec_pass], 2, None
    )


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="isolated MySQL and Redis")
def test_s04_async_batch_real_queue_and_ledger(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from celery.contrib.testing.worker import start_worker
    from celery.signals import task_postrun
    from redis import Redis
    from redis.exceptions import ConnectionError as RedisConnectionError
    from test_database import disposable_database, migrate
    from test_phase2_s04_judge_and_copilot_fix import _seed_domain, _settings

    from app.judging import evidence
    from app.workers import celery_app as worker

    namespace = "ac:s04-test:" + uuid4().hex
    queue = "s04-" + uuid4().hex
    ledger_key = f"{namespace}:budget:judge"
    monkeypatch.setattr("app.judging.budget.dev_ledger_key", lambda _: ledger_key)
    monkeypatch.setattr("app.core.model_routing.dev_ledger_key", lambda _: ledger_key)
    monkeypatch.setattr(evidence, "ROOT", tmp_path)
    invocations = []
    rule_verdicts = []

    class GatewayDouble:
        def __init__(self, _settings, budget, **_):
            self.budget = budget

        def invoke(self, messages, tools, *, max_attempts, authorize_attempt, **_):
            assert not tools and max_attempts == 1
            authorize_attempt()
            token = self.budget.reserve(17_000, 1024)
            invocations.append(token["call_id"])
            usage = {"input_tokens": 120, "output_tokens": 100}
            self.budget.settle(token, usage)
            request = json.loads(messages[1].content)
            rubric = request["rubric"]
            rule_verdicts.append([
                row["verdict"] for source in request["observed"]["evidence"]
                if source["id"] == "rule_assertions"
                for row in source["content"]
            ])
            answer = {"dimensions": [
                {"key": dim["key"], "label": "pass", "score": 5, "confidence": 0.9,
                 "reason": "受控确认", "evidence_refs": ["reply"]}
                for dim in rubric
            ]}
            return AIMessage(json.dumps(answer)), {"call_id": token["call_id"], "usage": usage}

    monkeypatch.setattr("app.judging.assistant.executions.ModelGateway", GatewayDouble)
    with disposable_database("T17E") as engine:
        migrate(engine)
        fixture = _seed_domain(engine)
        run_id, exec_uuid = fixture["run_uuid"], fixture["exec_uuid"]
        settings = _settings().model_copy(update={
            "mysql_database": engine.url.database, "executor_namespace": namespace,
            "executor_queue": queue, "dev_open_model_access": True, "dev_budget_usd": 1,
            "cloud_deployment_id": "", "judge_allow_paid_model_calls": False,
            "judge_budget_authorization_id": "", "judge_max_output_tokens": 1024,
        })
        monkeypatch.setattr(worker, "settings", settings)
        monkeypatch.setitem(worker.celery_app.conf, "broker_url", settings.redis_url)
        monkeypatch.setitem(worker.celery_app.conf, "task_default_queue", queue)
        monkeypatch.setitem(worker.celery_app.conf, "broker_transport_options", {
            **worker.celery_app.conf.broker_transport_options,
            "global_keyprefix": f"{namespace}:queue:",
        })
        with Redis.from_url(settings.redis_url, socket_timeout=5) as redis:
            svc = AssistantExecutionService(engine, redis, settings)
            deliveries = []
            finished = Event()

            def received(*, state, args, **_):
                deliveries.append((args[2], state))
                finished.set()

            task_postrun.connect(received, sender=worker.judge_run_assistant, weak=False)
            try:
                redis.hset(ledger_key, mapping={"limit": 1_000_000, "charged_estimate": 1_000_000})
                body = RunAssistantJudgeRequest(request_id=uuid4())
                with ThreadPoolExecutor(max_workers=3) as pool:
                    receipts = list(
                        pool.map(lambda _: svc.start_async_batch(1, run_id, body), range(3))
                    )
                batch_id = receipts[0]["job_id"]
                assert {r["job_id"] for r in receipts} == {batch_id}
                assert redis.llen(f"{namespace}:queue:{queue}") == 1

                with start_worker(worker.celery_app, pool="solo", queues=[queue],
                                  perform_ping_check=False, shutdown_timeout=12):
                    assert finished.wait(10)
                    paused = svc.get_async_batch(1, run_id, batch_id)
                    assert paused["status"] == "partial" and paused["processed"] == 0
                    assert paused["remaining"] == 1 and paused["next_after_execution_id"] is None
                    assert paused["errors"][0]["code"] == "judge_budget_unavailable"
                    assert not invocations
                    redis.hset(ledger_key, "charged_estimate", 0)
                    finished.clear()
                    resume_request = RunAssistantJudgeRequest(
                        request_id=uuid4(), after_execution_id=paused["next_after_execution_id"],
                    )
                    resumed = svc.start_async_batch(1, run_id, resume_request)
                    resumed_id = resumed["job_id"]
                    worker.judge_run_assistant.apply_async(
                        args=(1, run_id, resumed_id), queue=queue,
                    )
                    assert finished.wait(10)
                    finished.clear()
                    if len(deliveries) < 3:
                        assert finished.wait(10)
                    assert deliveries == [
                        (batch_id, "SUCCESS"), (resumed_id, "SUCCESS"), (resumed_id, "SUCCESS"),
                    ]
                    assert svc.get_async_batch(1, run_id, resumed_id)["status"] == "completed"
                    assert svc.run_assistant_summary(1, run_id, include_latest_job=True)[
                        "latest_job"
                    ]["completed"] == 1
                    assert len(invocations) == 1 and redis.hget(ledger_key, "calls_started") == b"1"

                original = ExecutionJudgeRequest(
                    request_id=uuid5(resume_request.request_id, exec_uuid), mode="assistant",
                )
                original_receipt = svc.evaluate(1, exec_uuid, original)
                replay_request = RunAssistantJudgeRequest(request_id=uuid4())
                replay_id = svc.start_async_batch(
                    1, run_id, replay_request, dispatch=lambda *_: None,
                )["job_id"]
                job_key = svc._job_key(1, run_id, replay_id)
                set_key = redis.set

                def lose_checkpoint(key, value, **opts):
                    if key == job_key and json.loads(value)["processed"]:
                        raise RedisConnectionError("checkpoint unavailable")
                    return set_key(key, value, **opts)

                with monkeypatch.context() as disconnected:
                    disconnected.setattr(redis, "set", lose_checkpoint)
                    with pytest.raises(RedisConnectionError, match="checkpoint unavailable"):
                        svc.run_async_batch_job(1, run_id, replay_id)
                assert svc.get_async_batch(1, run_id, replay_id)["processed"] == 0

                with Session(engine) as db, db.begin():
                    db.add(AssertionResult(
                        execution_id=1, assertion_key="refund_ledger", metric_name="ledger",
                        evaluator_kind="rule", evaluator_version="recheck-v2", verdict="failed",
                        expected_json={}, actual_json={}, evidence_refs_json=[],
                        reason="新规则结论",
                    ))
                replayed = svc.run_async_batch_job(1, run_id, replay_id)
                assert replayed["status"] == "completed" and replayed["completed"] == 1
                assert svc.evaluate(1, exec_uuid, original) == original_receipt
                assert len(invocations) == 1 and redis.hget(ledger_key, "calls_started") == b"1"

                new_receipt = svc.evaluate(1, exec_uuid, ExecutionJudgeRequest(
                    request_id=uuid4(), mode="assistant",
                ))
                assert new_receipt["input_hash"] != original_receipt["input_hash"]
                assert rule_verdicts == [["passed"], ["failed"]]
                assert len(invocations) == 2 and redis.hget(ledger_key, "calls_started") == b"2"
            finally:
                task_postrun.disconnect(received, sender=worker.judge_run_assistant)
                keys = list(redis.scan_iter(f"{namespace}:*"))
                if keys:
                    redis.unlink(*keys)


@pytest.mark.parametrize("oversize_reasoning", [False, True])
def test_copilot_turn_call_limit_reserves_final_answer_slot(oversize_reasoning):
    assert TURN_CALL_LIMIT == 6
    engine = _sqlite_engine()
    _, run_fail, _, _, _, _ = _seed_dev_runs(engine)
    settings = Settings(_env_file=None)
    redis = MemoryRedis()

    from app.guidance.service import catalog
    from app.schemas.copilot import CopilotContext

    _, catalog_hash = catalog()
    ctx = CopilotContext(page="workspace", catalog_hash=catalog_hash)
    tools = SourceTools(engine, settings, 1, ctx)
    tools.invoke("read_guide", {})

    seen_tools_flag = []

    class ControlledGateway:
        def invoke(self, messages, functions, **kwargs):
            seen_tools_flag.append(bool(functions))
            request = {"messages": messages_to_dict(messages), "tools": functions}
            if not functions:
                request["response_format"] = {"type": "json_object"}
            assert len(json.dumps(request, ensure_ascii=False).encode()) <= COPILOT_CONTEXT_BYTES
            call = {"call_id": str(uuid4()), "status": "completed"}
            if functions:
                return (
                    AIMessage(
                        "",
                        additional_kwargs={"reasoning_content": "推理" * 15_000}
                        if oversize_reasoning else {},
                        tool_calls=[
                            {
                                "id": f"tc-{len(seen_tools_flag)}",
                                "name": "analyze_run_failures",
                                "args": {"run_id": run_fail},
                            }
                        ],
                    ),
                    call,
                )
            # Final answer call has functions=[] and can cite collected sources.
            payload = json.loads(messages[1].content)
            if oversize_reasoning:
                assert len(messages) == 2
                assert {s["tool"] for s in payload["source"]} >= {
                    "analyze_run_failures", "read_guide",
                }
                assert all(s["_context_compacted"] for s in payload["source"])
                citation = next(s for s in payload["source"] if s["tool"] == "analyze_run_failures")
            else:
                assert len(messages) == 4
                citation = json.loads(messages[-1].content)
            cite = citation["citation_key"]
            return (
                AIMessage(
                    json.dumps(
                        {
                            "facts": [{"text": "已聚合失败断言。", "citations": [cite]}],
                            "possible_causes": [],
                            "missing_evidence": [],
                            "next_steps": [],
                            "action_ids": [],
                            "certainty": "limited",
                        },
                        ensure_ascii=False,
                    )
                ),
                call,
            )

    svc = CopilotService(
        engine, redis, settings, gateway_factory=lambda _: ControlledGateway()
    )
    # Simulate 4 calls already consumed (e.g. intent classification + earlier retries),
    # leaving 2 calls total: 1 for tool call, 1 strictly reserved for final JSON answer.
    result = {
        "context": ctx.model_dump(mode="json"),
        "calls": [{"call_id": f"prior-{i}", "status": "completed"} for i in range(4)],
        "sources": [],
        "trace": [],
        "answer": None,
    }
    record = {"session_id": str(uuid4())}
    body = SimpleNamespace(request_id=uuid4())
    svc.run(1, record, body, "看看当前页能做什么", tools, result, None, [])
    assert seen_tools_flag == [True, False]
    assert result["status"] == "completed"
    assert len(result["calls"]) == TURN_CALL_LIMIT
    cited = result["answer"]["facts"][0]["citations"][0]
    assert tools.sources[cited]["tool"] == "analyze_run_failures"
    assert all(s["content_hash"] == canonical_hash(s["content"]) for s in tools.sources.values())


def test_copilot_prefetch_explicit_run_failures_and_protects_holdout():
    engine = _sqlite_engine()
    _, run_fail, run_holdout, _, _, _ = _seed_dev_runs(engine)
    settings = Settings(_env_file=None)

    from app.guidance.service import catalog
    from app.schemas.copilot import CopilotContext

    _, catalog_hash = catalog()
    ctx = CopilotContext(page="workspace", catalog_hash=catalog_hash)
    tools = SourceTools(engine, settings, 1, ctx)
    events = []

    _prefetch_explicit_run_sources(
        tools,
        f"请聚合分析运行{run_fail}的失败断言、可能原因和修复建议",
        lambda kind, data: events.append((kind, data)),
    )
    assert any(s["tool"] == "analyze_run_failures" for s in tools.sources.values())
    assert any(kind == "tool" and data["tool"] == "analyze_run_failures" for kind, data in events)

    # Unknown UUID does not raise and does not emit dangling tool event
    unknown_events = []
    _prefetch_explicit_run_sources(
        tools,
        f"请聚合分析运行 {uuid4()} 的失败断言",
        lambda kind, data: unknown_events.append((kind, data)),
    )
    assert not any(kind == "tool" for kind, _ in unknown_events)

    # Holdout / protected dataset run UUID must still be blocked with 403
    with pytest.raises(AgentError) as blocked:
        _prefetch_explicit_run_sources(
            tools,
            f"请聚合分析运行 {run_holdout} 的失败断言",
            lambda *_: None,
        )
    assert blocked.value.code == "copilot_protected_dataset"


def test_assistant_observed_payload_verifies_hosted_inline_snippets():
    from app.judging.assistant import assistant_observed_payload

    engine = _sqlite_engine()
    settings = Settings(_env_file=None)
    adapter = f"hosted_dialogue:{uuid4().hex}"
    snippet = {"id": "kb-1", "title": "入库规则", "content": "入库必须登记物品编号、位置与数量。"}
    retrieval = {
        "mode": "hosted_inline_snippets",
        "documents": [
            {
                "id": snippet["id"],
                "title": snippet["title"],
                "sha256": canonical_hash(snippet["content"]),
            }
        ],
    }
    with Session(engine) as db, db.begin():
        user = User(id=1, username="op_inline", password_hash="x", role="operator", enabled=True)
        db.add(user)
        target = Target(id=20, name="物品管理", adapter_type=adapter, owner_id=1)
        db.add(target)
        version = TargetVersion(
            id=200,
            target_id=20,
            version_no=1,
            model_config_json={"adapter_type": adapter, "retrieval": retrieval},
            prompt_hash="p" * 64,
            graph_revision="hosted-dialogue-v1",
            kb_manifest_json={"system_prompt": "物品管理助手", "knowledge_snippets": [snippet]},
            tool_revision="none",
            adapter_revision="hosted-dialogue-v1",
            config_hash="c" * 64,
        )
        db.add(version)
        run = TestRun(
            id=300,
            run_uuid=str(uuid4()),
            target_version_id=200,
            created_by=1,
            status="completed",
            manifest_json={
                "adapter_type": adapter,
                "target": {"retrieval": retrieval},
                "cases": [{"case_key": "HA-ITEM", "content": {"dataset_split": "dev"}}],
            },
            manifest_hash="m" * 64,
            budget_json={},
            event_seq=0,
        )
        db.add(run)
        execution = TestExecution(
            id=400,
            execution_uuid=str(uuid4()),
            run_id=300,
            case_revision_id=1,
            repeat_no=1,
            attempt_no=1,
            seed=0,
            status="error",
            scope_id="s-hosted",
            session_id=str(uuid4()),
            input_snapshot_json={"content": {"turns": [{"user": "把显示器入库"}]}},
            attempt_history_json=[],
            usage_json={},
            timing_json={},
        )
        db.add(execution)

    bundle = SimpleNamespace(
        integrity_errors=[],
        issues=[],
        output={
            "status": "error",
            "hosted_receipt": {"code": "external_fault_http_503", "turns": []},
        },
        before=None,
        after=None,
        events=[],
    )
    with Session(engine) as db:
        run = db.get(TestRun, 300)
        execution = db.get(TestExecution, 400)
        payload = assistant_observed_payload(db, bundle, execution, run, settings)
        rules = next(item for item in payload["evidence"] if item["id"] == "public_rules")
        assert rules["content"][0]["document_key"] == "kb-1:入库规则"
        assert "物品编号" in rules["content"][0]["content"]

        # Tampered sha256 must still be rejected with 409 judge_knowledge_unavailable.
        bad_run = SimpleNamespace(
            target_version_id=200,
            manifest_json={
                "adapter_type": adapter,
                "target": {
                    "retrieval": {
                        "mode": "hosted_inline_snippets",
                        "documents": [{"id": "kb-1", "title": "入库规则", "sha256": "0" * 64}],
                    }
                },
            },
        )
        with pytest.raises(AgentError) as mismatch:
            assistant_observed_payload(db, bundle, execution, bad_run, settings)
        assert mismatch.value.code == "judge_knowledge_unavailable"
        assert mismatch.value.status_code == 409

        for altered in (None, [], retrieval["documents"] * 2, [{}], [None], "invalid"):
            bad_run.manifest_json["target"]["retrieval"]["documents"] = altered
            with pytest.raises(AgentError) as incomplete:
                assistant_observed_payload(db, bundle, execution, bad_run, settings)
            assert incomplete.value.code == "judge_knowledge_unavailable"
