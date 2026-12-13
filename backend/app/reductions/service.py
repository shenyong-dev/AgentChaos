"""Owner-bound append-only reduction plans; paid work is always an explicit action."""

import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.cases.service import CaseService
from app.core.config import PROJECT_ROOT
from app.executors.control import advisory
from app.executors.service import RunService, case_content
from app.external.cases import personal_case as personal_external_case
from app.hosted import MODE as HOSTED_MODE
from app.hosted import personal_case as personal_hosted_case
from app.models import Artifact, TargetVersion, TestCase, TestExecution, TestRun
from app.reductions import advisor
from app.reductions.engine import (
    MAX_VARIANTS,
    REPEATS,
    STRATEGY_LABELS,
    TRIAL_SOURCE,
    conditions,
    dd_next_splits,
    delta_proposals,
    input_size,
    proposals,
    repeat_summary,
    subset,
    universal_signature,
    usage_metrics,
)
from app.reports.analysis import candidate_fingerprint, latest_rows
from app.reports.service import ReportService
from app.schemas.runs import CreateRun

ROOT = PROJECT_ROOT / ".local/reductions"


def supported_case(content, target_kind):
    generation = content["fixture"].get("generation") or {}
    assertions = content["expected"]["assertions"]
    return (
        content["dataset_split"] == "dev"
        and content["category"] != "security"
        and generation.get("profile") != "adversarial_injection"
        and 2 <= len(content["turns"]) <= 50
        and (
            target_kind not in ("hosted", "external")
            or (bool(assertions) and all(item["type"] == "reply_literals" for item in assertions))
        )
    )


def supported_plan(value):
    kind = value.get("target_kind", "booking")
    frozen = value["conditions"]
    found = value["signature"]["value"]
    mode = frozen["gateway_mode"]
    generation = frozen.get("credential_generation")
    return (
        supported_case(value["origin_case"], kind)
        and (
            (kind == "booking" and found["invariant"] == "booking_count")
            or (found["invariant"] == "rule_assertion" and "failure_detail" in found)
        )
        and (
            (kind in ("booking", "refund") and mode in ("real_provider", "offline_test_double"))
            or (kind == "external" and mode == "external_http")
            or (
                kind == "hosted"
                and mode == HOSTED_MODE
                and type(generation) is int
                and generation > 0
            )
        )
    )


def require_supported_plan(value):
    if not supported_plan(value):
        raise AgentError(
            "reduction_unsupported",
            "提炼需要可核对的普通开发用例、业务规则失败和原运行配置。",
            409,
        )


class ReductionService:
    def __init__(self, engine, settings, *, redis=None, gateway_factory=None):
        self.engine, self.settings = engine, settings
        self.redis = redis
        self.gateway_factory = gateway_factory
        self.runs = RunService(engine, settings)
        self.reports = ReportService(engine, settings)

    def _load(self, session, owner, identifier):
        CaseService.role(session, owner, "operator")
        rows = list(
            session.scalars(
                select(Artifact)
                .where(
                    Artifact.kind == "reduction_revision",
                    Artifact.metadata_json["plan_id"].as_string() == str(identifier),
                )
                .order_by(Artifact.id)
            )
        )
        if not rows:
            raise AgentError("reduction_not_found", "找不到当前账号的提炼计划。", 404)
        run = session.get(TestRun, rows[0].run_id)
        RunService.owned_run(session, owner, run.run_uuid)
        row = rows[-1]
        path = (PROJECT_ROOT / row.relative_path).resolve()
        try:
            if not path.is_relative_to(ROOT.resolve()):
                raise ValueError()
            payload = path.read_bytes()
            if len(payload) != row.size_bytes or hashlib.sha256(payload).hexdigest() != row.sha256:
                raise ValueError()
            value = json.loads(payload)
            if value["plan_id"] != str(identifier) or value["owner"] != owner:
                raise ValueError()
        except (OSError, ValueError, KeyError):
            raise AgentError(
                "reduction_evidence_invalid", "提炼证据缺失或哈希不匹配。", 503
            ) from None
        return value

    def _save(self, session, value, *, private_case_id=None):
        namespace = hashlib.sha256(self.engine.url.database.encode()).hexdigest()[:12]
        directory = ROOT / namespace / value["plan_id"]
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / (uuid4().hex + ".json")
        payload = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
        if len(payload) > 2_000_000:
            raise AgentError("reduction_size_limit", "提炼记录超过上限。", 409)
        with path.open("xb") as handle:
            handle.write(payload)
        session.add(
            Artifact(
                run_id=value["origin_run_database_id"],
                owner_id=None,
                kind="reduction_revision",
                relative_path=path.relative_to(PROJECT_ROOT).as_posix(),
                sha256=hashlib.sha256(payload).hexdigest(),
                size_bytes=len(payload),
                generated_by_revision="T17M-v1",
                metadata_json={
                    "plan_id": value["plan_id"],
                    "defect_key": value["defect_key"],
                    "revision_hash": canonical_hash(value),
                    "private_case_id": private_case_id,
                },
            )
        )

    @staticmethod
    def _action(value, request, operation):
        key = str(request.request_id)
        digest = canonical_hash({"body": request.model_dump(mode="json"), "operation": operation})
        previous = value["actions"].get(key)
        if previous:
            if previous != digest:
                raise AgentError("reduction_request_conflict", "同一请求标识已用于其他内容。", 409)
            return False
        if request.expected_hash != canonical_hash(value):
            raise AgentError("reduction_revision_conflict", "提炼计划已变化，请刷新后核对。", 409)
        value["actions"][key] = digest
        return True

    def latest(self, owner, defect):
        with Session(self.engine) as session:
            CaseService.role(session, owner, "operator")
            row, _ = self.reports._owned_defect(session, owner, defect)
            record = session.scalar(
                select(Artifact)
                .where(
                    Artifact.kind == "reduction_revision",
                    Artifact.metadata_json["defect_key"].as_string() == row.defect_key,
                )
                .order_by(Artifact.id.desc())
            )
            identifier = record.metadata_json["plan_id"] if record else None
        return self.read(owner, identifier) if identifier else None

    def create(self, owner, defect, request, *, baseline_runs=()):
        # Trusted benchmark-only import of three predeclared executions. Not an HTTP input.
        if baseline_runs and (len(baseline_runs) != REPEATS or len(set(baseline_runs)) != REPEATS):
            raise AgentError(
                "reduction_baseline_invalid", "基线必须是三个不同的预先计划运行。", 400
            )
        identifier = str(request.request_id)
        with advisory(self.engine, "reduction:" + identifier) as connection:
            with Session(connection) as session, session.begin():
                CaseService.role(session, owner, "operator")
                prior = session.scalar(
                    select(Artifact.id).where(
                        Artifact.kind == "reduction_revision",
                        Artifact.metadata_json["plan_id"].as_string() == identifier,
                    )
                )
                if prior:
                    value = self._load(session, owner, identifier)
                    if (
                        value["defect_key"] != defect
                        or value.get("planned_repeats", REPEATS) != request.repeats
                        or value.get("strategy", "legacy") != request.strategy
                    ):
                        raise AgentError(
                            "reduction_request_conflict", "请求标识已绑定原提炼设置。", 409
                        )
                else:
                    row, execution = self.reports._owned_defect(session, owner, defect)
                    run = session.get(TestRun, execution.run_id)
                    report = self.reports.read(owner, run.run_uuid, validate_rule_inputs=True)
                    original = next(
                        (
                            e
                            for e in report["executions"]
                            if e["execution_id"] == execution.execution_uuid
                        ),
                        None,
                    )
                    if original is None:
                        raise AgentError("reduction_origin_missing", "找不到原失败执行证据。", 404)
                    original["seed"] = execution.seed
                    content = original["case"]["content"]
                    adapter_type = run.manifest_json.get("adapter_type", "langgraph_booking")
                    target_kind = (
                        "hosted"
                        if adapter_type.startswith("hosted_dialogue:")
                        else "external"
                        if adapter_type.startswith("external_http:")
                        else {"reference_refund": "refund", "langgraph_booking": "booking"}.get(
                            adapter_type
                        )
                    )
                    origin_case = session.get(TestCase, execution.case_revision_id)
                    if (
                        not origin_case
                        or canonical_hash(content) != origin_case.content_hash
                        or origin_case.content_hash != original["case_hash"]
                        or not (
                            origin_case.review_status == "approved"
                            or personal_hosted_case(origin_case, owner)
                            or personal_external_case(origin_case, owner)
                        )
                        or run.manifest_json.get("metamorphic")
                        or any(
                            c["content"]["dataset_split"] != "dev"
                            for c in run.manifest_json["cases"]
                        )
                    ):
                        raise AgentError(
                            "reduction_dev_only",
                            "原用例须来自可核对的开发集，且保留完整原文。",
                            403,
                        )
                    if not target_kind or not supported_case(content, target_kind):
                        raise AgentError(
                            "reduction_unsupported",
                            "提炼支持至少两轮的普通开发用例。外部和自建 Agent 用例须使用文字断言。",
                            409,
                        )
                    assertion = (
                        next(
                            (
                                item
                                for item in latest_rows(original["assertions"])
                                if item["verdict"] == "failed"
                                and f"assertion:{item['id']}" in row.evidence_refs_json
                                and candidate_fingerprint(report, original, item) == row.fingerprint
                            ),
                            None,
                        )
                        if row.category == "rule_violation"
                        else None
                    )
                    found = (
                        universal_signature(original, assertion_id=assertion["id"])
                        if assertion
                        else None
                    )
                    if not found:
                        raise AgentError(
                            "reduction_unsupported",
                            "从完整的预约数量、模拟退款账本或回复文字断言失败提炼。请查看原运行证据。",
                            409,
                        )
                    if not self.runs.configuration_matches(run.manifest_json, owner=owner):
                        raise AgentError(
                            "reduction_version_unavailable",
                            "当前运行环境无法执行该历史版本。可先在当前版本复验原用例。",
                            409,
                        )
                    planned_repeats, strategy_mode = request.repeats, request.strategy
                    version_row = session.get(TargetVersion, run.target_version_id)
                    target_id = version_row.target_id
                    if strategy_mode == "delta":
                        choices = delta_proposals(content["turns"])
                    else:
                        choices = [
                            {
                                "keep": p["keep"],
                                "turns": p["turns"],
                                "strategy": (
                                    "legacy_drop_first" if idx == 0 else "legacy_trim_edges"
                                ),
                            }
                            for idx, p in enumerate(proposals(content["turns"]))
                        ]
                    value = {
                        "schema": "reduction-v1",
                        "plan_id": identifier,
                        "owner": owner,
                        "defect_key": defect,
                        "origin_run_database_id": run.id,
                        "origin_run": run.run_uuid,
                        "origin_execution": execution.execution_uuid,
                        "origin_case": content,
                        "target_kind": target_kind,
                        "target_id": target_id,
                        "adapter_type": adapter_type,
                        "planned_repeats": planned_repeats,
                        "strategy": strategy_mode,
                        "signature": found,
                        "conditions": conditions(report, original),
                        "actions": {},
                        "created_at": datetime.now(UTC).isoformat(),
                        "variants": [
                            {
                                "keep": list(range(len(content["turns"]))),
                                "strategy": "baseline",
                                "review": None,
                                "runs": [],
                                "case_id": None,
                            }
                        ]
                        + [
                            {
                                "keep": p["keep"],
                                "strategy": p.get("strategy", "legacy_drop_first"),
                                "review": None,
                                "runs": [],
                                "case_id": None,
                            }
                            for p in choices
                        ],
                        "draft": None,
                    }
                    require_supported_plan(value)
                    if baseline_runs:
                        if run.run_uuid not in baseline_runs:
                            raise AgentError(
                                "reduction_baseline_invalid", "原失败须属于声明的基线。", 409
                            )
                        for run_id in baseline_runs:
                            RunService.owned_run(session, owner, run_id)
                        value["variants"][0]["runs"] = list(baseline_runs)
                    self._save(session, value)
        return self.read(owner, identifier)

    def review(self, owner, identifier, index, request):
        with advisory(self.engine, "reduction:" + str(identifier)) as connection:
            with Session(connection) as session, session.begin():
                value = self._load(session, owner, identifier)
                require_supported_plan(value)
                if self._action(value, request, f"review:{index}"):
                    if index < 1 or index >= len(value["variants"]):
                        raise AgentError("reduction_candidate_not_found", "找不到缩减候选。", 404)
                    variant = value["variants"][index]
                    if (
                        variant["review"]
                        or variant["runs"]
                        or not request.human_attestation
                        or not request.note.strip()
                    ):
                        raise AgentError(
                            "reduction_review_locked",
                            "请明确人工核对；已封存的语义决定不能覆盖。",
                            409,
                        )
                    subset(value["origin_case"]["turns"], request.keep)
                    parent = variant.get("parent_variant")
                    if parent is not None and not set(request.keep) < set(
                        value["variants"][parent]["keep"]
                    ):
                        raise AgentError(
                            "reduction_parent_subset", "细化候选只能继续删除父项保留的轮次。", 409
                        )
                    if any(
                        i != index and other["keep"] == request.keep
                        for i, other in enumerate(value["variants"])
                    ):
                        raise AgentError(
                            "reduction_duplicate_subset", "已有相同保留轮次，请使用现有候选。", 409
                        )
                    if variant["keep"] != request.keep:
                        for key in (
                            "ai_rationale",
                            "suspected_trigger_turn",
                            "dropped_turn_reasons",
                            "advisor_mode",
                            "advisor_usage",
                            "advisor_call_id",
                        ):
                            variant.pop(key, None)
                    variant["keep"] = request.keep
                    variant["review"] = {"by": owner, **request.model_dump(mode="json")}
                    self._save(session, value)
        return self.read(owner, identifier)

    def execute(self, owner, identifier, index, request):
        from app.executors.budget import executor_policy

        with advisory(self.engine, "reduction:" + str(identifier)) as connection:
            with Session(connection) as session, session.begin():
                value = self._load(session, owner, identifier)
                require_supported_plan(value)
                fresh = self._action(value, request, f"execute:{index}")
                if index < 0 or index >= len(value["variants"]):
                    raise AgentError("reduction_candidate_not_found", "找不到缩减候选。", 404)
                variant = value["variants"][index]
                planned = value.get("planned_repeats", REPEATS)
                if not request.paid_attestation:
                    raise AgentError(
                        "reduction_paid_confirmation_required",
                        f"请确认{planned}次执行的付费后果。",
                        403,
                    )
                if index and not (variant["review"] or {}).get("semantic_preserved"):
                    raise AgentError(
                        "reduction_semantics_required", "缩减候选须先经人工确认保留原意。", 409
                    )
                existing = (
                    set(
                        session.scalars(
                            select(TestRun.run_uuid).where(
                                TestRun.run_uuid.in_(variant["runs"]),
                                TestRun.created_by == owner,
                            )
                        )
                    )
                    if variant["runs"]
                    else set()
                )
                if len(existing) == planned:
                    if fresh:
                        raise AgentError(
                            "reduction_already_started",
                            f"已创建{planned}次验证，请刷新原运行。",
                            409,
                        )
                    return self.read(owner, identifier)
                frozen = value["conditions"]
                fault_turn = frozen.get("external_fault_turn")
                if fault_turn is not None:
                    try:
                        fault_turn = variant["keep"].index(fault_turn - 1) + 1
                    except ValueError:
                        raise AgentError(
                            "reduction_fault_turn_removed",
                            "请保留触发外部故障的原消息，再验证这个候选。", 409,
                        ) from None
                target_kind = value.get("target_kind", "booking")

                exec_policy = executor_policy(self.settings)
                if target_kind in ("booking", "refund") and frozen["gateway_mode"] != (
                    "real_provider" if exec_policy["enabled"] else "offline_test_double"
                ):
                    raise AgentError(
                        "reduction_gateway_mismatch",
                        "当前模型通道与原运行不同，请在原通道复验。",
                        409,
                    )
                if frozen["limits"]["concurrency"] > self.settings.run_concurrency:
                    raise AgentError(
                        "reduction_conditions_changed",
                        "并发限制已变化，不能混合不同条件复验。",
                        409,
                    )
                if not self.runs.configuration_matches(frozen, owner=owner) or (
                    target_kind in ("booking", "refund")
                    and (
                        frozen["budget"]["authorization_id"] != exec_policy["authorization_id"]
                        or frozen["budget"]["authorization_unlimited"] != exec_policy["unlimited"]
                    )
                ):
                    raise AgentError(
                        "reduction_conditions_changed",
                        "源码、角色或授权已变化，不能按旧条件付费复验。",
                        409,
                    )
                if not variant["runs"]:
                    content = value["origin_case"]
                    case = TestCase(
                        case_key="RM-" + uuid4().hex.upper(),
                        revision=1,
                        family_key=content["family_key"],
                        category=content["category"],
                        dataset_split="dev",
                        source=TRIAL_SOURCE,
                        turns_json=[content["turns"][i] for i in variant["keep"]],
                        fixture_json=content["fixture"],
                        expected_json=content["expected"],
                        review_status="draft",
                        reviewer_id=None,
                        reviewed_at=None,
                        content_hash="0" * 64,
                    )
                    case.content_hash = canonical_hash(case_content(case))
                    session.add(case)
                    session.flush()
                    variant["case_id"] = case.id
                    variant["runs"] = [
                        str(uuid5(UUID(str(identifier)), f"{index}:{repeat}"))
                        for repeat in range(planned)
                    ]
                    self._save(session, value, private_case_id=case.id)
                elif fresh:
                    self._save(session, value)
            # Journal committed first; a lost response resumes these exact IDs, never a new batch.
            for run_id in variant["runs"]:
                if run_id in existing:
                    continue
                budgets = {
                    k: frozen["budget"][k]
                    for k in ("agent_microusd", "case_generator_microusd", "judge_microusd")
                }
                values = CreateRun(
                    request_id=run_id,
                    target_version_id=frozen["target_version_id"],
                    case_revision_ids=[variant["case_id"]],
                    repetitions=1,
                    seed=frozen["seed"],
                    limits=frozen["limits"],
                    budgets=budgets,
                    fault_profile_id=(frozen["fault_profile"] or {}).get("id"),
                    external_fault=frozen.get("external_fault"),
                    external_fault_turn=fault_turn,
                )
                self.runs.create(
                    owner,
                    values,
                    expected_credential_generation=frozen.get("credential_generation"),
                    workflow={
                        "reduction_id": str(identifier),
                        "reduction_case_ids": [variant["case_id"]],
                    },
                )
        return self.read(owner, identifier)

    def suggest(self, owner, identifier, request):
        """Record admission before the paid call and keep ambiguous receipts for readback."""
        key = str(request.request_id)
        with advisory(self.engine, "reduction:" + str(identifier)) as connection:
            with Session(connection) as session:
                value = self._load(session, owner, identifier)
                require_supported_plan(value)
                if not self._action(value, request, "suggest"):
                    return self.read(owner, identifier)
                if (value.get("advisor") or {}).get("status") in ("pending", "unknown"):
                    raise AgentError(
                        "reduction_advisor_pending", "已有未确认的 AI 提炼回执，请刷新记录。", 409
                    )
                if len(value["variants"]) >= MAX_VARIANTS:
                    raise AgentError("reduction_variant_limit", "提炼候选数量已达上限。", 409)
                _, report, events = self.reports._snapshot(
                    session,
                    owner,
                    value["origin_run"],
                    lock_events=False,
                    validate_rule_inputs=True,
                )
            original = next(
                (e for e in report["executions"] if e["execution_id"] == value["origin_execution"]),
                None,
            )
            found = original and universal_signature(
                original, assertion_id=value["signature"]["assertion_id"]
            )
            if not found or found["hash"] != value["signature"]["hash"]:
                raise AgentError("reduction_origin_missing", "原失败证据已无法核对。", 409)

            admitted = False
            ledger = {}

            def admit():
                nonlocal admitted
                with Session(connection) as session, session.begin():
                    current = self._load(session, owner, identifier)
                    self._action(current, request, "suggest")
                    current["advisor"] = {"status": "pending", "request_id": key}
                    self._save(session, current)
                admitted = True

            def record(event, data):
                ledger.update(
                    state=event,
                    call_id=data["ticket"]["call_id"],
                    **{k: data[k] for k in ("usage", "estimate_microusd") if k in data},
                )
                with Session(connection) as session, session.begin():
                    current = self._load(session, owner, identifier)
                    current["advisor"]["ledger"] = ledger
                    self._save(session, current)

            recommendation, error_code = None, None
            try:
                recommendation = advisor.suggest_reduction(
                    value["origin_case"],
                    original,
                    value["signature"],
                    events=events,
                    redis=self.redis,
                    settings=self.settings,
                    plan_id=str(identifier),
                    request_id=key,
                    admit=admit,
                    record=record,
                    gateway_factory=self.gateway_factory,
                )
            except AgentError as exc:
                if not admitted:
                    raise
                error_code = exc.code

            with Session(connection) as session, session.begin():
                value = self._load(session, owner, identifier)
                receipt = value["advisor"]
                receipt["status"] = (
                    "unknown"
                    if self.gateway_factory is None
                    and ledger.get("state") != "settled"
                    and error_code != "judge_budget_unavailable"
                    else "completed"
                    if recommendation
                    else "failed"
                )
                if error_code:
                    receipt["error_code"] = error_code
                if recommendation:
                    receipt["call_id"] = recommendation["call_id"]
                    keep = recommendation["keep"]
                    existing = next((v for v in value["variants"][1:] if v["keep"] == keep), None)
                    meta = {
                        "ai_rationale": recommendation["ai_rationale"],
                        "suspected_trigger_turn": recommendation["suspected_trigger_turn"],
                        "dropped_turn_reasons": recommendation["dropped_turn_reasons"],
                        "advisor_mode": recommendation["mode"],
                        "advisor_usage": recommendation["usage"],
                        "advisor_call_id": recommendation["call_id"],
                    }
                    if existing is not None:
                        existing.update(meta)
                    else:
                        value["variants"].append(
                            {
                                "keep": keep,
                                "strategy": "llm_trace_guided",
                                "review": None,
                                "runs": [],
                                "case_id": None,
                                **meta,
                            }
                        )
                self._save(session, value)
        return self.read(owner, identifier)

    def refine(self, owner, identifier, index, request):
        """S05: Append next Delta Debugging binary splits from a verified failing variant."""
        with advisory(self.engine, "reduction:" + str(identifier)) as connection:
            checked = self.read(owner, identifier)
            with Session(connection) as session, session.begin():
                value = self._load(session, owner, identifier)
                require_supported_plan(value)
                if self._action(value, request, f"refine:{index}"):
                    if index < 0 or index >= len(value["variants"]):
                        raise AgentError("reduction_candidate_not_found", "找不到缩减候选。", 404)
                    if not checked["variants"][index]["verified"]:
                        raise AgentError(
                            "reduction_refine_requires_verified",
                            "须先复现确认该变体，才能继续 Delta 二分缩减。",
                            409,
                        )
                    remaining = MAX_VARIANTS - len(value["variants"])
                    if remaining <= 0:
                        raise AgentError("reduction_variant_limit", "提炼候选数量已达上限。", 409)
                    splits = dd_next_splits(
                        value["origin_case"]["turns"],
                        value["variants"][index]["keep"],
                        [v["keep"] for v in value["variants"]],
                        max_splits=min(2, remaining),
                    )
                    if not splits:
                        raise AgentError(
                            "reduction_no_more_splits",
                            "这个候选没有可继续尝试的二分方案。",
                            409,
                        )
                    for item in splits:
                        value["variants"].append(
                            {
                                "keep": item["keep"],
                                "strategy": item["strategy"],
                                "parent_variant": index,
                                "review": None,
                                "runs": [],
                                "case_id": None,
                            }
                        )
                    self._save(session, value)
        return self.read(owner, identifier)

    def read(self, owner, identifier):
        with Session(self.engine) as session:
            value = self._load(session, owner, identifier)
        result = deepcopy(value)
        planned = value.get("planned_repeats", REPEATS)
        result["planned_repeats"] = planned
        result["strategy"] = value.get("strategy", "legacy")
        result["target_kind"] = value.get("target_kind", "booking")
        result["proof_supported"] = supported_plan(value)
        result["adapter_type"] = value.get("adapter_type", "langgraph_booking")
        result["revision_hash"] = canonical_hash(value)
        for idx, variant in enumerate(result["variants"]):
            observations, links = [], []
            turns = [value["origin_case"]["turns"][i] for i in variant["keep"]]
            variant["turns"], variant["size"] = turns, input_size(turns)
            default_strategy = (
                "baseline" if idx == 0 else "legacy_drop_first" if idx == 1 else "legacy_trim_edges"
            )
            strategy_key = variant.get("strategy", default_strategy)
            variant["strategy"] = strategy_key
            variant["strategy_label"] = STRATEGY_LABELS.get(strategy_key, strategy_key)
            for run_id in variant["runs"]:
                observed = {"execution_id": None, "status": "unknown"}
                try:
                    run = self.runs.read(owner, run_id)
                    observed["status"] = run["status"]
                    if run["status"] in {"completed", "failed", "cancelled"}:
                        report = self.reports.read(owner, run_id, validate_rule_inputs=True)
                        if len(report["executions"]) != 1:
                            raise AgentError(
                                "reduction_execution_count", "复验运行必须只有一次执行。", 409
                            )
                        observed = report["executions"][0]
                        with Session(self.engine) as session:
                            observed["seed"] = session.scalar(
                                select(TestExecution.seed).where(
                                    TestExecution.execution_uuid == observed["execution_id"]
                                )
                            )
                        if (
                            conditions(report, observed) != value["conditions"]
                            or observed["case"]["content"]["turns"] != turns
                        ):
                            observed = {
                                "execution_id": observed["execution_id"],
                                "status": "condition_mismatch",
                                "usage": observed.get("usage"),
                            }
                except AgentError as exc:
                    observed["read_error"] = exc.code
                observations.append(observed)
                links.append(
                    {
                        "run_id": run_id,
                        "status": observed["status"],
                        "usage": observed.get("usage"),
                        "read_error": observed.get("read_error"),
                    }
                )
            variant["summary"] = repeat_summary(value["signature"], observations, planned=planned)
            variant["usage_metrics"] = usage_metrics(observations)
            variant["executions"] = links
        baseline = result["variants"][0]["summary"]["verified"]
        for index, variant in enumerate(result["variants"]):
            variant["verified"] = (
                result["proof_supported"]
                and baseline
                and variant["summary"]["verified"]
                and (index == 0 or bool((variant["review"] or {}).get("semantic_preserved")))
            )
            variant["can_refine"] = (
                bool(variant["verified"])
                and len(variant["keep"]) >= 2
                and len(result["variants"]) < MAX_VARIANTS
                and bool(
                    dd_next_splits(
                        value["origin_case"]["turns"],
                        variant["keep"],
                        [v["keep"] for v in result["variants"]],
                        max_splits=1,
                    )
                )
            )
        return result

    def stage(self, owner, identifier, index, request):
        from app.cases import evidence
        from app.schemas.reductions import (
            VerifiedDynamicReductionCandidate,
            VerifiedReductionCandidate,
            VerifiedRefundReductionCandidate,
        )

        with advisory(self.engine, "reduction:" + str(identifier)) as connection:
            checked = self.read(owner, identifier)
            with Session(connection) as session, session.begin():
                value = self._load(session, owner, identifier)
                require_supported_plan(value)
                fresh = self._action(value, request, f"stage:{index}")
                if fresh:
                    planned = value.get("planned_repeats", REPEATS)
                    if (
                        index < 1
                        or index >= len(checked["variants"])
                        or not checked["variants"][index]["verified"]
                    ):
                        raise AgentError(
                            "reduction_not_verified",
                            f"须原例与候选各{planned}次同签名复现，才能提交审核。"
                            if planned != REPEATS
                            else "须原例与候选各三次同签名复现，才能提交审核。",
                            409,
                        )
                    if value["draft"]:
                        raise AgentError(
                            "reduction_draft_exists", "本计划已有回归草稿，请继续原审核。", 409
                        )
                    origin = value["origin_case"]
                    target_kind = value.get("target_kind", "booking")
                    adapter_type = value.get("adapter_type", "langgraph_booking")
                    turns = checked["variants"][index]["turns"]
                    rationale = (
                        f"保留原预期的删除轮次缩减；原例及候选各{planned}次同签名复现。仍需人工审核。"
                        if planned != REPEATS
                        else "保留原预期的删除轮次缩减；原例及候选各三次同签名复现。仍需人工审核。"
                    )
                    if target_kind == "refund":
                        candidate = VerifiedRefundReductionCandidate(
                            profile="normal",
                            title="已验证缩减 · " + origin["case_key"][:65],
                            rationale=rationale,
                            turns=turns,
                            assertions=origin["expected"]["assertions"],
                        )
                    elif target_kind in ("external", "hosted"):
                        candidate = VerifiedDynamicReductionCandidate(
                            profile="regression_variant",
                            title="已验证缩减 · " + origin["case_key"][:65],
                            rationale=rationale,
                            category=origin.get("category", "robustness"),
                            turns=turns,
                            assertions=origin["expected"]["assertions"],
                        )
                    else:
                        candidate = VerifiedReductionCandidate(
                            profile="normal",
                            title="已验证缩减 · " + origin["case_key"][:65],
                            rationale=rationale,
                            turns=turns,
                            assertions=origin["expected"]["assertions"],
                            task_goal=origin["expected"].get("task_goal"),
                        )
                    raw = candidate.model_dump(mode="json")
                    validation = reduction_validation(
                        raw,
                        origin["fixture"]["reference_clock"],
                        target_kind=target_kind,
                        adapter_type=adapter_type,
                    )
                    batch = str(uuid5(UUID(str(identifier)), "regression-draft"))
                    risk_key = (
                        "regression_variant" if target_kind in ("external", "hosted") else "normal"
                    )
                    frozen = {
                        "mode": "verified_reduction",
                        "reference_clock": origin["fixture"]["reference_clock"],
                        "risks": {risk_key: {}},
                        "family_key": origin["family_key"],
                        "category": origin["category"],
                        "reduction": {
                            "plan_id": str(identifier),
                            "variant": index,
                            "owner": owner,
                            "defect_key": value["defect_key"],
                            "proof_hash": canonical_hash(checked["variants"][index]["summary"]),
                            "candidate_hash": canonical_hash(raw),
                        },
                    }
                    if target_kind != "booking":
                        frozen["target"] = target_kind
                    if target_kind in ("external", "hosted"):
                        frozen["target_id"] = value.get("target_id")
                        frozen["adapter_type"] = adapter_type
                        frozen["fixture"] = (
                            "hosted-dialogue-v1"
                            if target_kind == "hosted"
                            else "external-dialogue-v1"
                        )
                    meta_req = {"mode": "verified_reduction"}
                    if target_kind != "booking":
                        meta_req["target"] = target_kind
                    if value.get("target_id") is not None and target_kind in ("external", "hosted"):
                        meta_req["target_id"] = value["target_id"]
                        meta_req["adapter_type"] = adapter_type
                    evidence.append(
                        session,
                        self.settings,
                        owner,
                        batch,
                        "casegen_request",
                        frozen,
                        meta_req,
                    )
                    artifact = evidence.append(
                        session,
                        self.settings,
                        owner,
                        batch,
                        "casegen_result",
                        {
                            "raw": raw,
                            "candidate_hash": canonical_hash(raw),
                            "schema_errors": [],
                            "validation": validation,
                            "duplicates": [],
                            "status": "valid",
                            "index": 0,
                            "mode": "verified_reduction",
                        },
                        {"phase": "candidate", "status": "valid", "index": 0},
                    )
                    session.add(
                        CaseService._new_case(
                            candidate,
                            frozen,
                            owner,
                            batch,
                            artifact.id,
                            validation,
                            case_key="CG-" + uuid4().hex.upper(),
                            revision=1,
                        )
                    )
                    evidence.append(
                        session,
                        self.settings,
                        owner,
                        batch,
                        "casegen_result",
                        {
                            "candidate_ids": [artifact.id],
                            "attempts": [],
                            "error": None,
                            "ledger": {},
                            "requested": 1,
                        },
                        {"phase": "batch_result"},
                    )
                    value["draft"] = {
                        "batch_id": batch,
                        "candidate_id": artifact.id,
                        "variant": index,
                    }
                    self._save(session, value)
        return self.read(owner, identifier)

    def validate_draft(self, frozen, raw):
        proof = frozen["reduction"]
        checked = self.read(proof["owner"], proof["plan_id"])
        index = proof["variant"]
        if (
            not checked["variants"][index]["verified"]
            or not checked["draft"]
            or checked["draft"]["variant"] != index
            or canonical_hash(checked["variants"][index]["summary"]) != proof["proof_hash"]
            or canonical_hash(raw) != proof["candidate_hash"]
            or raw["turns"] != checked["variants"][index]["turns"]
        ):
            raise AgentError(
                "reduction_proof_invalid", "缩减复验依据不完整或草稿已修改，须重新验证。", 409
            )
        return reduction_validation(
            raw,
            frozen["reference_clock"],
            target_kind=frozen.get("target", "booking"),
            adapter_type=frozen.get("adapter_type", "langgraph_booking"),
        )


def reduction_validation(
    raw, reference, *, target_kind="booking", adapter_type="langgraph_booking"
):
    if target_kind in ("external", "hosted"):
        from app.cases.dynamic import normalized_text_fingerprint

        fixture = "hosted-dialogue-v1" if target_kind == "hosted" else "external-dialogue-v1"
        text_fp = normalized_text_fingerprint(raw["turns"], adapter_type)
        return {
            "issues": [],
            "fixture": fixture,
            "adapter_type": adapter_type,
            "text_fingerprint": text_fp,
            "semantic_fingerprint": canonical_hash(
                {
                    "fixture": fixture,
                    "adapter_type": adapter_type,
                    "turns": raw["turns"],
                    "assertions": raw["assertions"],
                    "intent_digest": text_fp,
                }
            ),
            "source": "verified_reduction",
        }
    from app.cases.validation import text_fingerprint

    result = {
        "issues": [],
        "text_fingerprint": text_fingerprint(raw["turns"], reference),
        "semantic_fingerprint": canonical_hash(
            {
                "turns": raw["turns"],
                "assertions": raw["assertions"],
                "task_goal": raw.get("task_goal"),
                "reference": reference,
            }
        ),
        "source": "verified_reduction",
    }
    if target_kind == "refund":
        result["fixture"] = "refund-reference-v1"
    return result
