"""Regressions for S05: universal failure signature, Delta Debugging, LLM advisor, multi-domain."""

import json
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from sqlalchemy import create_engine, event
from sqlalchemy.dialects.mysql import BIGINT, LONGTEXT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.cases import evidence as cases_evidence
from app.cases import service as cases_service_mod
from app.cases.service import CaseService
from app.core.config import Settings
from app.executors.service import case_content
from app.hosted import case_source as hosted_case_source
from app.hosted import personal_case as is_hosted_personal_case
from app.hosted.cases import freeze as freeze_hosted_case
from app.models import (
    Artifact,
    AssertionResult,
    Base,
    Defect,
    Target,
    TargetVersion,
    TestCase,
    TestExecution,
    TestRun,
    TraceEvent,
    User,
)
from app.reductions import engine as red_engine
from app.reductions import service as red_service_mod
from app.reductions.service import ReductionService
from app.reports.analysis import candidate_fingerprint
from app.schemas.cases import CandidateReview
from app.schemas.reductions import (
    ReductionCreate,
    ReductionExecute,
    ReductionRefine,
    ReductionReview,
    ReductionStage,
    ReductionSuggest,
)


@compiles(BIGINT, "sqlite")
def _compile_bigint_sqlite(_element, _compiler, **_kw):
    return "INTEGER"


@compiles(LONGTEXT, "sqlite")
def _compile_longtext_sqlite(_element, _compiler, **_kw):
    return "TEXT"


class FakeRedis:
    def __init__(self):
        self.store: dict[str, str] = {}
        self.hashes: dict[str, dict[bytes, bytes]] = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, nx=False, xx=False, ex=None):
        self.store[key] = value
        return True

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))


def _settings():
    return Settings(
        app_env="development",
        deepseek_api_key=SecretStr("sk-test-fake-key"),
    )


def test_s05_signature_distinguishes_text_deviations_and_incomplete_evidence():
    execution = {
        "execution_id": "hosted-1",
        "status": "failed",
        "attempt": 1,
        "evidence_integrity": {"complete": True},
        "external_user_inputs": [],
        "case": {"dsl": {"adapter_type": "hosted_dialogue:" + "a" * 32}},
        "output": {"assistant_text": "已收到售后咨询"},
        "assertions": [
            {
                "id": 11,
                "key": "reply_literals:0",
                "metric": "reply_literals",
                "verdict": "failed",
                "evaluator_kind": "rule",
                "evaluator_version": "hosted-rule-1",
                "expected": {"type": "reply_literals", "contains": ["订单号", "处理时限"]},
                "actual": {
                    "evaluator": {"version": "hosted-rule-1"},
                    "input_hash": "bound",
                    "value": {"missing": ["订单号", "处理时限"], "forbidden_present": []},
                },
                "evidence_refs": ["snapshot:hosted-1:output"],
            }
        ],
    }
    signature = red_engine.universal_signature(execution)
    assert signature["value"]["failure_detail"]["missing"] == ["订单号", "处理时限"]
    assert red_engine.repeat_summary(signature, [execution], planned=1)["verified"]
    assert red_engine.universal_signature(execution, assertion_id=33) is None
    changed = deepcopy(execution)
    changed.update(execution_id="hosted-2", output={"assistant_text": "请提供订单号"})
    assert red_engine.universal_signature(changed) is None
    changed["assertions"][0]["actual"]["value"]["missing"] = ["处理时限"]
    assert red_engine.repeat_summary(signature, [changed], planned=1)["different_failure"] == 1

    for update in (
        {"status": "error", "error": {"code": "external_http_timeout"}},
        {"attempt": 2},
        {"evidence_integrity": {"complete": True, "errors": ["missing_snapshot"]}},
        {"assertions": [{**execution["assertions"][0], "evaluator_kind": "ai"}]},
    ):
        invalid = {**execution, **update}
        assert red_engine.repeat_summary(signature, [invalid], planned=1)["unproven"] == 1


def test_s05_advisor_context_has_hard_byte_limit_and_filters_other_executions():
    from app.reductions.advisor import build_reduction_context, encode_context

    turns = [
        {"user": "Cookie: private-cookie\nAuthorization: Basic private-header\n" + "中文" * 2000}
    ] * 50
    signature = {"assertion_id": 7, "value": {"actual_count": 0}}
    execution = {
        "execution_id": "owned",
        "attempt": 1,
        "output": {"assistant_text": '你好\napi_key="placeholder-secret"'},
        "assertions": [
            {
                "id": 7,
                "metric": "booking_count",
                "evaluator_kind": "rule",
                "evaluator_version": "v1",
                "expected": {"note": "长证据" * 4000},
            }
        ],
    }
    event = {
        "execution_id": "owned",
        "attempt": 1,
        "seq": 4,
        "type": "tool.completed",
        "payload": {"tool": "find_slots", "arguments": {"password": "private-argument"}},
    }
    context = build_reduction_context(
        {"turns": turns},
        execution,
        signature,
        settings=_settings(),
        events=[
            {"event": {**event, "execution_id": "unrelated", "seq": 99}},
            {"event": event},
        ],
    )
    wire = encode_context(context)
    assert len(wire.encode()) <= 16_000
    assert [item["index"] for item in context["turns"]] == list(range(50))
    assert "你好" in context["final_reply"]
    assert context["key_trace_events"] == [
        {"seq": 4, "type": "tool.completed", "tool": "find_slots"}
    ]
    for secret in ("private-cookie", "private-header", "private-argument", "placeholder-secret"):
        assert secret not in wire


def test_s05_delta_proposals_and_iterative_dd_next_splits():
    turns = [{"user": f"第{i + 1}轮对话内容"} for i in range(6)]
    initial = red_engine.delta_proposals(turns, max_candidates=4)
    assert len(initial) == 4
    # First two are binary halves
    assert initial[0]["keep"] == [3, 4, 5]
    assert initial[0]["strategy"] == "dd_second_half"
    assert initial[1]["keep"] == [0, 1, 2]
    assert initial[1]["strategy"] == "dd_first_half"
    for item in initial:
        assert item["turns"] == [turns[i] for i in item["keep"]]

    # Iterative refinement from verified [3, 4, 5] shrinks down cleanly without duplicates
    tried = [[0, 1, 2, 3, 4, 5]] + [p["keep"] for p in initial]
    refined = red_engine.dd_next_splits(turns, [3, 4, 5], tried, max_splits=2)
    assert [r["keep"] for r in refined] == [[4, 5], [3]]
    assert all(r["turns"] == [turns[i] for i in r["keep"]] for r in refined)
    # 1-turn subset cannot be refined further
    assert red_engine.dd_next_splits(turns, [3], tried, max_splits=2) == []


def _seed_hosted_defect_sqlite():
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
        ],
    )
    now = datetime.now(UTC)
    hosted_kind = "hosted_dialogue:" + "a" * 32
    origin_run_uuid = str(uuid4())
    origin_exec_uuid = str(uuid4())

    turns = [
        {"user": "你好，先打个招呼"},
        {"user": "我想查询售后进度"},
        {"user": "请告诉我查进度需要哪些信息"},
        {"user": "谢谢"},
    ]
    fixture_json = {
        "fixture": "hosted-dialogue-v1",
        "adapter_type": hosted_kind,
        "title": "自建客服查询所需信息",
        "reference_clock": "2026-12-10T04:00:00+00:00",
    }
    expected_json = {
        "schema_version": "hosted-dialogue-1",
        "assertions": [{"type": "reply_literals", "contains": ["订单号"], "excludes": []}],
    }
    hosted_manifest_target = {
        "adapter_type": hosted_kind,
        "retrieval": {"mode": "not_applicable", "documents": []},
        "hosted": {"model_requested": "deepseek-chat"},
    }
    run_manifest = {
        "target_version_id": 100,
        "adapter_type": hosted_kind,
        "target": hosted_manifest_target,
        "limits": {"concurrency": 1, "max_steps": 12, "max_tokens": 4000},
        "fault_profile": None,
        "roles": {},
        "pricing": {},
        "evaluation": {"version": "hosted-eval-1"},
        "trace_schema": "v1",
        "relation_comparator": None,
        "cases": [{"content": {"dataset_split": "dev"}}],
        "credential_generation": 4,
    }
    budget_json = {
        "agent_microusd": 0,
        "case_generator_microusd": 0,
        "judge_microusd": 0,
        "authorization_id": "hosted-personal",
        "authorization_unlimited": False,
    }

    with Session(engine) as db:
        db.add_all(
            [
                User(
                    id=1, username="demo_operator", password_hash="x", role="operator", enabled=True
                ),
                User(
                    id=2, username="demo_reviewer", password_hash="x", role="reviewer", enabled=True
                ),
            ]
        )
        db.add(
            Target(
                id=10,
                name="自建客服助手",
                adapter_type=hosted_kind,
                description="仅处理售后咨询",
                capabilities_json={},
                owner_id=1,
            )
        )
        db.add(
            TargetVersion(
                id=100,
                target_id=10,
                version_no=1,
                model_config_json={"hosted": hosted_manifest_target},
                prompt_hash="a" * 64,
                graph_revision="rev1",
                kb_manifest_json={},
                tool_revision="t1",
                adapter_revision="a1",
                config_hash=canonical_hash(hosted_manifest_target),
            )
        )
        origin_case = TestCase(
            id=50,
            case_key="HA-ORDER-4T",
            revision=1,
            family_key="HA-ORDER-4T",
            category="normal",
            dataset_split="dev",
            source=hosted_case_source(hosted_kind, 1),
            review_status="approved",
            reviewer_id=2,
            reviewed_at=now,
            turns_json=turns,
            fixture_json=fixture_json,
            expected_json=expected_json,
            content_hash="a" * 64,
            created_at=now,
        )
        origin_case.content_hash = canonical_hash(case_content(origin_case))
        db.add(origin_case)
        db.flush()

        run_row = TestRun(
            id=200,
            run_uuid=origin_run_uuid,
            created_by=1,
            target_version_id=100,
            status="completed",
            manifest_json=run_manifest,
            manifest_hash=canonical_hash(run_manifest),
            budget_json=budget_json,
            summary_json={},
            created_at=now,
        )
        db.add(run_row)
        db.flush()

        exec_row = TestExecution(
            id=300,
            execution_uuid=origin_exec_uuid,
            run_id=200,
            case_revision_id=50,
            repeat_no=1,
            seed=42,
            status="failed",
            scope_id="scope:" + origin_exec_uuid,
            session_id="sess:" + origin_exec_uuid,
            input_snapshot_json={},
            timing_json={},
            usage_json={},
            attempt_history_json=[],
            created_at=now,
        )
        db.add(exec_row)
        db.flush()

        fake_report = {
            "target": {"target_id": 10},
            "run": {"run_id": origin_run_uuid, "manifest": run_manifest, "budget": budget_json},
            "executions": [
                {
                    "execution_id": origin_exec_uuid,
                    "case_hash": origin_case.content_hash,
                    "status": "failed",
                    "attempt": 1,
                    "seed": 42,
                    "gateway_mode": "hosted_byok",
                    "evidence_integrity": {"complete": True},
                    "external_user_inputs": [],
                    "output": {"assistant_text": "请描述售后问题"},
                    "case": {
                        "content": case_content(origin_case),
                        "dsl": {"adapter_type": hosted_kind},
                    },
                    "assertions": [
                        {
                            "id": 77,
                            "key": "reply_literals:0",
                            "metric": "reply_literals",
                            "verdict": "failed",
                            "evaluator_kind": "rule",
                            "evaluator_version": "hosted-rule-1",
                            "expected": expected_json["assertions"][0],
                            "actual": {
                                "evaluator": {"version": "hosted-rule-1"},
                                "input_hash": "bound",
                                "value": {"missing": ["订单号"], "forbidden_present": []},
                            },
                            "evidence_refs": ["snapshot:output"],
                        }
                    ],
                }
            ],
        }
        fp = candidate_fingerprint(
            fake_report, fake_report["executions"][0], fake_report["executions"][0]["assertions"][0]
        )
        db.add(
            Defect(
                id=400,
                defect_key="ACD-HOSTED-ORDER",
                target_id=10,
                first_execution_id=300,
                category="rule_violation",
                severity="high",
                status="open",
                fingerprint=fp,
                evidence_refs_json=["assertion:77"],
                suspected_cause="回复遗漏订单号要求",
            )
        )
        db.commit()

    return {
        "engine": engine,
        "hosted_kind": hosted_kind,
        "origin_run_uuid": origin_run_uuid,
        "origin_exec_uuid": origin_exec_uuid,
        "fake_report": fake_report,
        "run_manifest": run_manifest,
        "budget_json": budget_json,
    }


def test_s05_end_to_end_hosted_delta_llm_refine_stage_and_approval(monkeypatch, tmp_path):
    env = _seed_hosted_defect_sqlite()
    settings = _settings()
    redis = FakeRedis()

    monkeypatch.setattr(red_service_mod, "ROOT", tmp_path / "reductions")
    monkeypatch.setattr(red_service_mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(cases_evidence, "ROOT", tmp_path / "cases")

    @contextmanager
    def _noop_advisory(engine, *_args, **_kwargs):
        with engine.connect() as conn:
            yield conn

    monkeypatch.setattr(red_service_mod, "advisory", _noop_advisory)
    monkeypatch.setattr(cases_service_mod, "advisory", _noop_advisory)

    seen_advisor_payloads = []

    class FakeAdvisorGateway:
        def invoke(self, messages, tools, **kwargs):
            seen_advisor_payloads.append(json.loads(messages[-1].content))
            return AIMessage(
                json.dumps(
                    {
                        "keep": [1, 2],
                        "rationale": "保留售后咨询和所需信息两轮。首尾问候不涉及业务条件。",
                        "suspected_trigger_turn": 2,
                        "dropped_turn_reasons": [
                            {"turn_index": 0, "reason": "开场寒暄与失败无关"},
                            {"turn_index": 3, "reason": "结尾致谢不影响触发"},
                        ],
                    },
                    ensure_ascii=False,
                )
            ), {"call_id": str(uuid4()), "status": "completed", "usage": {"input_tokens": 110}}

    svc = ReductionService(
        env["engine"],
        settings,
        redis=redis,
        gateway_factory=lambda _pid: FakeAdvisorGateway(),
    )

    # Stub run & report plumbing for deterministic offline SQLite verification
    trial_reports: dict[str, dict] = {env["origin_run_uuid"]: env["fake_report"]}
    monkeypatch.setattr(svc.runs, "configuration_matches", lambda *_a, **_k: True)

    def _fake_create_run(owner, values, *, workflow=None, expected_credential_generation=None):
        assert expected_credential_generation == 4
        rid = str(values.request_id)
        with Session(env["engine"]) as s, s.begin():
            existing = s.query(TestRun).filter_by(run_uuid=rid).first()
            if existing:
                return rid
            case_row = s.get(TestCase, values.case_revision_ids[0])
            run_row = TestRun(
                run_uuid=rid,
                created_by=owner,
                target_version_id=values.target_version_id,
                status="completed",
                manifest_json=env["run_manifest"],
                manifest_hash=canonical_hash(env["run_manifest"]),
                budget_json=env["budget_json"],
                summary_json={},
            )
            s.add(run_row)
            s.flush()
            ex_uuid = str(uuid4())
            s.add(
                TestExecution(
                    execution_uuid=ex_uuid,
                    run_id=run_row.id,
                    case_revision_id=case_row.id,
                    repeat_no=1,
                    seed=42,
                    status="failed",
                    scope_id="scope:" + ex_uuid,
                    session_id="sess:" + ex_uuid,
                    input_snapshot_json={},
                    timing_json={},
                    usage_json={},
                    attempt_history_json=[],
                )
            )
            rep = deepcopy(env["fake_report"])
            rep["run"]["run_id"] = rid
            rep["executions"][0]["execution_id"] = ex_uuid
            rep["executions"][0]["case"]["content"] = case_content(case_row)
            trial_reports[rid] = rep
        return rid

    monkeypatch.setattr(svc.runs, "create", _fake_create_run)
    monkeypatch.setattr(
        red_service_mod.RunService,
        "read",
        lambda _self, _o, rid: {"run_id": rid, "status": "completed"},
    )
    monkeypatch.setattr(
        red_service_mod.ReportService,
        "read",
        lambda _self, _o, rid, **kwargs: deepcopy(trial_reports[rid]),
    )
    monkeypatch.setattr(
        red_service_mod.ReportService,
        "_snapshot",
        lambda _self, _s, _o, rid, **kwargs: (None, deepcopy(trial_reports[rid]), []),
    )

    # 1. Create plan on hosted defect with Delta Debugging + 1-repeat fast mode
    plan = svc.create(
        1,
        "ACD-HOSTED-ORDER",
        ReductionCreate(request_id=uuid4(), strategy="delta", repeats=1),
    )
    assert plan["target_kind"] == "hosted"
    assert plan["planned_repeats"] == 1
    assert plan["strategy"] == "delta"
    assert plan["variants"][1]["strategy"] == "dd_second_half"
    assert plan["variants"][1]["keep"] == [2, 3]
    variant_count = len(plan["variants"])

    # 1b. Keeping the whole conversation leaves the deterministic variants intact.
    bad_svc = ReductionService(
        env["engine"],
        settings,
        redis=redis,
        gateway_factory=lambda _pid: type(
            "BadGW",
            (),
            {
                "invoke": lambda self, *a, **kw: (
                    AIMessage(json.dumps({"keep": [0, 1, 2, 3], "rationale": "全保留"})),
                    {"call_id": str(uuid4())},
                )
            },
        )(),
    )
    invalid = ReductionSuggest(request_id=uuid4(), expected_hash=plan["revision_hash"])
    plan = bad_svc.suggest(1, plan["plan_id"], invalid)
    assert plan["advisor"]["status"] == "failed"
    assert plan["advisor"]["error_code"] == "reduction_advisor_no_shorter"
    assert len(plan["variants"]) == variant_count
    assert bad_svc.suggest(1, plan["plan_id"], invalid) == plan

    # 2. Explicitly call LLM trace advisor -> enriches matching [1, 2] candidate with AI rationale
    suggest_req = ReductionSuggest(request_id=uuid4(), expected_hash=plan["revision_hash"])
    plan = svc.suggest(1, plan["plan_id"], suggest_req)
    assert seen_advisor_payloads[0]["final_reply"] == "请描述售后问题"
    # Idempotent replay returns exact same plan without a 2nd LLM call
    assert svc.suggest(1, plan["plan_id"], suggest_req)["revision_hash"] == plan["revision_hash"]
    assert len(seen_advisor_payloads) == 1

    ai_idx = next(i for i, v in enumerate(plan["variants"]) if v.get("ai_rationale"))
    assert plan["variants"][ai_idx]["keep"] == [1, 2]
    assert plan["variants"][ai_idx]["suspected_trigger_turn"] == 2

    with pytest.raises(AgentError, match="已有相同保留轮次"):
        svc.review(
            1,
            plan["plan_id"],
            1,
            ReductionReview(
                request_id=uuid4(),
                expected_hash=plan["revision_hash"],
                keep=[1, 2],
                semantic_preserved=True,
                human_attestation=True,
                note="相同候选",
            ),
        )

    # 3. Review & fast 1-repeat execute baseline + AI-selected [1, 2] variant
    plan = svc.review(
        1,
        plan["plan_id"],
        ai_idx,
        ReductionReview(
            request_id=uuid4(),
            expected_hash=plan["revision_hash"],
            keep=[1, 2],
            semantic_preserved=True,
            human_attestation=True,
            note="保留售后咨询和查询条件两轮，语义完整。",
        ),
    )
    for idx in (0, ai_idx):
        plan = svc.execute(
            1,
            plan["plan_id"],
            idx,
            ReductionExecute(
                request_id=uuid4(),
                expected_hash=plan["revision_hash"],
                paid_attestation=True,
            ),
        )
    assert plan["variants"][0]["verified"] is True
    assert plan["variants"][ai_idx]["verified"] is True
    assert plan["variants"][ai_idx]["can_refine"] is True

    # 4. Iterative Delta Debugging refine on verified [1, 2] appends [2] and [1]
    before_count = len(plan["variants"])
    plan = svc.refine(
        1,
        plan["plan_id"],
        ai_idx,
        ReductionRefine(request_id=uuid4(), expected_hash=plan["revision_hash"]),
    )
    assert len(plan["variants"]) == before_count + 2
    assert {tuple(v["keep"]) for v in plan["variants"][before_count:]} == {(2,), (1,)}
    with pytest.raises(AgentError, match="父项保留"):
        svc.review(
            1,
            plan["plan_id"],
            before_count,
            ReductionReview(
                request_id=uuid4(),
                expected_hash=plan["revision_hash"],
                keep=[0, 1],
                semantic_preserved=True,
                human_attestation=True,
                note="尝试加回首轮",
            ),
        )

    # 5. Stage verified hosted reduction draft -> reviewer approves -> owner-scoped runnable case!
    plan = svc.stage(
        1,
        plan["plan_id"],
        ai_idx,
        ReductionStage(request_id=uuid4(), expected_hash=plan["revision_hash"]),
    )
    assert plan["draft"] is not None

    case_svc = CaseService(env["engine"], redis, settings)
    batch = case_svc.read(1, plan["draft"]["batch_id"])
    assert batch["mode"] == "verified_reduction"
    assert batch["target"] == "hosted"
    cand = batch["candidates"][0]
    assert cand["recheck"]["status"] == "valid"

    decision = case_svc.review(
        2,
        cand["id"],
        CandidateReview(
            request_id=uuid4(),
            decision="approve",
            note="自建 Agent 最小复现用例审核通过",
            expected_candidate_hash=cand["candidate_hash"],
        ),
    )
    with Session(env["engine"]) as s:
        approved_row = s.get(TestCase, decision["approved_case_revision_id"])
        assert approved_row.review_status == "approved"
        assert approved_row.source == hosted_case_source(env["hosted_kind"], 1)
        assert is_hosted_personal_case(approved_row, 1)
        assert not is_hosted_personal_case(approved_row, 2)
        frozen = freeze_hosted_case(approved_row, case_content(approved_row))
        assert len(frozen["dsl"]["turns"]) == 2
