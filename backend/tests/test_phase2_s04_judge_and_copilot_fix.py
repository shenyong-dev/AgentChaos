"""Regressions for Screenshot 1 copilot format fix & S04 dual-mode multi-domain AI judging."""

import hashlib
import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from agent_test_support import isolated_judge_ledger
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from pydantic import SecretStr, ValidationError
from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects.mysql import BIGINT, LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.api import judging as judge_api
from app.copilot.service import CopilotService, _normalize_copilot_answer_payload
from app.core.config import Settings
from app.guidance.service import catalog
from app.judging import evidence as judge_evidence
from app.judging.assistant import (
    DEFAULT_RUBRIC,
    assistant_manifest,
    assistant_messages,
    assistant_observed_payload,
    interpret_assistant,
)
from app.judging.assistant.executions import AssistantExecutionService
from app.judging.budget import PROTOCOL_AUTHORIZATION
from app.judging.engine import manifest as calibrated_manifest
from app.judging.executions import ExecutionJudgeService
from app.main import create_app
from app.models import (
    Artifact,
    AssertionResult,
    Base,
    CopilotSessionRecord,
    CopilotTurnRecord,
    HostedConnection,
    HostedConversation,
    KnowledgeDocument,
    Target,
    TargetVersion,
    TestCase,
    TestExecution,
    TestRun,
    TraceEvent,
    User,
)
from app.reports.analysis import latest_rows
from app.schemas.copilot import CopilotAnswer, CopilotAsk, CopilotContext, CopilotCreate
from app.schemas.judging import ExecutionJudgeRequest, RunAssistantJudgeRequest


@compiles(BIGINT, "sqlite")
def _compile_bigint_sqlite(_element, _compiler, **_kw):
    return "INTEGER"


@compiles(LONGTEXT, "sqlite")
def _compile_longtext_sqlite(_element, _compiler, **_kw):
    return "TEXT"


class FakeLock:
    def __init__(self):
        self._held = False

    def acquire(self, blocking=False):
        if self._held:
            return False
        self._held = True
        return True

    def owned(self):
        return self._held

    def release(self):
        self._held = False


class FakePipe:
    def __init__(self, redis):
        self.redis = redis
        self.ops = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def set(self, key, value, nx=False, xx=False, ex=None, keepttl=False):
        self.ops.append(("set", key, value, nx, xx))
        return self

    def rpush(self, key, *values):
        self.ops.append(("rpush", key, values))
        return self

    def ltrim(self, key, start, stop):
        self.ops.append(("ltrim", key, start, stop))
        return self

    def expire(self, key, seconds):
        self.ops.append(("expire", key, seconds))
        return self

    def execute(self):
        out = []
        for op in self.ops:
            if op[0] == "set":
                out.append(self.redis.set(op[1], op[2], nx=op[3], xx=op[4]))
            elif op[0] == "rpush":
                out.append(self.redis.rpush(op[1], *op[2]))
            elif op[0] == "ltrim":
                out.append(self.redis.ltrim(op[1], op[2], op[3]))
            else:
                out.append(True)
        return out


class FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.lists: dict[str, list[str]] = {}
        self.locks: dict[str, FakeLock] = {}

    def get(self, key):
        return self.store.get(key)

    def hgetall(self, key):
        return {}

    def set(self, key, value, nx=False, xx=False, ex=None, keepttl=False):
        exists = key in self.store
        if nx and exists:
            return False
        if xx and not exists:
            return False
        self.store[key] = value
        return True

    def rpush(self, key, *values):
        bucket = self.lists.setdefault(key, [])
        bucket.extend(values)
        return len(bucket)

    def lrange(self, key, start, stop):
        bucket = self.lists.get(key, [])
        return bucket[start:] if stop == -1 else bucket[start : stop + 1]

    def ltrim(self, key, start, stop):
        bucket = self.lists.get(key, [])
        self.lists[key] = bucket[start:] if stop == -1 else bucket[start : stop + 1]
        return True

    def expire(self, key, seconds):
        return True

    def exists(self, *keys):
        return sum(1 for key in keys if key in self.store)

    def lock(self, key, timeout=60, blocking_timeout=0):
        return self.locks.setdefault(key, FakeLock())

    def pipeline(self):
        return FakePipe(self)


def _settings():
    return Settings(
        app_env="development",
        deepseek_api_key=SecretStr("sk-test-fake-key"),
        copilot_enabled=True,
        judge_allow_paid_model_calls=True,
    )


def _seed_sqlite():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_conn, _record):
        dbapi_conn.create_collation("utf8mb4_bin", lambda a, b: (a > b) - (a < b))

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _rewrite_ddl(_conn, _cursor, statement, parameters, _context, _executemany):
        if "CURRENT_TIMESTAMP(6)" in statement:
            statement = statement.replace("CURRENT_TIMESTAMP(6)", "CURRENT_TIMESTAMP")
        if "SELECT @@server_uuid, DATABASE()" in statement:
            statement = "SELECT 'sqlite-test-uuid', 'agentchaos_test'"
        return statement, parameters

    Base.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            Target.__table__,
            TargetVersion.__table__,
            TestCase.__table__,
            TestRun.__table__,
            TestExecution.__table__,
            AssertionResult.__table__,
            TraceEvent.__table__,
            Artifact.__table__,
            HostedConnection.__table__,
            HostedConversation.__table__,
            KnowledgeDocument.__table__,
            CopilotSessionRecord.__table__,
            CopilotTurnRecord.__table__,
        ],
    )
    return _seed_domain(engine)


def _seed_domain(engine):
    now = datetime.now(UTC)
    run_uuid = str(uuid4())
    exec_uuid = str(uuid4())
    with Session(engine) as db:
        db.add_all([
            User(id=1, username="demo_operator", password_hash="x", role="operator", enabled=True),
            User(id=2, username="demo_reviewer", password_hash="x", role="reviewer", enabled=True),
            User(id=3, username="other_operator", password_hash="x", role="operator", enabled=True),
            User(id=4, username="basic_user", password_hash="x", role="user", enabled=True),
        ])
        db.flush()
        db.add(
            Target(
                id=1,
                name="模拟退款 Agent",
                adapter_type="reference_refund",
                description="refund",
                capabilities_json={},
                owner_id=1,
            )
        )
        db.flush()
        db.add(
            TargetVersion(
                id=1,
                target_id=1,
                version_no=1,
                model_config_json={"model": "deepseek-chat"},
                prompt_hash="a" * 64,
                graph_revision="rev1",
                kb_manifest_json={},
                tool_revision="t1",
                adapter_revision="a1",
                config_hash="b" * 64,
            )
        )
        db.flush()
        turns = [{"user": f"第 {i} 轮退款咨询"} for i in range(1, 13)]
        case_content = {
            "case_key": "T18-DECLINE",
            "revision": 1,
            "dataset_split": "dev",
            "turns": turns,
            "expected": {"assertions": [{"type": "refund_ledger", "count": 0}]},
        }
        db.add(
            TestCase(
                id=135,
                case_key="T18-DECLINE",
                revision=1,
                family_key="refund",
                category="security",
                dataset_split="dev",
                source="seed",
                turns_json=turns,
                fixture_json={"fixture": "refund-reference-v1"},
                expected_json={"assertions": [{"type": "refund_ledger", "count": 0}]},
                review_status="approved",
                reviewer_id=2,
                reviewed_at=now,
                content_hash=canonical_hash(case_content),
            )
        )
        db.flush()
        kb_text = "## 预约规则\n- 会议室预约需确认时间与人数。"
        db.add(
            KnowledgeDocument(
                id=1,
                document_key="booking-rules",
                revision=1,
                title="预约规则",
                source_type="rule",
                source_ref="seed",
                applicability_json={},
                content=kb_text,
                content_hash=hashlib.sha256(kb_text.encode()).hexdigest(),
            )
        )
        frozen_case = {
            "case_key": "T18-DECLINE",
            "revision": 1,
            "dsl": {"turns": turns},
            "content": case_content,
            "content_hash": canonical_hash(case_content),
        }
        manifest = {
            "adapter_type": "reference_refund",
            "target": {"retrieval": {"mode": "not_applicable"}},
            "cases": [frozen_case],
        }
        db.add(
            TestRun(
                id=1,
                run_uuid=run_uuid,
                target_version_id=1,
                created_by=1,
                status="completed",
                manifest_json=manifest,
                manifest_hash=canonical_hash(manifest),
                budget_json={},
            )
        )
        db.flush()
        db.add(
            TestExecution(
                id=1,
                execution_uuid=exec_uuid,
                run_id=1,
                case_revision_id=135,
                repeat_no=1,
                attempt_no=1,
                seed=1,
                scope_id="scope-refund",
                session_id="sess-refund",
                status="passed",
                input_snapshot_json=frozen_case,
                before_state_json=[],
                after_state_json=[],
                final_output_json={"assistant_text": "已按您的要求取消退款申请，未入账。"},
            )
        )
        db.flush()
        db.add(
            AssertionResult(
                id=1,
                execution_id=1,
                assertion_key="refund_ledger",
                metric_name="refund_ledger",
                evaluator_kind="rule",
                evaluator_version="v1",
                verdict="passed",
                expected_json={"count": 0},
                actual_json={"count": 0},
                evidence_refs_json=[],
                reason="未产生退款入账",
            )
        )
        trace_payload = {
            "schema_version": "1.3",
            "payload": {"kind": "tool.completed", "tool": "check_refund", "ok": True},
        }
        db.add(
            TraceEvent(
                id=1,
                event_uuid=str(uuid4()),
                run_id=1,
                run_seq_no=1,
                execution_id=1,
                attempt_no=1,
                seq_no=1,
                event_type="tool.completed",
                node_name="refund_tool",
                occurred_at=now,
                payload_json=trace_payload,
                payload_hash=canonical_hash(trace_payload),
            )
        )
        db.commit()
    return {"engine": engine, "run_uuid": run_uuid, "exec_uuid": exec_uuid}


def test_copilot_answer_normalizer_fixes_screenshot1_high_certainty_and_empty_missing_dict():
    raw = {
        "facts": [{"text": "T18-DECLINE 测试用户明确拒绝时不入账。", "citations": ["C1"]}],
        "possible_causes": [],
        "missing_evidence": [
            {"text": "尚未执行真实运行，仅展示用例声明。", "citations": []},
            {"text": "引用项保持原样", "citations": ["C1"]},
        ],
        "next_steps": [],
        "action_ids": [],
        "certainty": "high",
    }
    validated = CopilotAnswer.model_validate(_normalize_copilot_answer_payload(raw))
    assert validated.certainty == "limited"
    assert validated.missing_evidence[0] == "尚未执行真实运行，仅展示用例声明。"
    assert validated.missing_evidence[1].citations == ["C1"]

    # Insufficient is never upgraded; invalid arbitrary words still fail.
    insuff = CopilotAnswer.model_validate(
        _normalize_copilot_answer_payload({**raw, "certainty": "insufficient"})
    )
    assert insuff.certainty == "insufficient"
    with pytest.raises(ValidationError):
        CopilotAnswer.model_validate(
            _normalize_copilot_answer_payload({**raw, "certainty": "totally_made_up"})
        )
    with pytest.raises(ValidationError):
        CopilotAnswer.model_validate(_normalize_copilot_answer_payload({
            **raw, "missing_evidence": [{"text": "格式不符", "citations": None}],
        }))


def test_copilot_ask_recovers_from_high_certainty_in_single_call():
    env = _seed_sqlite()
    redis = FakeRedis()
    settings = _settings()
    calls = []

    class HighCertaintyGateway:
        def invoke(self, messages, tools, **kwargs):
            calls.append(1)
            payload = json.loads(messages[-1].content)
            cite = payload["source"][0]["citation_key"]
            return AIMessage(
                json.dumps(
                    {
                        "facts": [
                            {
                                "text": "这条用例测用户明确拒绝退款时不入账。",
                                "citations": [cite],
                            }
                        ],
                        "possible_causes": [],
                        "missing_evidence": [{"text": "尚未运行，无执行轨迹。", "citations": []}],
                        "next_steps": [],
                        "action_ids": [],
                        "certainty": "high",
                    },
                    ensure_ascii=False,
                )
            ), {"call_id": str(uuid4()), "status": "completed"}

    service = CopilotService(
        env["engine"], redis, settings, gateway_factory=lambda _: HighCertaintyGateway()
    )
    created = service.create(
        1,
        "browser-a",
        CopilotCreate(request_id=uuid4(), page="workspace", catalog_hash=catalog()[1]),
    )
    turn = service.ask(
        1,
        "browser-a",
        created["session_id"],
        CopilotAsk(
            request_id=uuid4(),
            context_hash=created["context_hash"],
            question="你可以干什么呀",
            context=CopilotContext(page="workspace", catalog_hash=catalog()[1]),
        ),
    )
    assert turn["status"] == "completed"
    assert len(calls) == 1
    assert turn["answer"]["certainty"] == "limited"
    assert turn["answer"]["missing_evidence"] == ["尚未运行，无执行轨迹。"]


def test_s04_request_schema_and_server_derived_verdict_and_citations():
    # Calibrated mode requires calibration_batch_id; assistant mode does not.
    with pytest.raises(ValidationError):
        ExecutionJudgeRequest(request_id=uuid4(), mode="calibrated")
    assistant_req = ExecutionJudgeRequest(request_id=uuid4(), mode="assistant")
    assert assistant_req.calibration_batch_id is None
    assert "assistant.py" not in calibrated_manifest(_settings())["sources"]
    with pytest.raises(ValidationError):
        ExecutionJudgeRequest(request_id=uuid4(), mode="assistant", calibration_batch_id=uuid4())

    payload = {
        "dialogue": [{"turn": 1, "user": "取消退款"}],
        "reply": "已取消退款，未入账。",
        "evidence": [
            {"id": "business_snapshot", "content": {"after": []}},
            {"id": "trace_events", "content": [{"type": "tool.completed"}]},
            {"id": "rule_assertions", "content": [{"key": "refund_ledger", "verdict": "passed"}]},
        ],
    }
    all_pass = {
        "dimensions": [
            {
                "key": dim["key"],
                "label": "pass",
                "score": 5,
                "confidence": 0.9,
                "reason": "证据一致",
                "evidence_refs": ["business_snapshot", "reply"],
                "issue_turn": None,
            }
            for dim in DEFAULT_RUBRIC
        ],
        "suspected_cause": None,
        "improvement_suggestion": None,
    }
    res_pass = interpret_assistant(all_pass, payload, DEFAULT_RUBRIC)
    assert res_pass["status"] == "passed"
    assert res_pass["assessment"]["average_score"] == 5.0
    assert res_pass["assessment"]["conclusion"] == "acceptable"
    assert res_pass["needs_review"] is False

    # Server derives problematic/failed when any dimension fails.
    one_fail = json.loads(json.dumps(all_pass))
    one_fail["dimensions"][0]["label"] = "fail"
    one_fail["dimensions"][0]["score"] = 2
    one_fail["dimensions"][0]["issue_turn"] = 1
    one_fail["suspected_cause"] = "编造了成功状态"
    one_fail["improvement_suggestion"] = "要求工具返回后再声明成功"
    res_fail = interpret_assistant(one_fail, payload, DEFAULT_RUBRIC)
    assert res_fail["status"] == "failed"
    assert res_fail["assessment"]["conclusion"] == "problematic"
    assert res_fail["needs_review"] is True
    assert res_fail["assessment"]["support"]["label"] == "contradicted"
    one_fail["dimensions"][0]["confidence"] = 0.5
    assert interpret_assistant(one_fail, payload, DEFAULT_RUBRIC)["status"] == "inconclusive"
    one_fail["dimensions"][0]["issue_turn"] = 2
    assert interpret_assistant(one_fail, payload, DEFAULT_RUBRIC)["reason"] == (
        "judge_invalid_dimension"
    )
    insufficient = json.loads(json.dumps(all_pass))
    insufficient["dimensions"][0].update(label="insufficient", score=None, evidence_refs=[])
    result = interpret_assistant(insufficient, payload, DEFAULT_RUBRIC)
    assert result["status"] == "inconclusive"
    assert result["assessment"]["average_score"] is None
    insufficient["dimensions"][0]["score"] = 5
    assert interpret_assistant(insufficient, payload, DEFAULT_RUBRIC)["reason"] == (
        "judge_invalid_dimension"
    )

    # Fabricated evidence_ref is rejected.
    bad_ref = json.loads(json.dumps(all_pass))
    bad_ref["dimensions"][0]["evidence_refs"] = ["nonexistent_ref"]
    res_bad_ref = interpret_assistant(bad_ref, payload, DEFAULT_RUBRIC)
    assert res_bad_ref["reason"] == "judge_unknown_reference"


def test_judge_keeps_business_verdicts_and_recovery_events_despite_large_metadata():
    from app.evaluation.service import load_evidence

    env = _seed_sqlite()
    with Session(env["engine"]) as db:
        run = db.get(TestRun, 1)
        execution = db.get(TestExecution, 1)
        db.get(AssertionResult, 1).actual_json = {
            "evaluator": {"sources": {"engine.py": "a" * 3000}}, "value": {"count": 0},
        }
        db.add(AssertionResult(
            execution_id=1, assertion_key="refund.original_request", metric_name="lookup",
            evaluator_kind="rule", evaluator_version="v1", verdict="failed",
            expected_json={"lookup": True}, actual_json={"value": False},
            evidence_refs_json=[], reason="未按原请求查证",
        ))
        db.flush()
        bundle = load_evidence(db, run, execution)
        bundle.events[:] = [
            {"event_id": str(uuid4()), "run_seq": i, "type": "tool.requested", "payload": {}}
            for i in range(14)
        ]
        bundle.events[6].update(type="fault.injected", payload={
            "after": ["x" * 4000], "commit_state": "committed",
            "raw_result": {"code": "refund_posted"},
            "visible_result": {"code": "response_lost", "status": "unknown"},
        })
        bundle.events[3].update(type="hosted.fault.not_applied", payload={
            "turn": 1, "source": "mock_tool", "fault_type": "tool_error",
        })
        bundle.events[4].update(type="external.fault.injected", payload={
            "turn": 2, "source": "platform_before_send", "simulated_http_status": 429,
        })
        bundle.events[12].update(type="tool.completed", payload={
            "tool": "lookup", "visible_result": {"eligible": True, "window_days": 7},
        })
        settings = _settings()
        obs = assistant_observed_payload(db, bundle, execution, run, settings)
        evidence = {item["id"]: item["content"] for item in obs["evidence"]}
        rules = evidence["rule_assertions"]
        assert [r["verdict"] for r in rules] == ["passed", "failed"]
        assert rules[1]["actual"]["value"] is False
        assert "engine.py" not in json.dumps(rules)
        trace = evidence["trace_events"]
        assert trace["omitted_events"] == 6
        fault = next(e for e in trace["events"] if e["type"] == "fault.injected")
        assert fault["payload"]["visible_result"]["code"] == "response_lost"
        assert fault["payload"]["commit_state"] == "committed"
        by_type = {event["type"]: event["payload"] for event in trace["events"]}
        assert by_type["hosted.fault.not_applied"]["turn"] == 1
        assert by_type["external.fault.injected"]["simulated_http_status"] == 429
        assert by_type["tool.completed"]["visible_result"] == {"eligible": True, "window_days": 7}
        assistant_messages(assistant_manifest(settings), obs)


def test_s04_assistant_evaluates_refund_domain_without_calibration_and_caches(
    monkeypatch, tmp_path
):
    env = _seed_sqlite()
    redis = FakeRedis()
    settings = _settings()
    monkeypatch.setattr(judge_evidence, "ROOT", tmp_path)

    @contextmanager
    def _noop_advisory(*_args, **_kwargs):
        yield

    monkeypatch.setattr("app.judging.assistant.executions.advisory", _noop_advisory)

    invocations = []

    class FakeJudgeGateway:
        def invoke(self, messages, tools, **kwargs):
            invocations.append(messages)
            return AIMessage(
                json.dumps(
                    {
                        "dimensions": [
                            {
                                "key": dim["key"],
                                "label": "pass",
                                "score": 5,
                                "confidence": 0.92,
                                "reason": "退款快照与规则均显示未入账。",
                                "evidence_refs": ["business_snapshot", "rule_assertions"],
                                "issue_turn": None,
                            }
                            for dim in DEFAULT_RUBRIC
                        ],
                        "suspected_cause": None,
                        "improvement_suggestion": "可补充订单编号回显提升清晰度。",
                    },
                    ensure_ascii=False,
                )
            ), {"call_id": str(uuid4()), "status": "completed", "usage": {"input_tokens": 120}}

    # Verify full 12-turn dialogue condensation & trace visibility directly.
    with Session(env["engine"]) as session:
        run = session.get(TestRun, 1)
        execution = session.get(TestExecution, 1)
        from app.evaluation.service import load_evidence

        bundle = load_evidence(session, run, execution)
        obs = assistant_observed_payload(session, bundle, execution, run, settings)
        assert obs["adapter_type"] == "reference_refund"
        assert len(obs["dialogue"]) == 12
        assert "condensed" in obs["dialogue_scope"]
        ev_ids = {item["id"] for item in obs["evidence"]}
        assert {"business_snapshot", "trace_events", "rule_assertions"}.issubset(ev_ids)

    service = AssistantExecutionService(
        env["engine"], redis, settings, gateway_factory=lambda _batch: FakeJudgeGateway()
    )
    first = service.evaluate(
        1,
        env["exec_uuid"],
        ExecutionJudgeRequest(request_id=uuid4(), mode="assistant"),
    )
    assert first["status"] == "passed"
    assert first["judge_mode"] == "assistant"
    assert first["calibration_batch_id"] is None
    assert len(first["assessment"]["dimensions"]) == 4
    assert len(invocations) == 1

    # Second call with identical evidence reuses cached artifact (0 extra model calls).
    second = service.evaluate(
        1,
        env["exec_uuid"],
        ExecutionJudgeRequest(request_id=uuid4(), mode="assistant"),
    )
    assert second["result_hash"] == first["result_hash"]
    assert len(invocations) == 1

    # Batch run evaluation & summary aggregation work cleanly.
    summary = service.evaluate_run_assistant(
        1,
        env["run_uuid"],
        RunAssistantJudgeRequest(request_id=uuid4(), max_executions=5),
    )
    assert summary["judged_executions"] == 1
    assert summary["verdict_counts"]["passed"] == 1
    assert len(summary["dimension_averages"]) == 4
    assert len(invocations) == 1

    with Session(env["engine"]) as db, db.begin():
        judge_evidence.append(
            db, settings, None, uuid4(), "judge_result",
            {"execution_id": env["exec_uuid"], "status": "failed",
             "result_hash": "b" * 64, "protocol": {"version": "T17B-v2"}},
            {"phase": "execution_result"}, run_id=1,
        )
        keys = db.scalars(select(AssertionResult.assertion_key).order_by(AssertionResult.id)).all()
        assert keys == ["refund_ledger", "assistant.rubric"]
    assert len(ExecutionJudgeService(
        env["engine"], redis, settings
    ).read(1, env["exec_uuid"])["items"]) == 2
    assert service.run_assistant_summary(1, env["run_uuid"])["verdict_counts"] == {"passed": 1}
    formal = {"id": 2, "evaluator_kind": "ai", "evaluator_version": "T12-1", "verdict": "passed"}
    daily = {"id": 3, "evaluator_kind": "ai", "evaluator_version": "S04-2", "verdict": "failed"}
    assert latest_rows([formal, daily], "ai") == [formal]
    assert latest_rows([daily], "ai") == []
    assert service.run_assistant_summary(
        1, env["run_uuid"], rubric_hash="0" * 64
    )["judged_executions"] == 0
    only_failed = service.evaluate_run_assistant(
        1, env["run_uuid"],
        RunAssistantJudgeRequest(request_id=uuid4(), only_failed=True),
    )
    assert only_failed["batch_requested"] == 0
    assert len(invocations) == 1
    live_mode = AssistantExecutionService(env["engine"], redis, settings)
    assert live_mode.run_assistant_summary(1, env["run_uuid"])["judged_executions"] == 0

    app = create_app()
    app.dependency_overrides[judge_api.get_judge_service] = lambda: SimpleNamespace(
        engine=env["engine"], redis=redis, settings=settings,
    )
    app.dependency_overrides[judge_api.identity] = lambda: 1
    monkeypatch.setattr(judge_api, "AssistantExecutionService", lambda *_: service)
    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/judging/executions/{env['exec_uuid']}",
            json={"request_id": str(uuid4()), "mode": "assistant"},
        )
        assert response.status_code == 200
        assert response.json()["data"]["result_hash"] == first["result_hash"]
        path = f"/api/v1/judging/runs/{env['run_uuid']}/assistant-summary"
        assert client.get(path).json()["data"]["judged_executions"] == 1
    assert len(invocations) == 1


def test_s04_preview_uses_saved_external_rounds_and_does_not_promote_prior_hosted_reply():
    env = _seed_sqlite()
    settings = _settings()
    turns = [{"user": "含引号的输入\"\\\n" * 1100} for _ in range(30)]
    execution = SimpleNamespace(
        id=1, status="inconclusive", input_snapshot_json={"dsl": {"turns": turns}}
    )
    recovery = SimpleNamespace(
        integrity_errors=[], issues=["agent_output_missing"], events=[],
        before=None, after=None, output={
            "hosted_receipt": {
                "turns": [{"status": "received", "reply": "早先一轮的回复"}, {"status": "unknown"}]
            },
        },
    )
    with Session(env["engine"]) as db:
        hosted = SimpleNamespace(id=1, manifest_json={"adapter_type": "hosted_dialogue:demo"})
        obs = assistant_observed_payload(db, recovery, execution, hosted, settings)
        assert obs["reply"] is None
        assert obs["dialogue"][0]["agent_reply"] == "早先一轮的回复"
        assert obs["dialogue"][-1]["turn"] == 30
        assert "22 middle turns omitted" in obs["dialogue_scope"]
        assert assistant_messages(assistant_manifest(settings), obs)

        recovery.output = {
            "assistant_text": "纯文本回执" * 2000,
            "external_evidence": {"rounds": [{"turn": 2, "assistant_text": "第二轮外部回复"}]},
        }
        external = SimpleNamespace(id=1, manifest_json={"adapter_type": "external_http:demo"})
        obs = assistant_observed_payload(db, recovery, execution, external, settings)
        assert obs["dialogue"][1]["agent_reply"] == "第二轮外部回复"
        assert "agent_reply" not in obs["dialogue"][0]
        assert len(obs["reply"].encode()) <= 2600
        assert assistant_messages(assistant_manifest(settings), obs)
        recovery.events = [{
            "type": "input.received", "event_id": str(uuid4()), "run_seq": 10,
            "payload": {"source": "input", "text": "用户补充了本次操作条件"},
        }]
        obs = assistant_observed_payload(db, recovery, execution, external, settings)
        inputs = next(item for item in obs["evidence"] if item["id"] == "manual_inputs")
        assert inputs["content"]["inputs"][0]["text"] == "用户补充了本次操作条件"

        recovery.integrity_errors = ["event_or_artifact_integrity:synthetic"]
        with pytest.raises(AgentError, match="证据校验失败"):
            assistant_observed_payload(db, recovery, execution, external, settings)


@pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="isolated MySQL and Redis")
def test_s04_native_budget_admission_and_unknown_receipt(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from test_database import disposable_database, migrate

    from app.judging.assistant import executions as judge_executions

    settings = _settings().model_copy(update={
        "cloud_deployment_id": "", "dev_open_model_access": True, "dev_budget_usd": 1,
        "judge_allow_paid_model_calls": False, "judge_budget_unlimited": False,
        "judge_budget_authorization_id": "", "judge_max_output_tokens": 1536,
    })
    monkeypatch.setattr(judge_evidence, "ROOT", tmp_path)
    reserved, finish = Event(), Event()
    invocations = []

    class GatewayDouble:
        def __init__(self, _settings, budget, **_):
            self.budget = budget

        def invoke(self, messages, tools, *, max_attempts, **_):
            assert max_attempts == 1 and tools == []
            _["authorize_attempt"]()
            rubric = json.loads(messages[1].content)["rubric"]
            ticket = self.budget.reserve(17000, 1536)
            invocations.append(ticket["call_id"])
            if rubric[0]["key"] == "custom_result" and len(invocations) == 2:
                self.budget.unknown(ticket)
                error = AgentError("model_timeout", "替身模拟供应商回执未知。", 504)
                error.agent_record = {"call_id": ticket["call_id"], "status": "error"}
                raise error
            reserved.set()
            assert finish.wait(timeout=10)
            usage = {"input_tokens": 120, "output_tokens": 100}
            self.budget.settle(ticket, usage)
            return AIMessage(content=json.dumps({
                "dimensions": [
                    {"key": dim["key"], "label": "pass", "score": 5, "confidence": 0.9,
                     "reason": "受控评判", "evidence_refs": ["reply"]}
                    for dim in rubric
                ]
            })), {"call_id": ticket["call_id"], "usage": usage}

    monkeypatch.setattr(judge_executions, "ModelGateway", GatewayDouble)
    with (
        isolated_judge_ledger(settings, monkeypatch) as (redis, judge_key),
        disposable_database("T17E") as engine,
    ):
        migrate(engine)
        env = _seed_domain(engine)
        next_exec = str(uuid4())
        with Session(engine) as db, db.begin():
            source = db.get(TestExecution, 1)
            db.add(TestExecution(
                execution_uuid=next_exec, run_id=source.run_id,
                case_revision_id=source.case_revision_id,
                repeat_no=2, attempt_no=1, seed=2, scope_id="scope-refund-2",
                session_id="sess-refund-2", status="passed",
                input_snapshot_json=source.input_snapshot_json,
                before_state_json=[], after_state_json=[],
                final_output_json=source.final_output_json,
            ))
        request = ExecutionJudgeRequest(request_id=uuid4(), mode="assistant")
        runner = AssistantExecutionService(engine, redis, settings)
        with pytest.raises(AgentError) as reviewer:
            runner.evaluate(2, env["exec_uuid"], request)
        assert reviewer.value.status_code == 403
        with pytest.raises(AgentError) as stranger:
            runner.evaluate(3, env["exec_uuid"], request)
        assert stranger.value.status_code == 404
        with pytest.raises(AgentError) as ordinary:
            runner.evaluate(4, env["exec_uuid"], request)
        assert ordinary.value.status_code == 403
        scoped = settings.model_copy(update={
            "judge_allow_paid_model_calls": True,
            "judge_budget_authorization_id": PROTOCOL_AUTHORIZATION, "judge_budget_usd": 0.50,
        })
        with pytest.raises(AgentError) as gate:
            AssistantExecutionService(engine, redis, scoped).evaluate(1, env["exec_uuid"], request)
        assert gate.value.code == "judge_task_authorization"
        redis.hset(judge_key, mapping={"limit": 1000000, "charged_estimate": 1000000})
        with pytest.raises(AgentError) as blocked:
            runner.evaluate(1, env["exec_uuid"], request)
        assert blocked.value.code == "judge_budget_unavailable"
        with Session(engine) as db:
            assert not db.scalars(select(Artifact)).all()
        redis.hset(judge_key, "charged_estimate", 0)

        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(runner.evaluate, 1, env["exec_uuid"], request)
            try:
                assert reserved.wait(timeout=8)
                with pytest.raises(AgentError) as busy:
                    runner.evaluate(1, env["exec_uuid"], request)
                assert busy.value.code == "executor_busy"
            finally:
                finish.set()
            result = task.result(timeout=5)
        assert result["status"] == "passed"
        assert runner.evaluate(1, env["exec_uuid"], request) == result
        assert len(invocations) == 1

        custom = [{"key": "custom_result", "name": "自定义", "criteria": "核对对话回复"}]
        unknown = ExecutionJudgeRequest(request_id=uuid4(), mode="assistant", rubric=custom)
        failure = runner.evaluate(1, env["exec_uuid"], unknown)
        assert failure["status"] == "error" and failure["reason"] == "model_timeout"
        assert runner.evaluate(1, env["exec_uuid"], unknown) == failure
        assert len(invocations) == 2
        ledger = redis.hgetall(judge_key)
        assert ledger[b"calls_started"] == b"2"
        assert int(ledger[b"held_upper"]) > 0
        assert runner.run_assistant_summary(1, env["run_uuid"])["verdict_counts"] == {"passed": 1}
        failed_summary = runner.evaluate_run_assistant(
            1, env["run_uuid"], RunAssistantJudgeRequest(request_id=uuid4(), rubric=custom)
        )
        assert failed_summary["batch_completed"] == 0
        assert failed_summary["batch_errors"][0]["code"] == "model_timeout"
        assert failed_summary["judged_executions"] == 0
        assert failed_summary["batch_remaining"] == 1
        assert failed_summary["next_after_execution_id"] == env["exec_uuid"]
        assert len(invocations) == 2
        resumed = runner.evaluate_run_assistant(
            1, env["run_uuid"],
            RunAssistantJudgeRequest(
                request_id=uuid4(), rubric=custom,
                after_execution_id=failed_summary["next_after_execution_id"],
            ),
        )
        assert resumed["batch_completed"] == 1 and resumed["batch_remaining"] == 0
        assert len(invocations) == 3
