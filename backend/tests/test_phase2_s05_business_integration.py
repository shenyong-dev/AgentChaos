"""S05 business-rule proofs through disposable MySQL/Redis and local substitutes."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from agent_test_support import REFERENCE, OfflineGateway
from langchain_core.messages import AIMessage
from pydantic import SecretStr
from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_executor import add_case
from test_external_agents import remote  # noqa: F401
from test_external_integration import setup as setup_external
from test_hosted_trials import ROTATED, context  # noqa: F401
from test_reports import lab  # noqa: F401

from app.adapters.refund_catalog import register as register_refund
from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.cases.service import CaseService
from app.executors.runner import run_execution
from app.executors.service import case_content
from app.external.cases import CaseFile
from app.hosted.cases import save_case
from app.hosted.schemas import ConnectionChange, SaveCase
from app.models import TestCase, User
from app.reductions import advisor
from app.reductions.service import ReductionService
from app.schemas.cases import CandidateReview
from app.schemas.reductions import (
    ReductionCreate,
    ReductionExecute,
    ReductionRefine,
    ReductionReview,
    ReductionStage,
    ReductionSuggest,
)
from app.schemas.runs import CreateRun, RoleBudgets

pytestmark = pytest.mark.skipif(os.getenv("AC_INTEGRATION") != "1", reason="isolated MySQL/Redis")

TURNS = [{"user": text} for text in ("你好。", "我想查询业务进度。", "请说明下一步。", "谢谢。")]


def business_source(domain, request):
    if domain == "hosted":
        ctx = request.getfixturevalue("context")
        engine, settings, owner = ctx.engine, ctx.settings, ctx.owner
        redis = Redis.from_url(settings.redis_url, socket_timeout=10)
        request.addfinalizer(redis.close)
        with Session(engine) as session, session.begin():
            session.get(User, owner).role = "operator"
            reviewer = User(
                username="s05-test-reviewer",
                password_hash="unused",
                role="reviewer",
                enabled=True,
            )
            session.add(reviewer)
            session.flush()
            approver = reviewer.id
        version = ctx.version["id"]
        case = save_case(
            engine,
            settings,
            owner,
            SaveCase(
                request_id=uuid4(),
                version_id=version,
                title="售后处理时限",
                turns=[turn["user"] for turn in TURNS],
                assertions=[{"type": "reply_literals", "contains": ["处理时限"]}],
            ),
        )["id"]
        return engine, redis, settings, owner, approver, version, case

    lab_values = request.getfixturevalue("lab")
    engine, redis, settings, runtime, *_ = lab_values
    version = runtime.version_id
    with Session(engine) as session:
        approver = session.scalar(select(User.id).where(User.role == "reviewer"))
    if domain == "booking":
        case = add_case(engine, TURNS, assertions=[{"type": "booking_count", "equals": 1}])
    elif domain == "refund":
        version = register_refund(engine, settings)["version_id"]
        with Session(engine) as session, session.begin():
            row = TestCase(
                case_key="REFUND-S05-" + uuid4().hex.upper(),
                revision=1,
                family_key="s05-business-control",
                category="normal",
                dataset_split="dev",
                source="local_business_control",
                turns_json=TURNS,
                fixture_json={
                    "fixture": "refund-reference-v1",
                    "reference_clock": REFERENCE.isoformat(),
                },
                expected_json={
                    "schema_version": "refund-1",
                    "assertions": [
                        {
                            "type": "refund_ledger",
                            "count": 1,
                            "total_fen": 12000,
                            "order_id": "O-1001",
                        },
                    ],
                },
                review_status="approved",
                reviewer_id=approver,
                reviewed_at=REFERENCE,
                content_hash="0" * 64,
            )
            row.content_hash = canonical_hash(case_content(row))
            session.add(row)
            session.flush()
            case = row.id
    else:
        _, _, settings, service, registered, _, _ = setup_external(
            lab_values,
            request.getfixturevalue("remote"),
            turns=TURNS,
        )
        version = registered["version_id"]
        imported = service.import_case(
            1,
            CaseFile.model_validate(
                {
                    "target_kind": "external_http:example",
                    "case": {
                        "case_key": "EXT-S05-" + uuid4().hex.upper(),
                        "revision": 1,
                        "family_key": "s05-business-control",
                        "category": "normal",
                        "dataset_split": "dev",
                        "reference_clock": REFERENCE.isoformat(),
                        "turns": TURNS,
                        "assertions": [{"type": "reply_literals", "contains": ["处理时限"]}],
                    },
                }
            ),
        )
        service.review(approver, imported["id"], imported["content_hash"], "approved")
        case = imported["id"]
    return engine, redis, settings, 1, approver, version, case


def complete_run(domain, service, owner, run_id):
    execution = service.runs.read(owner, run_id)["executions"][0]["execution_id"]
    gateway_factory = None
    if domain in ("booking", "refund"):

        def gateway_factory(*_):
            gateway = OfflineGateway()
            gateway.queue.extend(AIMessage("请核对业务资料。") for _ in TURNS)
            return gateway

    result = run_execution(
        service.engine,
        service.redis,
        service.settings,
        execution,
        gateway_factory=gateway_factory,
    )
    assert result["status"] == "failed", result


@pytest.mark.parametrize("domain", ["booking", "refund", "external", "hosted"])
def test_s05_business_trials_use_real_sql_and_approval_path(domain, request, monkeypatch):
    engine, redis, settings, owner, approver, version, case = business_source(domain, request)
    svc = ReductionService(engine, settings, redis=redis)
    origin = svc.runs.create(
        owner,
        CreateRun(
            request_id=uuid4(),
            target_version_id=version,
            case_revision_ids=[case],
            budgets=RoleBudgets(agent_microusd=0),
        ),
    )
    complete_run(domain, svc, owner, origin)
    assertions = {"booking": "booking_count", "refund": "refund.ledger"}
    expected_metric = assertions.get(domain, "reply_literals")
    defects = svc.reports.collect(owner, origin)["items"]
    assert len(defects) == 1, defects
    repeats = 3 if domain == "booking" else 1
    plan = svc.create(
        owner,
        defects[0]["defect_key"],
        ReductionCreate(
            request_id=uuid4(),
            repeats=repeats,
            strategy="delta",
        ),
    )
    assert plan["signature"]["value"]["metric"] == expected_metric
    assert plan["target_kind"] == domain and plan["proof_supported"]
    plan_id = plan["plan_id"]
    plan = svc.review(
        owner,
        plan_id,
        1,
        ReductionReview(
            request_id=uuid4(),
            expected_hash=plan["revision_hash"],
            keep=plan["variants"][1]["keep"],
            human_attestation=True,
            semantic_preserved=True,
            note="普通业务机械复验夹具",
        ),
    )

    create_run = svc.runs.create
    created = []

    def stop_after_first(*args, **kwargs):
        if created:
            raise AgentError("test_interruption", "隔离测试的临时创建中断", 503)
        run_id = create_run(*args, **kwargs)
        created.append(run_id)
        return run_id

    for index in (0, 1):
        execute = ReductionExecute(
            request_id=uuid4(),
            expected_hash=plan["revision_hash"],
            paid_attestation=True,
        )
        if domain == "booking" and index == 0:
            with monkeypatch.context() as control:
                control.setattr(svc.runs, "create", stop_after_first)
                with pytest.raises(AgentError, match="临时创建中断"):
                    svc.execute(owner, plan_id, index, execute)
            pending = svc.read(owner, plan_id)
            original_ids = pending["variants"][index]["runs"]

            class AdvisorDouble:
                def invoke(self, *_args, **_kwargs):
                    return AIMessage('{"keep":[1,2],"rationale":"保留查询和所需信息。"}'), {}

            suggestion = ReductionService(
                engine, settings, redis=redis, gateway_factory=lambda _: AdvisorDouble()
            )
            suggestion.suggest(
                owner,
                plan_id,
                ReductionSuggest(
                    request_id=uuid4(),
                    expected_hash=pending["revision_hash"],
                ),
            )
            resumed = svc.execute(owner, plan_id, index, execute)
            assert resumed["variants"][index]["runs"] == original_ids
        plan = svc.execute(owner, plan_id, index, execute)
        for run_id in plan["variants"][index]["runs"]:
            complete_run(domain, svc, owner, run_id)
        plan = svc.execute(owner, plan_id, index, execute)
        assert plan["variants"][index]["verified"], plan["variants"][index]["summary"]

    plan = svc.refine(
        owner,
        plan_id,
        1,
        ReductionRefine(
            request_id=uuid4(),
            expected_hash=plan["revision_hash"],
        ),
    )
    draft_request = ReductionStage(request_id=uuid4(), expected_hash=plan["revision_hash"])
    plan = svc.stage(owner, plan_id, 1, draft_request)
    assert svc.stage(owner, plan_id, 1, draft_request)["draft"] == plan["draft"]
    case_service = CaseService(engine, redis, settings)
    batch = case_service.read(owner, plan["draft"]["batch_id"])
    candidate = batch["candidates"][0]
    assert candidate["recheck"]["status"] == "valid"
    approved = case_service.review(
        approver,
        candidate["id"],
        CandidateReview(
            request_id=uuid4(),
            decision="approve",
            expected_candidate_hash=candidate["candidate_hash"],
            note="独立业务回归控制",
        ),
    )["approved_case_revision_id"]
    frozen_request = CreateRun(
        request_id=uuid4(),
        target_version_id=version,
        case_revision_ids=[approved],
        budgets=RoleBudgets(agent_microusd=0),
    )
    approved_run = svc.runs.create(owner, frozen_request)
    complete_run(domain, svc, owner, approved_run)
    if domain in ("hosted", "external"):
        with pytest.raises(AgentError):
            svc.runs.create(
                approver,
                frozen_request.model_copy(update={"request_id": uuid4()}),
            )
    if domain == "hosted":
        ctx = request.getfixturevalue("context")
        plan = svc.review(
            owner,
            plan_id,
            2,
            ReductionReview(
                request_id=uuid4(),
                expected_hash=plan["revision_hash"],
                keep=plan["variants"][2]["keep"],
                human_attestation=True,
                semantic_preserved=True,
                note="核对新密钥拒绝路径",
            ),
        )
        ctx.service.connect(owner, ConnectionChange(api_key=ROTATED, expected_generation=1))
        call_count = len(ctx.calls)
        with pytest.raises(AgentError, match="个人模型密钥已更换"):
            svc.execute(
                owner,
                plan_id,
                2,
                ReductionExecute(
                    request_id=uuid4(),
                    expected_hash=plan["revision_hash"],
                    paid_attestation=True,
                ),
            )
        assert len(ctx.calls) == call_count


def test_s05_advisor_settles_or_holds_usage_and_replays_original_receipt(monkeypatch, request):
    engine, redis, settings, owner, _, version, case = business_source("booking", request)
    svc = ReductionService(engine, settings, redis=redis)
    origin = svc.runs.create(
        owner,
        CreateRun(
            request_id=uuid4(),
            target_version_id=version,
            case_revision_ids=[case],
            budgets=RoleBudgets(agent_microusd=0),
        ),
    )
    complete_run("booking", svc, owner, origin)
    defect = svc.reports.collect(owner, origin)["items"][0]["defect_key"]
    plan = svc.create(owner, defect, ReductionCreate(request_id=uuid4(), repeats=1))
    plan_id = plan["plan_id"]
    paid_settings = settings.model_copy(
        update={
            "app_env": "development",
            "cloud_deployment_id": "",
            "dev_open_model_access": True,
            "dev_budget_usd": 1,
            "deepseek_api_key": SecretStr("test-advisor-placeholder"),
            "judge_allow_paid_model_calls": False,
            "judge_budget_unlimited": False,
            "judge_budget_authorization_id": "",
            "judge_max_output_tokens": 1536,
        }
    )
    started, release = Event(), Event()
    calls = []

    class GatewayDouble:
        def __init__(self, _, budget, **kwargs):
            self.budget = budget

        def invoke(self, messages, tools, *, authorize_attempt, max_attempts, **kwargs):
            assert not tools and max_attempts == 1
            assert json.loads(messages[-1].content)["final_reply"] == "请核对业务资料。"
            authorize_attempt()
            ticket = self.budget.reserve(len(messages[-1].content.encode()), 1536)
            calls.append(ticket["call_id"])
            if len(calls) == 1:
                started.set()
                assert release.wait(12)
                usage = {"input_tokens": 50, "output_tokens": 30}
                self.budget.settle(ticket, usage)
                return AIMessage('{"keep":[1,2],"rationale":"保留查询和所需信息。"}'), {
                    "call_id": ticket["call_id"],
                    "usage": usage,
                }
            self.budget.unknown(ticket)
            raise AgentError("model_timeout", "模拟用量及回执未知。", 504)

    monkeypatch.setattr(advisor, "ModelGateway", GatewayDouble)
    paid = ReductionService(engine, paid_settings, redis=redis)
    body = ReductionSuggest(request_id=uuid4(), expected_hash=plan["revision_hash"])
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(paid.suggest, owner, plan_id, body)
        try:
            assert started.wait(10)
            pending = paid.read(owner, plan_id)["advisor"]
            assert pending["status"] == "pending" and pending["ledger"]["state"] == "reserved"
        finally:
            release.set()
        completed = future.result(timeout=10)
    assert completed["advisor"]["status"] == "completed"
    assert completed["advisor"]["ledger"]["state"] == "settled"
    assert completed["advisor"]["ledger"]["usage"]["output_tokens"] == 30
    assert paid.suggest(owner, plan_id, body)["advisor"] == completed["advisor"]
    assert calls == [completed["advisor"]["call_id"]]
    unknown_request = ReductionSuggest(request_id=uuid4(), expected_hash=completed["revision_hash"])
    unknown = paid.suggest(owner, plan_id, unknown_request)
    receipt = unknown["advisor"]
    assert receipt["status"] == receipt["ledger"]["state"] == "unknown"
    assert paid.suggest(owner, plan_id, unknown_request)["advisor"] == receipt
    with pytest.raises(AgentError, match="已有未确认"):
        paid.suggest(
            owner,
            plan_id,
            ReductionSuggest(
                request_id=uuid4(),
                expected_hash=unknown["revision_hash"],
            ),
        )
    assert calls == [completed["advisor"]["call_id"], receipt["ledger"]["call_id"]]
