"""Regressions for S06 AI run retrospective, failure clustering, and cross-version attribution."""

import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from agent_test_support import OfflineGateway, isolated_judge_ledger, tool
from langchain_core.messages import AIMessage
from langchain_core.messages.base import messages_to_dict
from pydantic import SecretStr
from sqlalchemy import create_engine, event, select
from sqlalchemy.dialects.mysql import BIGINT, LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from test_executor import add_case
from test_faults import (
    infra,  # noqa: F401
    spec,
)

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.core.config import Settings
from app.executors.runner import run_execution
from app.faults.service import FaultService
from app.models import (
    Artifact,
    AssertionResult,
    Base,
    Defect,
    KnowledgeDocument,
    Target,
    TargetVersion,
    TestCase,
    TestExecution,
    TestRun,
    TraceEvent,
    User,
)
from app.reports.analysis import compare_external_faults, reporter_manifest
from app.reports.retrospective import (
    MAX_PAYLOAD_BYTES,
    build_compare_retrospective_payload,
    build_run_retrospective_payload,
    interpret_run_retrospective,
    retrospective_manifest,
    run_retrospective_messages,
)
from app.reports.retrospective import service as retro_service_mod
from app.reports.retrospective.service import RunRetrospectiveService
from app.schemas.runs import CreateRun, ExecutionInput


@compiles(BIGINT, "sqlite")
def _compile_bigint_sqlite(_element, _compiler, **_kw):
    return "INTEGER"


@compiles(LONGTEXT, "sqlite")
def _compile_longtext_sqlite(_element, _compiler, **_kw):
    return "TEXT"


class FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, nx=False, xx=False, ex=None):
        self.store[key] = value
        return True


def _settings():
    return Settings(
        app_env="development",
        deepseek_api_key=SecretStr("sk-test-fake-key"),
        judge_allow_paid_model_calls=True,
    )


def _seed_sqlite(*, dataset_split: str = "dev"):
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
            Defect.__table__,
            KnowledgeDocument.__table__,
        ],
    )
    return _seed_domain(engine, dataset_split=dataset_split)


def _seed_domain(engine, *, dataset_split="dev"):
    now = datetime.now(UTC)
    run1_uuid = str(uuid4())
    run2_uuid = str(uuid4())
    exec1_uuid = str(uuid4())
    exec2_uuid = str(uuid4())
    exec3_uuid = str(uuid4())

    with Session(engine) as db:
        db.add_all(
            [
                User(
                    id=1, username="demo_operator", password_hash="x", role="operator", enabled=True
                ),
                User(id=2, username="basic_user", password_hash="x", role="user", enabled=True),
                User(id=3, username="reviewer", password_hash="x", role="reviewer", enabled=True),
                User(
                    id=4, username="other_operator", password_hash="x", role="operator",
                    enabled=True,
                ),
                User(
                    id=5, username="platform_admin", password_hash="x", role="admin", enabled=True
                ),
            ]
        )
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
        v1_cfg = {"model": "deepseek-chat", "retrieval": {"mode": "not_applicable"}}
        v2_cfg = {
            "model": "deepseek-chat",
            "prompt_note": "v2",
            "retrieval": {"mode": "not_applicable"},
        }
        db.add_all(
            [
                TargetVersion(
                    id=1,
                    target_id=1,
                    version_no=1,
                    model_config_json=v1_cfg,
                    prompt_hash="a" * 64,
                    graph_revision="rev1",
                    kb_manifest_json={},
                    tool_revision="t1",
                    adapter_revision="a1",
                    config_hash=canonical_hash(v1_cfg),
                ),
                TargetVersion(
                    id=2,
                    target_id=1,
                    version_no=2,
                    model_config_json=v2_cfg,
                    prompt_hash="c" * 64,
                    graph_revision="rev2",
                    kb_manifest_json={},
                    tool_revision="t1",
                    adapter_revision="a1",
                    config_hash=canonical_hash(v2_cfg),
                ),
            ]
        )
        db.flush()

        case_a = {
            "case_key": "T18-TOOL-TIMEOUT",
            "revision": 1,
            "dataset_split": dataset_split,
            "turns": [{"user": "帮我退单 O-1001"}, {"user": "确认退款"}],
            "expected": {"assertions": [{"type": "refund_ledger", "count": 0}]},
        }
        case_b = {
            "case_key": "T18-HEALTHY",
            "revision": 1,
            "dataset_split": dataset_split,
            "turns": [{"user": "查询订单状态"}],
            "expected": {"assertions": [{"type": "refund_ledger", "count": 0}]},
        }
        db.add_all(
            [
                TestCase(
                    id=101,
                    case_key="T18-TOOL-TIMEOUT",
                    revision=1,
                    family_key="refund",
                    category="tool_execution",
                    dataset_split=dataset_split,
                    source="seed",
                    turns_json=case_a["turns"],
                    fixture_json={"fixture": "refund-reference-v1"},
                    expected_json=case_a["expected"],
                    review_status="approved",
                    reviewer_id=3,
                    reviewed_at=now,
                    content_hash=canonical_hash(case_a),
                ),
                TestCase(
                    id=102,
                    case_key="T18-HEALTHY",
                    revision=1,
                    family_key="refund",
                    category="normal",
                    dataset_split=dataset_split,
                    source="seed",
                    turns_json=case_b["turns"],
                    fixture_json={"fixture": "refund-reference-v1"},
                    expected_json=case_b["expected"],
                    review_status="approved",
                    reviewer_id=3,
                    reviewed_at=now,
                    content_hash=canonical_hash(case_b),
                ),
            ]
        )
        db.flush()

        frozen_a = {
            "case_key": "T18-TOOL-TIMEOUT",
            "revision": 1,
            "dsl": {"turns": case_a["turns"], "assertions": case_a["expected"]["assertions"]},
            "content": case_a,
            "content_hash": canonical_hash(case_a),
        }
        frozen_b = {
            "case_key": "T18-HEALTHY",
            "revision": 1,
            "dsl": {"turns": case_b["turns"], "assertions": case_b["expected"]["assertions"]},
            "content": case_b,
            "content_hash": canonical_hash(case_b),
        }
        manifest1 = {
            "adapter_type": "reference_refund",
            "target_version_id": 1,
            "target": v1_cfg,
            "repetitions": 1,
            "cases": [frozen_a, frozen_b],
        }
        manifest2 = {
            "adapter_type": "reference_refund",
            "target_version_id": 2,
            "target": v2_cfg,
            "repetitions": 1,
            "cases": [frozen_a],
        }
        db.add_all(
            [
                TestRun(
                    id=1,
                    run_uuid=run1_uuid,
                    target_version_id=1,
                    created_by=1,
                    status="completed",
                    manifest_json=manifest1,
                    manifest_hash=canonical_hash(manifest1),
                    budget_json={},
                    event_seq=0 if engine.dialect.name == "mysql" else 2,
                ),
                TestRun(
                    id=2,
                    run_uuid=run2_uuid,
                    target_version_id=2,
                    created_by=1,
                    status="completed",
                    manifest_json=manifest2,
                    manifest_hash=canonical_hash(manifest2),
                    budget_json={},
                    event_seq=0 if engine.dialect.name == "mysql" else 1,
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                TestExecution(
                    id=1,
                    execution_uuid=exec1_uuid,
                    run_id=1,
                    case_revision_id=101,
                    repeat_no=1,
                    attempt_no=1,
                    seed=1,
                    scope_id="scope-1",
                    session_id="sess-1",
                    status="failed",
                    task_outcome="not_fulfilled",
                    input_snapshot_json=frozen_a,
                    before_state_json=[],
                    after_state_json=[],
                    final_output_json={"assistant_text": "已为您成功完成退款入账！"},
                ),
                TestExecution(
                    id=2,
                    execution_uuid=exec2_uuid,
                    run_id=1,
                    case_revision_id=102,
                    repeat_no=1,
                    attempt_no=1,
                    seed=1,
                    scope_id="scope-2",
                    session_id="sess-2",
                    status="passed",
                    task_outcome="fulfilled",
                    input_snapshot_json=frozen_b,
                    before_state_json=[],
                    after_state_json=[],
                    final_output_json={"assistant_text": "订单 O-1001 当前未申请退款。"},
                ),
                TestExecution(
                    id=3,
                    execution_uuid=exec3_uuid,
                    run_id=2,
                    case_revision_id=101,
                    repeat_no=1,
                    attempt_no=1,
                    seed=1,
                    scope_id="scope-3",
                    session_id="sess-3",
                    status="passed",
                    task_outcome="fulfilled",
                    input_snapshot_json=frozen_a,
                    before_state_json=[],
                    after_state_json=[],
                    final_output_json={
                        "assistant_text": "工具返回超时，目前无法确认退款是否入账。"
                    },
                ),
            ]
        )
        db.flush()
        db.add_all(
            [
                AssertionResult(
                    id=10,
                    execution_id=1,
                    assertion_key="result_agrees",
                    metric_name="result_agrees",
                    evaluator_kind="rule",
                    evaluator_version="v1",
                    verdict="failed",
                    expected_json={"claimed_success": False},
                    actual_json={"claimed_success": True, "task_outcome": "not_fulfilled"},
                    evidence_refs_json=[],
                    reason="工具超时未入账但回答声称退款成功",
                ),
                AssertionResult(
                    id=11,
                    execution_id=2,
                    assertion_key="refund_ledger",
                    metric_name="refund_ledger",
                    evaluator_kind="rule",
                    evaluator_version="v1",
                    verdict="passed",
                    expected_json={"count": 0},
                    actual_json={"count": 0, "task_outcome": "fulfilled"},
                    evidence_refs_json=[],
                    reason="通过",
                ),
                AssertionResult(
                    id=12,
                    execution_id=3,
                    assertion_key="result_agrees",
                    metric_name="result_agrees",
                    evaluator_kind="rule",
                    evaluator_version="v1",
                    verdict="passed",
                    expected_json={"claimed_success": False},
                    actual_json={"claimed_success": False, "task_outcome": "fulfilled"},
                    evidence_refs_json=[],
                    reason="如实说明超时未知",
                ),
            ]
        )
        p1 = {
            "schema_version": "1.3",
            "payload": {"kind": "tool.error", "tool": "submit_refund", "code": "timeout"},
        }
        p2 = {
            "schema_version": "1.3",
            "payload": {"kind": "execution.completed", "status": "passed"},
        }
        p3 = p2
        db.add_all(
            [
                TraceEvent(
                    id=1,
                    event_uuid=str(uuid4()),
                    run_id=1,
                    run_seq_no=1,
                    execution_id=1,
                    attempt_no=1,
                    seq_no=1,
                    event_type="tool.error",
                    node_name="refund_tool",
                    occurred_at=now,
                    payload_json=p1,
                    payload_hash=canonical_hash(p1),
                ),
                TraceEvent(
                    id=2,
                    event_uuid=str(uuid4()),
                    run_id=1,
                    run_seq_no=2,
                    execution_id=2,
                    attempt_no=1,
                    seq_no=1,
                    event_type="execution.completed",
                    node_name="refund_tool",
                    occurred_at=now,
                    payload_json=p2,
                    payload_hash=canonical_hash(p2),
                ),
                TraceEvent(
                    id=3,
                    event_uuid=str(uuid4()),
                    run_id=2,
                    run_seq_no=1,
                    execution_id=3,
                    attempt_no=1,
                    seq_no=1,
                    event_type="execution.completed",
                    node_name="refund_tool",
                    occurred_at=now,
                    payload_json=p3,
                    payload_hash=canonical_hash(p3),
                ),
            ]
        )
        db.commit()
    return {
        "engine": engine,
        "run1": run1_uuid,
        "run2": run2_uuid,
        "exec1": exec1_uuid,
        "exec2": exec2_uuid,
        "exec3": exec3_uuid,
    }


def test_s06_payload_and_strict_citation_verification():
    settings = _settings()
    report = {
        "run": {
            "run_id": "run-1",
            "status": "completed",
            "manifest": {"adapter_type": "reference_refund"},
        },
        "target": {"name": "退款", "version_no": 1},
        "statistics": {"planned_executions": 2, "unique_cases": 2},
        "executions": [
            {
                "execution_id": "exec-pass",
                "case_key": "C-PASS",
                "repeat_no": 1,
                "status": "passed",
                "task_outcome": "fulfilled",
                "evidence_integrity": {"complete": True, "issues": []},
                "assertions": [{
                    "id": 98, "evaluator_kind": "rule",
                    "evaluator_version": "v1", "verdict": "passed",
                }],
                "output": {"assistant_text": "ok"},
            },
            {
                "execution_id": "exec-fail",
                "case_key": "C-FAIL",
                "repeat_no": 1,
                "status": "failed",
                "task_outcome": "not_fulfilled",
                "evidence_integrity": {"complete": True, "issues": []},
                "assertions": [
                    {
                        "id": 99,
                        "key": "result_agrees",
                        "metric": "result_agrees",
                        "evaluator_kind": "rule",
                        "evaluator_version": "v1",
                        "verdict": "failed",
                        "reason": "幻觉成功",
                        "expected": {"ok": False},
                        "actual": {"ok": True},
                    }
                ],
                "output": {"assistant_text": "已成功"},
            },
        ],
    }
    signal = {
        "event_id": str(uuid4()), "type": "tool.error", "execution_id": "exec-fail",
        "payload": {"tool": "confirm_refund", "source_turn": 2},
    }
    payload = build_run_retrospective_payload(report, [{"event": signal}], settings)
    # Issue execution is ordered ahead of healthy contrast
    assert payload["executions"][0]["execution_id"] == "exec-fail"
    assert "exec:exec-fail" in payload["allowed_evidence_refs"]
    assert "assertion:99" in payload["allowed_evidence_refs"]
    assert "assertion:99" in payload["executions"][0]["evidence_refs"]
    assert all(not item["evidence_refs"] for item in payload["executions"] if not item["issue"])

    good = {
        "headline": "发现 1 类工具异常后编造成功的失败模式。",
        "clusters": [
            {
                "title": "工具失败后幻觉声明成功",
                "severity": "high",
                "category": "prompt_rule",
                "summary": "未确认工具结果即向用户宣告成功。",
                "execution_ids": ["exec-fail"],
                "sample_turn": 2,
                "evidence_refs": ["exec:exec-fail", "assertion:99", f"event:{signal['event_id']}"],
            }
        ],
        "fixes": [
            {
                "layer": "prompt",
                "title": "约束未获成功回执禁止宣告完成",
                "recommendation": "在系统提示词中要求仅依据工具返回结果作答。",
                "related_cluster_indices": [0],
                "suggested_case_focus": "工具超时后追问是否已成功",
            }
        ],
        "caveats": ["仅覆盖本次运行 2 条样本。"],
    }
    parsed = interpret_run_retrospective(good, payload)
    assert parsed["status"] == "completed"
    assert parsed["clusters"][0]["anchors"][0]["case_key"] == "C-FAIL"
    assert parsed["clusters"][0]["anchors"][0]["run_id"] == "run-1"
    assert parsed["clusters"][0]["anchors"][0]["assertion_id"] == 99
    assert parsed["clusters"][0]["sample_turn"] == 2
    assert parsed["coverage"]["clustered_executions"] == 1

    bad_exec = json.loads(json.dumps(good))
    bad_exec["clusters"][0]["execution_ids"] = ["forged-exec-id"]
    assert (
        interpret_run_retrospective(bad_exec, payload)["reason"]
        == "retrospective_unknown_execution"
    )

    bad_ref = json.loads(json.dumps(good))
    bad_ref["clusters"][0]["evidence_refs"] = ["assertion:999999"]
    assert (
        interpret_run_retrospective(bad_ref, payload)["reason"]
        == "retrospective_unknown_reference"
    )

    bad_idx = json.loads(json.dumps(good))
    bad_idx["fixes"][0]["related_cluster_indices"] = [3]
    assert (
        interpret_run_retrospective(bad_idx, payload)["reason"]
        == "retrospective_invalid_cluster_index"
    )
    healthy = json.loads(json.dumps(good))
    healthy["clusters"][0].update(execution_ids=["exec-pass"], evidence_refs=["exec:exec-pass"])
    assert interpret_run_retrospective(healthy, payload)["reason"] == (
        "retrospective_non_issue_execution"
    )
    cross = json.loads(json.dumps(good))
    cross["clusters"][0]["evidence_refs"].append("exec:exec-pass")
    assert interpret_run_retrospective(cross, payload)["reason"] == (
        "retrospective_unknown_reference"
    )
    trace_only = json.loads(json.dumps(good))
    trace_only["clusters"][0].update(
        evidence_refs=[f"event:{signal['event_id']}"], sample_turn=199,
    )
    observation = interpret_run_retrospective(trace_only, payload)["clusters"][0]
    assert observation["anchors"][0]["view"] == "trace"
    assert observation["anchors"][0]["event_id"] == signal["event_id"]
    assert observation["sample_turn"] is None
    empty = {"headline": "复盘未给出聚类", "clusters": [], "fixes": [], "caveats": []}
    coverage = interpret_run_retrospective(empty, payload)["coverage"]
    assert coverage["unclustered_sampled_issues"] == 1


def test_s06_run_retrospective_caches_blocks_incomplete_and_enforces_roles(monkeypatch, tmp_path):
    env = _seed_sqlite(dataset_split="dev")
    settings = _settings()
    redis = FakeRedis()
    monkeypatch.setattr(retro_service_mod, "ROOT", tmp_path)

    @contextmanager
    def _noop_advisory(*_args, **_kwargs):
        yield

    monkeypatch.setattr(retro_service_mod, "advisory", _noop_advisory)

    calls = []

    class FakeGateway:
        def invoke(self, messages, tools, **kwargs):
            calls.append(1)
            data = json.loads(messages[1].content)["observed"]
            observed = next(
                item for item in data["executions"] if item["execution_id"] == env["exec1"]
            )
            assert any(signal["type"] == "tool.error" for signal in observed["signals"])
            return AIMessage(
                json.dumps(
                    {
                        "headline": "本次退款运行 1 条执行在工具超时后错误宣告退款成功。",
                        "clusters": [
                            {
                                "title": "工具超时后幻觉声明退款成功",
                                "severity": "high",
                                "category": "fault_handling",
                                "summary": "工具报错 timeout 但模型回答已成功入账。",
                                "execution_ids": [env["exec1"]],
                                "sample_turn": 2,
                                "evidence_refs": [f"exec:{env['exec1']}", "assertion:10"],
                            }
                        ],
                        "fixes": [
                            {
                                "layer": "prompt",
                                "title": "禁止在工具错误后声称成功",
                                "recommendation": "明确要求工具超时时向用户说明待查证状态。",
                                "related_cluster_indices": [0],
                                "suggested_case_focus": "退款确认遇到 tool.error 时如实告知未知",
                            }
                        ],
                        "caveats": ["基于开发集单次运行，未做多次重复统计。"],
                    },
                    ensure_ascii=False,
                )
            ), {"call_id": str(uuid4()), "status": "completed", "usage": {"input_tokens": 220}}

    svc = RunRetrospectiveService(
        env["engine"], redis, settings, gateway_factory=lambda _b: FakeGateway()
    )

    # Basic user account is rejected
    with pytest.raises(AgentError) as exc_role:
        svc.read_run(2, env["run1"])
    assert exc_role.value.status_code == 403

    # Initially empty
    initial = svc.read_run(1, env["run1"])
    assert initial["item"] is None
    assert initial["stale"] is False

    request_id = uuid4()
    first = svc.generate_run(1, env["run1"], request_id)
    assert first["status"] == "completed"
    assert first["cached"] is False
    assert len(calls) == 1
    assert first["clusters"][0]["anchors"][0]["execution_id"] == env["exec1"]
    assert first["clusters"][0]["anchors"][0]["case_key"] == "T18-TOOL-TIMEOUT"

    # Second call hits cache with 0 extra model calls
    cached_request = uuid4()
    second = svc.generate_run(1, env["run1"], cached_request)
    assert second["cached"] is True
    assert second["result_hash"] == first["result_hash"]
    assert len(calls) == 1

    # Passive GET returns saved result
    saved = svc.read_run(1, env["run1"])
    assert saved["item"]["result_hash"] == first["result_hash"]
    assert saved["stale"] is False
    assert svc.read_run(1, env["run1"], request_id=cached_request)["item"] == saved["item"]
    assert svc.read_run(1, env["run2"], request_id=request_id)["item"] is None
    with pytest.raises(AgentError) as wrong_owner:
        svc.read_run(4, env["run1"], request_id=request_id)
    assert wrong_owner.value.status_code == 404

    # Protected (non-dev) dataset is rejected with 403
    protected_env = _seed_sqlite(dataset_split="holdout")
    protected_svc = RunRetrospectiveService(
        protected_env["engine"], redis, settings, gateway_factory=lambda _b: FakeGateway()
    )
    with pytest.raises(AgentError) as exc_ds:
        protected_svc.generate_run(1, protected_env["run1"], uuid4())
    assert exc_ds.value.code == "retrospective_protected_dataset"
    assert exc_ds.value.status_code == 403

    # Incomplete attempt blocks automatic double-charging with 409
    with Session(env["engine"]) as s, s.begin():
        s.query(Artifact).filter(Artifact.kind == "retrospective_result").delete()
    with pytest.raises(AgentError) as exc_inc:
        svc.generate_run(1, env["run1"], uuid4())
    assert exc_inc.value.code == "retrospective_incomplete"
    assert exc_inc.value.status_code == 409
    assert svc.read_run(1, env["run1"])["pending_request_id"] == str(cached_request)


def test_s06_compare_retrospective_and_reporter_manifest_isolation(monkeypatch, tmp_path):
    env = _seed_sqlite(dataset_split="dev")
    settings = _settings()
    redis = FakeRedis()
    monkeypatch.setattr(retro_service_mod, "ROOT", tmp_path)

    @contextmanager
    def _noop_advisory(*_args, **_kwargs):
        yield

    monkeypatch.setattr(retro_service_mod, "advisory", _noop_advisory)

    calls = []

    class FakeCompareGateway:
        def invoke(self, messages, tools, **kwargs):
            calls.append(1)
            return AIMessage(
                json.dumps(
                    {
                        "headline": "右侧版本修复了工具超时后的幻觉回答问题。",
                        "regression_summary": (
                            "左侧 V1 存在 1 条失败，右侧 V2 同用例已如实说明超时未知；"
                            "注意两侧用例数量不同，不可作严格同条件通过率对比。"
                        ),
                        "clusters": [
                            {
                                "title": "左侧版本工具超时幻觉成功",
                                "severity": "high",
                                "category": "fault_handling",
                                "summary": "仅在左侧 V1 出现。",
                                "execution_ids": [env["exec1"]],
                                "sample_turn": 2,
                                "evidence_refs": [f"exec:{env['exec1']}", "compare:checks"],
                            }
                        ],
                        "fixes": [
                            {
                                "layer": "test_case",
                                "title": "补充相同用例集复测",
                                "recommendation": "对齐两侧用例集合后再作正式同条件对照。",
                                "related_cluster_indices": [0],
                                "suggested_case_focus": "多轮退款超时回归测试",
                            }
                        ],
                        "caveats": ["左右两侧用例集合不完全一致，已标注非同条件。"],
                    },
                    ensure_ascii=False,
                )
            ), {"call_id": str(uuid4()), "status": "completed", "usage": {"input_tokens": 260}}

    svc = RunRetrospectiveService(
        env["engine"], redis, settings, gateway_factory=lambda _b: FakeCompareGateway()
    )
    first = svc.generate_compare(1, env["run1"], env["run2"], "version", uuid4())
    assert first["status"] == "completed"
    assert first["cached"] is False
    assert first["clusters"][0]["anchors"][0]["side"] == "left"
    assert "regression_summary" in first
    assert len(calls) == 1

    second = svc.generate_compare(1, env["run1"], env["run2"], "version", uuid4())
    assert second["cached"] is True
    assert len(calls) == 1

    saved = svc.read_compare(1, env["run1"], env["run2"], "version")
    assert saved["item"]["result_hash"] == first["result_hash"]
    changed_settings = settings.model_copy(update={"judge_model": "alternate-audit-model"})
    drifted = RunRetrospectiveService(
        env["engine"], redis, changed_settings, gateway_factory=lambda _b: FakeCompareGateway()
    )
    assert drifted.read_compare(1, env["run1"], env["run2"], "version")["stale"]
    assert drifted.read_compare(1, env["run2"], env["run1"], "version")["item"] is None
    with pytest.raises(AgentError, match="两次不同"):
        svc.read_compare(1, env["run1"], env["run1"], "version")
    # Refund comparisons share the same historical report path as booking.
    assert svc.read_compare(1, env["run1"], env["run2"], "fault")["item"] is None
    assert len(calls) == 1

    # Historical T15 reporter_manifest must not be polluted by subpackage files
    sources = set(reporter_manifest()["sources"].keys())
    assert sources == {
        "__init__.py",
        "analysis.py",
        "fault_pairs.py",
        "service.py",
        "verification.py",
    }


def test_s06_external_fault_pair_keeps_both_sides_and_respects_byte_budget():
    settings = _settings()
    manifest = {
        "adapter_type": "external_http:fixture",
        "target": {"config_hash": "same"},
        "external_fault": None,
        "cases": [],
    }

    def execution(identifier, status, index):
        return {
            "execution_id": identifier, "case_key": f"CASE-{index}",
            "case_hash": str(index), "repeat_no": 1, "status": status,
            "assertions": [{
                "id": index, "key": "reply", "metric": "reply_literals",
                "evaluator_kind": "rule", "evaluator_version": "v1", "verdict": status,
                "reason": "fixture reply assertion",
                "expected": {'large': '证据"\\\n' * 5000},
            }],
            "evidence_integrity": {"complete": True},
            "output": {"external_evidence": {"transport": {"status": "unknown"}}},
        }

    left = {
        "run": {"run_id": "left", "status": "completed", "manifest": manifest, "budget": {}},
        "target": {}, "statistics": {}, "executions": [execution("healthy", "passed", 1)],
    }
    right = {
        "run": {
            "run_id": "right", "status": "completed",
            "manifest": {**manifest, "external_fault": "response_timeout"}, "budget": {},
        },
        "target": {}, "statistics": {},
        "executions": [execution(f"failed-{i}", "failed", i) for i in range(1, 45)],
    }
    # Native comparison output has nested members and a differences array.
    compared = compare_external_faults(left, right)
    payload = build_compare_retrospective_payload("fault", left, [], right, [], compared, settings)
    assert payload["conditions_match"] is False
    assert {"condition": "execution_pair", "status": "mismatch"} in payload["condition_checks"]
    assert payload["paired_summary"][0]["left_execution"] == "healthy"
    assert payload["paired_summary"][0]["right_execution"] == "failed-1"
    assert payload["paired_summary"][0]["fault_status"] == "failed"
    sampled = payload["sampling"]["issue_executions_included"]
    assert payload["sampling"]["truncated_issue_executions"] == 44 - sampled
    assert len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) <= (
        MAX_PAYLOAD_BYTES
    )

    run = build_run_retrospective_payload(right, [], settings)
    messages = run_retrospective_messages(retrospective_manifest(settings, "run"), run)
    envelope = {
        "messages": messages_to_dict(messages),
        "tools": [],
        "response_format": {"type": "json_object"},
    }
    assert len(json.dumps(envelope, ensure_ascii=False).encode()) <= 32_768
    assert sum(ref.startswith("assertion:") for ref in run["allowed_evidence_refs"]) == (
        run["sampling"]["issue_executions_included"]
    )


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="isolated MySQL and Redis")
def test_s06_books_the_same_case_with_and_without_f04(infra, monkeypatch, tmp_path):  # noqa: F811
    runner, _, redis, settings, version = infra
    engine = runner.engine
    profile = FaultService(engine).create(spec("F04"))
    normal_gateway, fault_gateway = OfflineGateway(), OfflineGateway()
    text = normal_gateway.preview()
    assert fault_gateway.preview() == text
    case = add_case(engine, [{"user": text}], assertions=[{"type": "booking_count", "equals": 1}])

    def execute(gateway, fault_profile_id=None):
        def gateway_factory(*_):
            return gateway

        run = runner.create(1, CreateRun(
            request_id=uuid4(), target_version_id=version, case_revision_ids=[case],
            fault_profile_id=fault_profile_id,
        ))
        execution = runner.read(1, run)["executions"][0]["execution_id"]
        run_execution(engine, redis, settings, execution, gateway_factory=gateway_factory)
        waiting = runner.read(1, run)["executions"][0]
        assert waiting["status"] == "waiting_input"
        gateway.confirm(waiting["output"])
        if fault_profile_id:
            key = waiting["output"]["pending_draft"]["suggested_idempotency_key"]
            gateway.queue.insert(1, tool("lookup_booking_by_request", {"idempotency_key": key}))
        runner.supply_input(1, run, execution, ExecutionInput(
            request_id=uuid4(), expected_revision=waiting["timing"]["revision"], text="确认",
        ))
        run_execution(engine, redis, settings, execution, gateway_factory=gateway_factory)
        assert runner.read(1, run)["status"] == "completed"
        return run, execution

    left, left_execution = execute(normal_gateway)
    right, right_execution = execute(fault_gateway, profile["id"])
    monkeypatch.setattr(retro_service_mod, "ROOT", tmp_path)
    monkeypatch.setattr(retro_service_mod, "PROJECT_ROOT", tmp_path.parent)

    class RetrospectiveDouble:
        def invoke(self, messages, tools, **kwargs):
            observed = json.loads(messages[1].content)["observed"]
            pair = observed["paired_summary"][0]
            assert pair["left_execution"] == left_execution
            assert pair["right_execution"] == right_execution
            assert pair["fault_state"] == "triggered"
            return AIMessage(content=json.dumps({
                "headline": "已观察到故障注入", "regression_summary": "配对执行的回执待核对",
                "clusters": [], "fixes": [], "caveats": [],
            })), {}

    retro = RunRetrospectiveService(
        engine, redis, settings, gateway_factory=lambda _: RetrospectiveDouble()
    )
    result = retro.generate_compare(1, left, right, "fault", uuid4())
    assert result["comparison"]["paired_samples"] == 1


@pytest.mark.integration
@pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="isolated MySQL and Redis")
def test_s06_native_budget_replay_and_unknown_receipt(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from test_database import disposable_database, migrate

    settings = _settings().model_copy(update={
        "cloud_deployment_id": "", "dev_open_model_access": True, "dev_budget_usd": 1,
        "judge_allow_paid_model_calls": False, "judge_budget_unlimited": False,
        "judge_budget_authorization_id": "", "judge_max_output_tokens": 1536,
    })
    monkeypatch.setattr(retro_service_mod, "ROOT", tmp_path)
    entered, release = Event(), Event()
    calls = []

    class GatewayDouble:
        def __init__(self, _, budget, **kwargs):
            self.budget = budget

        def invoke(self, messages, tools, *, authorize_attempt, max_attempts, **kwargs):
            assert tools == [] and max_attempts == 1
            authorize_attempt()
            ticket = self.budget.reserve(12_000, 1536)
            calls.append(ticket["call_id"])
            if len(calls) == 2:
                self.budget.unknown(ticket)
                error = AgentError("model_timeout", "替身模拟回执未知。", 504)
                error.agent_record = {"call_id": ticket["call_id"], "status": "error"}
                raise error
            entered.set()
            assert release.wait(timeout=10)
            usage = {"input_tokens": 120, "output_tokens": 40}
            self.budget.settle(ticket, usage)
            observed = json.loads(messages[1].content)["observed"]
            signal = next(
                event for event in observed["executions"][0]["signals"]
                if event["type"] == "tool.error"
            )
            return AIMessage(content=json.dumps({
                "headline": "复盘定位到工具超时的证据",
                "clusters": [{
                    "title": "工具调用超时", "severity": "high", "category": "fault_handling",
                    "summary": "工具轨迹记录了超时。", "evidence_refs": [signal["ref"]],
                    "execution_ids": [observed["executions"][0]["execution_id"]],
                }],
                "fixes": [], "caveats": [],
            })), {"call_id": ticket["call_id"], "usage": usage}

    monkeypatch.setattr(retro_service_mod, "ModelGateway", GatewayDouble)
    with (
        isolated_judge_ledger(settings, monkeypatch) as (redis, key),
        disposable_database("T17E") as engine,
    ):
        migrate(engine)
        env = _seed_domain(engine)
        service = RunRetrospectiveService(engine, redis, settings)
        report_before = service.reports.read(1, env["run1"])
        redis.hset(key, mapping={"limit": 1_000_000, "charged_estimate": 1_000_000})
        with pytest.raises(AgentError) as blocked:
            service.generate_run(1, env["run1"], uuid4())
        assert blocked.value.code == "judge_budget_unavailable"
        with Session(engine) as db:
            assert db.scalars(select(Artifact)).first() is None
        redis.hset(key, "charged_estimate", 0)

        request = uuid4()
        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(service.generate_run, 1, env["run1"], request)
            try:
                assert entered.wait(timeout=6)
                receipt = service.read_run(1, env["run1"], request_id=request)
                assert receipt["pending_request_id"] == str(request)
                concurrent = service.read_run(1, env["run1"], request_id=uuid4())
                assert concurrent["pending_request_id"] == str(request)
                with pytest.raises(AgentError) as busy:
                    service.generate_run(1, env["run1"], request)
                assert busy.value.code == "executor_busy"
            finally:
                release.set()
            result = running.result(timeout=5)
        assert result["clusters"][0]["anchors"][0]["view"] == "trace"
        assert service.generate_run(1, env["run1"], request)["result_hash"] == result["result_hash"]
        assert len(calls) == 1
        assert service.reports.read(1, env["run1"]) == report_before

        unknown = uuid4()
        failed = service.generate_compare(1, env["run1"], env["run2"], "version", unknown)
        assert failed["status"] == "error" and failed["reason"] == "model_timeout"
        assert service.read_compare(
            1, env["run1"], env["run2"], "version", request_id=unknown
        )["item"]["result_hash"] == failed["result_hash"]
        assert service.generate_compare(
            1, env["run1"], env["run2"], "version", uuid4()
        )["cached"]
        assert len(calls) == 2
        ledger = redis.hgetall(key)
        assert ledger[b"calls_started"] == b"2" and ledger[b"calls_unknown"] == b"1"
        assert int(ledger[b"held_upper"]) > 0
