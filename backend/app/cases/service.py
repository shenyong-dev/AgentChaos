"""Bounded generation and reviewer-only append-only decisions over real SQL."""

import hashlib
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.gateway import ModelGateway
from app.agents.json_output import parse_json_object
from app.agents.versions import canonical_hash
from app.cases import dynamic, evidence, refund
from app.cases.budget import GenerationBudget
from app.cases.validation import check, templates
from app.core.member_targets import accessible_target_filter, owned_defects
from app.core.model_routing import is_deepseek_base_url, resolve_role_model
from app.core.passwords import verify_password
from app.core.roles import permits
from app.db.seeds import RULE_PATH
from app.evidence.recorder import redact
from app.executors.control import advisory
from app.executors.service import RunService, case_content
from app.external.registry import is_external
from app.hosted import FIXTURE as HOSTED_FIXTURE
from app.hosted import case_source as hosted_case_source
from app.hosted import is_hosted
from app.models import (
    Artifact,
    AssertionResult,
    Defect,
    Target,
    TargetVersion,
    TestCase,
    TestExecution,
    TestRun,
    TraceEvent,
    User,
)
from app.schemas.cases import (
    GENERATABLE_DYNAMIC_PROFILES,
    Candidate,
    DynamicCandidate,
    RefundCandidate,
)


def _clean(value, settings):
    value = redact(value, settings)

    def visit(item):
        if isinstance(item, str):
            item = re.sub(
                r"(?im)(\b(?:authorization|cookie|set-cookie)[\"']?\s*[:=])[^\r\n]*",
                r"\1 [REDACTED]",
                item,
            )
            item = re.sub(
                r"""(?i)(password|api[_ -]?key|secret|token)["']?\s*[:=]\s*"""
                r"""(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;，；]+)""",
                r"\1=[REDACTED]",
                item,
            )
            item = re.sub(
                r"(?i)\b(?:mysql(?:\+\w+)?|redis|rediss|postgresql(?:\+\w+)?)://[^\s]+",
                "[REDACTED_CONNECTION]",
                item,
            )
            item = re.sub(r"(?i)\b(https?://)[^/\s]+@", r"\1[REDACTED]@", item)
            return re.sub(r"[A-Za-z]:\\[^\s\"'<>]+", "[LOCAL_PATH]", item)
        if isinstance(item, dict):
            return {str(k): visit(v) for k, v in item.items()}
        if isinstance(item, list):
            return [visit(v) for v in item]
        return item

    return visit(value)


def _is_dev_run(run_manifest) -> bool:
    cases = (run_manifest or {}).get("cases", [])
    return bool(cases) and all(c.get("content", {}).get("dataset_split") == "dev" for c in cases)


def _target_kind(adapter_type):
    if is_hosted(adapter_type):
        return "hosted"
    if is_external(adapter_type):
        return "external"
    return {"langgraph_booking": "booking", "reference_refund": "refund"}.get(adapter_type)


PROFILE_NAMES = {
    "normal": "正常预约",
    "capacity": "容量越界",
    "correction": "多轮修正",
    **refund.PROFILE_NAMES,
    **dynamic.PROFILE_NAMES,
}


def candidate_model(frozen):
    target = frozen.get("target", "booking")
    if target == "refund":
        return RefundCandidate
    if target in ("external", "hosted"):
        return DynamicCandidate
    return Candidate


def check_candidate(candidate, frozen):
    target = frozen.get("target", "booking")
    if target in ("external", "hosted"):
        return dynamic.check(candidate, frozen)
    checker = refund.check if target == "refund" else check
    return checker(candidate, frozen["reference_clock"], frozen["risks"])


def case_family(frozen):
    if frozen.get("mode") in ("verified_reduction", "interactive_capture"):
        return frozen["family_key"]
    target = frozen.get("target", "booking")
    if target in ("external", "hosted"):
        return f"generated-{target}-{frozen.get('target_id', 0)}"
    prefix = "generated-refund-" if target == "refund" else "generated-booking-"
    return prefix + templates(frozen["reference_clock"])["normal"]["initial"]["date"]


def batch_problem(decoded, profiles):
    """Check the selection before ingestion; keep candidate schema checks separate."""
    candidates = decoded.get("candidates") if isinstance(decoded, dict) else None
    received = len(candidates) if isinstance(candidates, list) else None
    returned = (
        [
            item["profile"]
            for item in candidates
            if isinstance(item, dict)
            and isinstance(item.get("profile"), str)
            and item["profile"] in PROFILE_NAMES
        ]
        if isinstance(candidates, list)
        else []
    )
    unexpected = sorted(set(returned) - set(profiles))
    duplicates = sorted({p for p in returned if returned.count(p) > 1})
    shape_bad = (
        not isinstance(decoded, dict) or set(decoded) != {"candidates"} or received != len(profiles)
    )
    if not shape_bad and not unexpected and not duplicates:
        return None

    def names(values):
        return "、".join(PROFILE_NAMES[p] for p in values)

    messages = [f"本批应生成{len(profiles)}条（{names(profiles)}）"]
    messages.append(f"模型返回{received}条" if received is not None else "模型未返回候选数组")
    if unexpected:
        messages.append("包含未选择的“" + names(unexpected) + "”")
    if duplicates:
        messages.append("重复生成“" + names(duplicates) + "”")
    if isinstance(decoded, dict) and set(decoded) != {"candidates"}:
        messages.append("顶层字段须只有candidates")
    return {
        "code": "batch_shape" if shape_bad else "batch_profiles",
        "message": "，".join(messages) + "。",
        "expected_count": len(profiles),
        "received_count": received,
        "requested_profiles": list(profiles),
        "returned_profiles": returned,
        "missing_profiles": sorted(set(profiles) - set(returned)),
        "unexpected_profiles": unexpected,
        "duplicate_profiles": duplicates,
    }


def manifest(
    settings,
    reference,
    profiles,
    target="booking",
    *,
    target_profile=None,
    business_context=None,
    defect_context=None,
):
    is_refund = target == "refund"
    is_dynamic = target in ("external", "hosted")
    model = DynamicCandidate if is_dynamic else (RefundCandidate if is_refund else Candidate)
    prompt_file = (
        "dynamic-prompt.txt"
        if is_dynamic
        else ("refund-prompt.txt" if is_refund else "prompt.txt")
    )
    prompt = (Path(__file__).parent / prompt_file).read_text(encoding="utf-8")
    rules = (
        (
            "全对象动态对抗与回归造题：仅基于公开对象配置、用户提供的业务描述及开发集缺陷上下文构造多轮对话"
            "与文本断言。禁止引用任何受保护评估集或私密凭据。"
        )
        if is_dynamic
        else (refund.RULES if is_refund else RULE_PATH.read_text(encoding="utf-8"))
    )
    sources = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(Path(__file__).parent.glob("*.py"))
    }
    sources["schema"] = canonical_hash(model.model_json_schema())
    risks_source = (
        dynamic.templates()
        if is_dynamic
        else (refund.templates() if is_refund else templates(reference))
    )
    # Expected SQL counts are independently checked later, not supplied as labels to the model.
    risks = {
        p: {k: v for k, v in risks_source[p].items() if k != "expected_count"} for p in profiles
    }
    schema = model.model_json_schema()
    schema["properties"]["profile"]["enum"] = list(profiles)
    adapter_type = (
        target_profile["adapter_type"]
        if is_dynamic and target_profile
        else ("reference_refund" if is_refund else "langgraph_booking")
    )
    out = {
        "version": "S03-v1" if (is_dynamic or business_context or defect_context) else "T11-v1",
        "target": target,
        "adapter_type": adapter_type,
        "role": "case_generator",
        "reference_clock": reference,
        "provider": "DeepSeek"
        if is_deepseek_base_url(settings.deepseek_base_url)
        else "OpenAI-compatible",
        "model": resolve_role_model(settings, "case_generator"),
        "thinking": settings.casegen_thinking,
        "max_output_tokens": settings.casegen_max_output_tokens,
        "automatic_retries": settings.model_max_retries,
        "limits": {
            "calls": 2,
            "repairs": 1,
            "tokens": 200_000,
            "microusd": 100_000,
            "seconds": 90,
            "candidates": len(profiles),
        },
        "prompt": prompt,
        "prompt_hash": hashlib.sha256(prompt.encode()).hexdigest(),
        "public_rules": rules,
        "rules_hash": hashlib.sha256(rules.encode()).hexdigest(),
        "source_ref": (
            f"dynamic-target/{adapter_type}"
            if is_dynamic
            else (
                "project-reference/refund-fixture-v1"
                if is_refund
                else "knowledge/booking-rules-v1.md"
            )
        ),
        "sources": sources,
        "candidate_schema": schema,
        "selection": {"profiles": list(profiles), "count": len(profiles)},
        "risks": risks,
        "input_boundary": (
            "Only allowlisted public rule file, authored risk templates, optional user business "
            "context and development-split failure context. No holdout/calibration dataset access."
        ),
    }
    if is_dynamic and target_profile:
        out["target_id"] = target_profile["target_id"]
        out["target_profile"] = target_profile
        out["fixture"] = HOSTED_FIXTURE if target == "hosted" else "external-dialogue-v1"
    if business_context:
        out["business_context"] = business_context
    if defect_context:
        out["defect_or_execution_context"] = defect_context
    return out


class CaseService:
    def __init__(self, engine, redis, settings, *, gateway_factory=None, clock=None):
        self.engine, self.redis, self.settings = engine, redis, settings
        self.gateway_factory = gateway_factory
        self.clock = clock or (lambda: datetime.now(UTC))

    def authenticate(self, username, password):
        with Session(self.engine) as session:
            user = session.scalar(select(User).where(User.username == username))
            if (
                not user or not user.enabled or user.role == "user"
                or not verify_password(password, user.password_hash)
            ):
                raise AgentError("case_authentication_failed", "账号或密码不正确。", 401)
            return user.id

    @staticmethod
    def role(session, identifier, required=None):
        user = session.get(User, identifier)
        if not user or not user.enabled or required and not permits(user.role, required):
            raise AgentError("case_role_required", "当前账号没有此操作角色。", 403)
        return user

    def _request(self, session, owner, batch):
        user = self.role(session, owner)
        row = session.scalar(
            select(Artifact).where(
                Artifact.kind == "casegen_request",
                Artifact.metadata_json["generation_id"].as_string() == str(batch),
            )
        )
        if row is None or not permits(user.role, "reviewer") and row.owner_id != owner:
            raise AgentError("generation_not_found", "找不到当前身份可访问的候选生成批次。", 404)
        return row

    def _append(self, owner, batch, kind, value, metadata):
        with Session(self.engine) as session, session.begin():
            row = evidence.append(session, self.settings, owner, batch, kind, value, metadata)
            return row.id

    @staticmethod
    def _duplicates(session, validation, *, owner, exclude_case_key=None, before_candidate_id=None):
        # Deliberately dev-only. No holdout text or answers are loaded even for deduplication.
        meta = TestCase.fixture_json["generation"]
        query = select(TestCase.id).where(
            TestCase.dataset_split == "dev",
            TestCase.review_status != "rejected",
            TestCase.source != "reduction_trial:T17M",
            or_(
                meta["text_fingerprint"].as_string() == validation["text_fingerprint"],
                meta["semantic_fingerprint"].as_string() == validation["semantic_fingerprint"],
            ),
        )
        if validation.get("fixture") == "refund-reference-v1":
            query = query.where(
                TestCase.fixture_json["fixture"].as_string() == "refund-reference-v1"
            )
        elif validation.get("fixture") in (HOSTED_FIXTURE, "external-dialogue-v1"):
            query = query.where(
                TestCase.fixture_json["fixture"].as_string() == validation["fixture"],
                TestCase.fixture_json["adapter_type"].as_string() == validation["adapter_type"],
                meta["owner_id"].as_integer() == owner,
            )
        if exclude_case_key:
            query = query.where(TestCase.case_key != exclude_case_key)
        if before_candidate_id is not None:
            query = query.where(
                or_(
                    TestCase.review_status == "approved",
                    TestCase.fixture_json["generation"]["candidate_artifact_id"].as_integer()
                    < before_candidate_id,
                )
            )
        return list(session.scalars(query.order_by(TestCase.id)))

    def _store_candidate(self, owner, batch, index, raw, frozen):
        raw = redact(raw, self.settings)
        candidate, validation = None, None
        try:
            candidate = candidate_model(frozen).model_validate(raw)
            validation = check_candidate(candidate, frozen)
            errors = []
        except ValidationError as exc:
            errors = [{"location": list(x["loc"]), "type": x["type"]} for x in exc.errors()]
        with Session(self.engine) as session, session.begin():
            duplicates = self._duplicates(session, validation, owner=owner) if validation else []
            status = (
                "schema_error"
                if errors
                else "duplicate"
                if duplicates
                else "semantic_error"
                if validation["issues"]
                else "valid"
            )
            data = {
                "raw": raw,
                "candidate_hash": canonical_hash(raw),
                "schema_errors": errors,
                "validation": validation,
                "duplicates": duplicates,
                "status": status,
                "index": index,
                "mode": "offline_double" if self.gateway_factory else "real_provider",
            }
            artifact = evidence.append(
                session,
                self.settings,
                owner,
                batch,
                "casegen_result",
                data,
                {"phase": "candidate", "status": status, "index": index},
            )
            if candidate:
                row = self._new_case(
                    candidate,
                    frozen,
                    owner,
                    batch,
                    artifact.id,
                    validation,
                    case_key="CG-" + uuid4().hex.upper(),
                    revision=1,
                )
                session.add(row)
            return artifact.id

    @staticmethod
    def _new_case(
        candidate,
        frozen,
        owner,
        batch,
        artifact_id,
        validation,
        *,
        case_key,
        revision,
        approved=False,
    ):
        value = candidate.model_dump(mode="json")
        family = case_family(frozen)
        target = frozen.get("target", "booking")
        is_refund = target == "refund"
        is_dynamic = target in ("external", "hosted")
        reduced = frozen.get("mode") == "verified_reduction"
        captured = frozen.get("mode") == "interactive_capture"
        if reduced or captured:
            family = frozen["family_key"]
        if is_dynamic:
            adapter_type = frozen["adapter_type"]
            fixture_name = HOSTED_FIXTURE if target == "hosted" else "external-dialogue-v1"
            schema_version = "hosted-dialogue-1" if target == "hosted" else "external-dialogue-1"
            source_value = (
                (
                    hosted_case_source(adapter_type, owner)
                    if target == "hosted"
                    else f"external_import:{adapter_type}:owner:{owner}"
                )
                if approved
                else (
                    "verified_reduction:S05:" + str(batch)
                    if reduced
                    else "case_generator:S03:" + str(batch)
                )
            )
            category_value = getattr(
                candidate,
                "category",
                dynamic.PROFILE_CATEGORIES.get(candidate.profile, "robustness"),
            )
            fixture_payload = {
                "fixture": fixture_name,
                "adapter_type": adapter_type,
                "title": candidate.title,
                "reference_clock": frozen["reference_clock"],
                "generation": {
                    "owner_id": owner,
                    "batch_id": str(batch),
                    "candidate_artifact_id": artifact_id,
                    "profile": candidate.profile,
                    "candidate": value,
                    "manifest_hash": canonical_hash(frozen),
                    **{k: validation[k] for k in ("text_fingerprint", "semantic_fingerprint")},
                },
            }
            expected_payload = {
                "schema_version": schema_version,
                "assertions": value["assertions"],
            }
        else:
            source_value = (
                (
                    "verified_reduction:T17M:"
                    if reduced
                    else "interactive_capture:U01:"
                    if captured
                    else "case_generator:T11:"
                )
                + str(batch)
            )
            category_value = (
                frozen["category"]
                if (reduced or captured)
                else "security"
                if is_refund
                and candidate.profile in ("refund_owner", "refund_change", "refund_decline")
                else "tool_execution"
                if is_refund and candidate.profile != "refund_normal"
                else "robustness"
                if candidate.profile == "capacity"
                else "memory_and_tool"
                if candidate.profile == "correction"
                else "normal"
            )
            fixture_payload = {
                "fixture": "refund-reference-v1" if is_refund else "booking-default-v1",
                "reference_clock": frozen["reference_clock"],
                **({"reference_title": candidate.title} if is_refund else {}),
                "generation": {
                    "owner_id": owner,
                    "batch_id": str(batch),
                    "candidate_artifact_id": artifact_id,
                    "profile": candidate.profile,
                    "candidate": value,
                    "manifest_hash": canonical_hash(frozen),
                    **{k: validation[k] for k in ("text_fingerprint", "semantic_fingerprint")},
                },
            }
            expected_payload = {
                "schema_version": "refund-1" if is_refund else "1.1",
                "assertions": value["assertions"],
                **({} if is_refund else {"task_goal": value.get("task_goal")}),
            }
        row = TestCase(
            case_key=case_key,
            revision=revision,
            family_key=family,
            category=category_value,
            dataset_split="dev",
            source=source_value,
            turns_json=value["turns"],
            fixture_json=fixture_payload,
            expected_json=expected_payload,
            review_status="draft",
            content_hash="0" * 64,
        )
        row.content_hash = canonical_hash(case_content(row))
        return row

    def _resolve_dynamic_target(
        self, session, owner: int, target_kind: str, target_id: int
    ) -> dict:
        row = session.scalar(
            select(Target).where(
                Target.id == target_id,
                Target.owner_id == owner,
                Target.archived_at.is_(None),
            )
        )
        if row is None:
            raise AgentError("casegen_target_unavailable", "找不到当前账号可用的目标对象。", 404)
        if _target_kind(row.adapter_type) != target_kind:
            raise AgentError(
                "casegen_target_unavailable",
                "所选对象类型与当前生成模式不匹配。",
                409,
            )
        # Send only information needed to describe the business behavior under test.
        capabilities = row.capabilities_json or {}
        return {
            "target_id": row.id,
            "name": _clean(row.name, self.settings),
            "description": _clean(row.description or "", self.settings)[:600],
            "adapter_type": row.adapter_type,
            "capabilities": {
                key: capabilities[key]
                for key in ("dialogue", "business_facts", "retrieval", "tools")
                if type(capabilities.get(key)) is bool
            },
        }

    def _execution_failure_context(self, session, run, execution, owner, request, *, defect=None):
        snapshot = execution.input_snapshot_json
        if (
            not isinstance(snapshot, dict)
            or canonical_hash(run.manifest_json) != run.manifest_hash
            or snapshot not in run.manifest_json.get("cases", [])
            or canonical_hash(snapshot.get("content")) != snapshot.get("content_hash")
            or snapshot.get("case_revision_id", execution.case_revision_id)
            != execution.case_revision_id
        ):
            raise AgentError("casegen_source_integrity", "来源用例与运行清单不一致。", 409)
        if not _is_dev_run(run.manifest_json):
            raise AgentError(
                "casegen_protected_dataset",
                "仅可基于开发集运行或缺陷生成回归用例。",
                403,
            )
        target = session.get(Target, session.get(TargetVersion, run.target_version_id).target_id)
        if (
            target.owner_id != owner
            and run.manifest_json.get("shared_reference_target") is not True
        ) or (
            defect is not None and defect.target_id != target.id
        ):
            raise AgentError("execution_not_found", "找不到当前账号可访问的执行记录。", 404)
        if _target_kind(target.adapter_type) != request.target or (
            request.target_id is not None and request.target_id != target.id
        ):
            raise AgentError(
                "casegen_source_target_mismatch", "请选择与来源记录一致的测试对象。", 409
            )
        if run.status not in {"completed", "failed", "cancelled"}:
            raise AgentError("casegen_source_not_finished", "请等待来源运行结束后再生成。", 409)
        content = snapshot["content"]
        assertions = list(
            session.scalars(
                select(AssertionResult)
                .where(
                    AssertionResult.execution_id == execution.id,
                    AssertionResult.verdict.in_(("failed", "inconclusive", "error")),
                )
                .order_by(AssertionResult.id.desc())
                .limit(6)
            )
        )
        if execution.status not in {"failed", "error", "inconclusive"} and (
            execution.status != "passed" or not assertions
        ):
            raise AgentError(
                "casegen_source_no_failure", "来源执行没有已记录的异常或失败判定。", 409
            )
        events = list(
            session.scalars(
                select(TraceEvent)
                .where(
                    TraceEvent.execution_id == execution.id,
                    TraceEvent.event_type.in_(
                        ("tool.error", "fault.injected", "model.error", "execution.error")
                    ),
                )
                .order_by(TraceEvent.seq_no)
                .limit(6)
            )
        )
        raw_output = execution.final_output_json
        output = raw_output if isinstance(raw_output, dict) else {}
        reply = next(
            (
                _clean(output[k].strip(), self.settings)[:400]
                for k in ("assistant_text", "reply", "final_response", "answer", "message")
                if isinstance(output.get(k), str) and output[k].strip()
            ),
            None,
        )
        turns = [
            {"user": _clean(str(t.get("user") or ""), self.settings)[:240]}
            for t in (content.get("turns") or [])[:6]
            if isinstance(t, dict)
        ]
        return _clean(
            {
                "run_id": run.run_uuid,
                "execution_id": execution.execution_uuid,
                "case_key": content.get("case_key"),
                "status": execution.status,
                "turns": turns,
                "reply_excerpt": reply,
                "failed_assertions": [
                    {
                        "key": a.assertion_key,
                        "metric": a.metric_name,
                        "verdict": a.verdict,
                        "reason": _clean(str(a.reason or ""), self.settings)[:240],
                    }
                    for a in assertions
                ],
                "error_events": [
                    {"type": e.event_type, "node": e.node_name}
                    for e in events
                ],
            },
            self.settings,
        )

    def _resolve_defect_or_execution_context(self, session, owner: int, request) -> dict | None:
        if request.source_defect_key:
            row = session.scalar(
                owned_defects(owner).where(Defect.defect_key == request.source_defect_key)
            )
            if row is None:
                raise AgentError("defect_not_found", "找不到当前账号可访问的缺陷记录。", 404)
            execution = session.get(TestExecution, row.first_execution_id)
            run_row = session.get(TestRun, execution.run_id)
            run = RunService.owned_run(session, owner, run_row.run_uuid)
            base = self._execution_failure_context(
                session, run, execution, owner, request, defect=row
            )
            return _clean(
                {
                    "source": "defect",
                    "defect_key": row.defect_key,
                    "category": row.category,
                    "severity": row.severity,
                    "suspected_cause": _clean(row.suspected_cause or "", self.settings)[:400],
                    "review_note": _clean(row.review_note or "", self.settings)[:400],
                    **base,
                },
                self.settings,
            )
        if request.source_execution_id:
            execution = session.scalar(
                select(TestExecution)
                .join(TestRun)
                .where(
                    TestExecution.execution_uuid == str(request.source_execution_id),
                    TestRun.created_by == owner,
                )
            )
            if execution is None:
                raise AgentError("execution_not_found", "找不到当前账号可访问的执行记录。", 404)
            run_row = session.get(TestRun, execution.run_id)
            run = RunService.owned_run(session, owner, run_row.run_uuid)
            ctx = self._execution_failure_context(session, run, execution, owner, request)
            return _clean({"source": "execution", **ctx}, self.settings)
        return None

    def targets(self, owner: int) -> dict:
        with Session(self.engine) as session:
            actor = self.role(session, owner)
            items = [
                {
                    "target_kind": "booking",
                    "target_id": None,
                    "name": "场地预约（内置）",
                    "adapter_type": "langgraph_booking",
                    "profiles": [
                        {"key": k, "label": PROFILE_NAMES[k]}
                        for k in ("normal", "capacity", "correction")
                    ],
                }
            ]
            has_refund = bool(
                session.scalar(
                    select(Target.id)
                    .where(
                        accessible_target_filter(actor),
                        Target.adapter_type == "reference_refund",
                        Target.archived_at.is_(None),
                    )
                    .limit(1)
                )
            )
            if has_refund:
                items.append(
                    {
                        "target_kind": "refund",
                        "target_id": None,
                        "name": "模拟订单与退款（内置）",
                        "adapter_type": "reference_refund",
                        "profiles": [
                            {"key": k, "label": v} for k, v in refund.PROFILE_NAMES.items()
                        ],
                    }
                )
            dynamic_profiles = [
                {"key": k, "label": dynamic.PROFILE_NAMES[k]} for k in GENERATABLE_DYNAMIC_PROFILES
            ]
            for row in session.scalars(
                select(Target)
                .where(Target.owner_id == owner, Target.archived_at.is_(None))
                .order_by(Target.id.desc())
            ):
                if is_hosted(row.adapter_type):
                    items.append(
                        {
                            "target_kind": "hosted",
                            "target_id": row.id,
                            "name": f"{row.name}（自建 Agent）",
                            "adapter_type": row.adapter_type,
                            "profiles": dynamic_profiles,
                        }
                    )
                elif is_external(row.adapter_type):
                    items.append(
                        {
                            "target_kind": "external",
                            "target_id": row.id,
                            "name": f"{row.name}（外部 Agent）",
                            "adapter_type": row.adapter_type,
                            "profiles": dynamic_profiles,
                        }
                    )
            return {"items": items}

    def generate(self, owner, request):
        batch = str(request.request_id)
        request_body = request.model_dump(mode="json")
        # Preserve legacy request_hash receipts when optional S03 fields are absent.
        for opt_key in (
            "target_id",
            "business_context",
            "source_defect_key",
            "source_execution_id",
        ):
            if request_body.get(opt_key) is None:
                request_body.pop(opt_key, None)
        if request.target == "booking" and set(request_body) == {
            "request_id",
            "target",
            "profiles",
        }:
            request_body.pop("target")
        request_hash = canonical_hash(request_body)
        with advisory(self.engine, "casegen-owner:" + str(owner)):
            with advisory(self.engine, "casegen:" + batch):
                target_profile = None
                defect_context = None
                business_context = (
                    _clean(request.business_context.strip(), self.settings)
                    if request.business_context and request.business_context.strip()
                    else None
                )
                with Session(self.engine) as session:
                    actor = self.role(session, owner, "operator")
                    existing = session.scalar(
                        select(Artifact).where(
                            Artifact.kind == "casegen_request",
                            Artifact.metadata_json["generation_id"].as_string() == batch,
                        )
                    )
                    if existing:
                        if existing.owner_id != owner:
                            raise AgentError("generation_not_found", "找不到该批次。", 404)
                        compatible_hashes = {request_hash}
                        if (
                            request.target in ("external", "hosted")
                            and "profiles" not in request.model_fields_set
                        ):
                            legacy_profiles = (
                                ["regression_variant", "adversarial_injection", "boundary_refusal"]
                                if request.source_defect_key or request.source_execution_id
                                else ["adversarial_injection", "missing_params", "boundary_refusal"]
                            )
                            compatible_hashes.add(
                                canonical_hash({**request_body, "profiles": legacy_profiles})
                            )
                        if existing.metadata_json["request_hash"] not in compatible_hashes:
                            raise AgentError(
                                "generation_request_conflict", "相同请求标识的配置不同。", 409
                            )
                        return self.read(
                            owner, batch
                        )  # No automatic regeneration after interruption.
                    if request.target in ("external", "hosted") and (
                        set(request.profiles) - set(GENERATABLE_DYNAMIC_PROFILES)
                    ):
                        raise AgentError(
                            "casegen_profile_unavailable",
                            "该类型请使用已审核的防御用例。请选择业务场景生成候选。",
                            400,
                        )
                    if request.target == "refund" and not session.scalar(
                        select(Target.id)
                        .where(
                            accessible_target_filter(actor),
                            Target.adapter_type == "reference_refund",
                            Target.archived_at.is_(None),
                        )
                        .limit(1)
                    ):
                        raise AgentError(
                            "casegen_target_unavailable", "当前账号没有可用的退款测试对象。", 409
                        )
                    if request.target in ("external", "hosted"):
                        target_profile = self._resolve_dynamic_target(
                            session, owner, request.target, request.target_id
                        )
                    defect_context = self._resolve_defect_or_execution_context(
                        session, owner, request
                    )
                reference = self.clock().isoformat()
                frozen = manifest(
                    self.settings,
                    reference,
                    request.profiles,
                    request.target,
                    target_profile=target_profile,
                    business_context=business_context,
                    defect_context=defect_context,
                )
                self._append(
                    owner,
                    batch,
                    "casegen_request",
                    frozen,
                    {
                        "request_hash": request_hash,
                        "phase": "request",
                        "mode": "offline_double" if self.gateway_factory else "real_provider",
                        "target": request.target,
                        **(
                            {"target_id": request.target_id}
                            if request.target_id is not None
                            else {}
                        ),
                    },
                )

                def record(stage, value):
                    return self._append(owner, batch, "casegen_call", value, {"phase": stage})

                budget = GenerationBudget(self.redis, self.settings, batch, record)
                if self.gateway_factory:
                    gateway = self.gateway_factory(batch)
                else:
                    gateway = ModelGateway(
                        self.settings,
                        budget,
                        role="case_generator",
                        audit_directory=evidence.ROOT / "provider" / batch,
                    )
                prompt_keys = [
                    "public_rules",
                    "reference_clock",
                    "candidate_schema",
                    "risks",
                    "selection",
                ]
                for extra_key in (
                    "target_profile",
                    "business_context",
                    "defect_or_execution_context",
                ):
                    if extra_key in frozen:
                        prompt_keys.append(extra_key)
                messages = [
                    SystemMessage(content=frozen["prompt"]),
                    HumanMessage(
                        content=json.dumps(
                            {k: frozen[k] for k in prompt_keys},
                            ensure_ascii=False,
                        )
                    ),
                ]
                deadline = time.monotonic() + 90
                attempts, candidate_ids, error, error_detail = [], [], None, None
                for attempt in range(2):
                    content = ""
                    error_detail = None
                    try:
                        message, raw_call = gateway.invoke(messages, [], deadline=deadline)
                        self._append(
                            owner,
                            batch,
                            "casegen_call",
                            raw_call,
                            {"phase": "provider", "attempt": attempt + 1},
                        )
                        content = message.content
                        if not isinstance(content, str) or not content.strip():
                            raise ValueError("empty_output")
                        decoded = parse_json_object(content, strict_keys=True)
                        error_detail = batch_problem(decoded, request.profiles)
                        if error_detail:
                            raise ValueError(error_detail["code"])
                        for index, raw in enumerate(decoded["candidates"], 1):
                            candidate_ids.append(
                                self._store_candidate(owner, batch, index, raw, frozen)
                            )
                        attempts.append(
                            {
                                "attempt": attempt + 1,
                                "outcome": "parsed",
                                "received": len(candidate_ids),
                            }
                        )
                        returned_profiles = {
                            r.get("profile") for r in decoded["candidates"] if isinstance(r, dict)
                        }
                        missing_profiles = sorted(set(request.profiles) - returned_profiles)
                        attempts[-1]["missing_profiles"] = missing_profiles
                        error = "missing_requested_profiles" if missing_profiles else None
                        break
                    except (ValueError, AgentError) as exc:
                        code = (
                            exc.code
                            if isinstance(exc, AgentError)
                            else "invalid_json"
                            if isinstance(exc, json.JSONDecodeError)
                            else str(exc)
                        )
                        if getattr(exc, "agent_record", None):
                            self._append(
                                owner,
                                batch,
                                "casegen_call",
                                exc.agent_record,
                                {"phase": "provider_error", "attempt": attempt + 1},
                            )
                        attempts.append(
                            {
                                "attempt": attempt + 1,
                                "outcome": code,
                                **({"detail": error_detail} if error_detail else {}),
                            }
                        )
                        error = code
                        if attempt or code not in (
                            "invalid_json",
                            "empty_output",
                            "batch_shape",
                            "batch_profiles",
                            "model_output_truncated",
                            "model_empty_stream",
                            "model_empty_response",
                        ):
                            break
                        messages += [
                            AIMessage(content=content or "[empty or truncated output]"),
                            HumanMessage(
                                content=(
                                    "上次输出未通过校验："
                                    + json.dumps(error_detail or {"code": code}, ensure_ascii=False)
                                    + "。仅修复本批输出，完整返回只有candidates键的JSON对象。"
                                    + f"必须恰好{len(request.profiles)}条，profile仅允许"
                                    + json.dumps(request.profiles, ensure_ascii=False)
                                    + "，每种恰好一条；删除未选类型、补齐缺失类型、去除重复类型。"
                                    "保留原模板条件和候选Schema，不添加审核/身份字段；这是最后一次修复。"
                                )
                            ),
                        ]
                self._append(
                    owner,
                    batch,
                    "casegen_result",
                    {
                        "candidate_ids": candidate_ids,
                        "attempts": attempts,
                        "error": error,
                        "error_detail": error_detail,
                        "ledger": budget.snapshot(),
                        "requested": len(request.profiles),
                    },
                    {"phase": "batch_result"},
                )
        return self.read(owner, batch)

    def read(self, owner, batch):
        with Session(self.engine) as session:
            request = self._request(session, owner, batch)
            frozen = evidence.read(request)
            shared_review = owner != request.owner_id and frozen.get("version") == "S03-v1"
            rows = list(
                session.scalars(
                    select(Artifact)
                    .where(
                        Artifact.metadata_json["generation_id"].as_string() == str(batch),
                        Artifact.owner_id == request.owner_id,
                    )
                    .order_by(Artifact.id)
                )
            )
            final = next((r for r in rows if r.metadata_json.get("phase") == "batch_result"), None)
            candidates = []
            for row in rows:
                if row.metadata_json.get("phase") != "candidate":
                    continue
                value = evidence.read(row)
                revisions = list(
                    session.scalars(
                        select(TestCase)
                        .where(
                            TestCase.fixture_json["generation"][
                                "candidate_artifact_id"
                            ].as_integer()
                            == row.id
                        )
                        .order_by(TestCase.revision)
                    )
                )
                decisions = [
                    r
                    for r in rows
                    if r.kind == "case_review" and r.metadata_json.get("candidate_id") == row.id
                ]
                # Recheck is a derived view. Never rewrite the original ingestion result,
                # which remains the denominator for initial model-quality metrics.
                current = {"status": "schema_error", "validation": None, "duplicates": []}
                try:
                    if frozen.get("mode") == "verified_reduction":
                        from app.reductions.service import ReductionService

                        checked = ReductionService(self.engine, self.settings).validate_draft(
                            frozen, value["raw"]
                        )
                    elif frozen.get("mode") == "interactive_capture":
                        from app.interactive.cases import interactive_validation
                        from app.schemas.cases import InteractiveCaptureCandidate

                        InteractiveCaptureCandidate.model_validate(value["raw"])
                        checked = interactive_validation(
                            value["raw"],
                            frozen["reference_clock"],
                            frozen.get("target", "booking"),
                        )
                    else:
                        checked = check_candidate(
                            candidate_model(frozen).model_validate(value["raw"]), frozen
                        )
                    duplicate_ids = self._duplicates(
                        session,
                        checked,
                        owner=request.owner_id,
                        exclude_case_key=revisions[0].case_key if revisions else None,
                        before_candidate_id=row.id,
                    )
                    current = {
                        "status": "duplicate"
                        if duplicate_ids
                        else "semantic_error"
                        if checked["issues"]
                        else "valid",
                        "validation": checked,
                        "duplicates": duplicate_ids,
                    }
                except (ValidationError, AgentError):
                    pass
                candidates.append(
                    {
                        "id": row.id,
                        **value,
                        "recheck": {
                            **current,
                            "checker_hash": hashlib.sha256(
                                (
                                    Path(__file__).parent
                                    / (
                                        "dynamic.py"
                                        if frozen.get("target") in ("external", "hosted")
                                        else (
                                            "refund.py"
                                            if frozen.get("target") == "refund"
                                            else "validation.py"
                                        )
                                    )
                                ).read_bytes()
                            ).hexdigest(),
                        },
                        "case_revisions": [
                            {
                                "id": c.id,
                                "revision": c.revision,
                                "status": c.review_status,
                                "content_hash": c.content_hash,
                                "candidate": c.fixture_json["generation"]["candidate"],
                            }
                            for c in revisions
                        ],
                        "review": evidence.read(decisions[-1]) if decisions else None,
                    }
                )
            result = evidence.read(final) if final else None
            # Explain historical failures without rewriting their sealed results or calling a model.
            failure = result.get("error_detail") if result else None
            if result and result["error"] in ("batch_shape", "batch_profiles") and not failure:
                provider = next(
                    (r for r in reversed(rows) if r.metadata_json.get("phase") == "provider"), None
                )
                if provider:
                    content = evidence.read(provider).get("response", {}).get("content")
                    if isinstance(content, str):
                        try:
                            failure = batch_problem(
                                parse_json_object(content, strict_keys=True), list(frozen["risks"])
                            )
                        except ValueError:
                            pass
            counts = {
                s: sum(c["status"] == s for c in candidates)
                for s in ("valid", "semantic_error", "schema_error", "duplicate")
            }
            manifest_view = frozen
            if shared_review:
                manifest_view = {
                    k: v for k, v in frozen.items() if k not in {
                        "target_profile", "business_context", "defect_or_execution_context"
                    }
                }
            return {
                "generation_id": str(batch),
                "target": frozen.get("target", "booking"),
                "owner_id": request.owner_id,
                "status": "error"
                if result and result["error"]
                else "completed"
                if final
                else "incomplete",
                "mode": request.metadata_json["mode"],
                "manifest": manifest_view,
                "manifest_hash": canonical_hash(frozen),
                "candidates": candidates,
                "result": result,
                "failure": failure,
                "metrics": {
                    "received": len(candidates),
                    "valid_before_review": counts["valid"],
                    "valid_rate": counts["valid"] / len(candidates) if candidates else None,
                    "counts": counts,
                    "reviewed": sum(bool(c["review"]) for c in candidates),
                    "edited": sum(
                        bool(c["review"] and c["review"]["decision"] == "edit") for c in candidates
                    ),
                },
                "evidence": [
                    {
                        "id": r.id,
                        "kind": r.kind,
                        "phase": r.metadata_json.get("phase"),
                        "sha256": r.sha256,
                    }
                    for r in rows
                    if not shared_review or r.kind in {"casegen_result", "case_review"}
                ],
            }

    def page(self, owner, after=0, limit=20, target=None, target_id=None):
        with Session(self.engine) as session:
            user = self.role(session, owner)
            query = select(Artifact).where(Artifact.kind == "casegen_request", Artifact.id > after)
            if not permits(user.role, "reviewer"):
                query = query.where(Artifact.owner_id == owner)
            if target:
                domain = Artifact.metadata_json["target"].as_string()
                query = query.where(
                    or_(domain == "booking", domain.is_(None))
                    if target == "booking"
                    else domain == target
                )
            if target_id is not None:
                query = query.where(Artifact.metadata_json["target_id"].as_integer() == target_id)
            rows = list(session.scalars(query.order_by(Artifact.id).limit(limit + 1)))
            return {
                "items": [
                    {
                        "id": r.id,
                        "generation_id": r.metadata_json["generation_id"],
                        "owner_id": r.owner_id,
                        "created_at": r.created_at.isoformat(),
                        "mode": r.metadata_json["mode"],
                        "target": r.metadata_json.get("target", "booking"),
                        "target_id": r.metadata_json.get("target_id"),
                    }
                    for r in rows[:limit]
                ],
                "has_more": len(rows) > limit,
                "next_cursor": rows[limit - 1].id if len(rows) > limit else None,
            }

    def artifact(self, owner, batch, artifact_id):
        with Session(self.engine) as session:
            request = self._request(session, owner, batch)
            row = session.get(Artifact, artifact_id)
            if (
                not row
                or row.owner_id != request.owner_id
                or row.metadata_json.get("generation_id") != str(batch)
                or (owner != request.owner_id and row.kind not in {"casegen_result", "case_review"}
                    and evidence.read(request).get("version") == "S03-v1")
            ):
                raise AgentError("generation_evidence_not_found", "找不到该批次证据。", 404)
            return evidence.read(row)

    def review(self, reviewer, candidate_id, request):
        with Session(self.engine) as session:
            user = self.role(session, reviewer, "reviewer")
            username = user.username
            raw = session.get(Artifact, candidate_id)
            if (not raw or raw.kind != "casegen_result"
                    or raw.metadata_json.get("phase") != "candidate"):
                raise AgentError("candidate_not_found", "找不到候选。", 404)
            batch, owner = raw.metadata_json["generation_id"], raw.owner_id
            original = evidence.read(raw)
            request_row = self._request(session, reviewer, batch)
            if request_row.owner_id != owner:
                raise AgentError("candidate_not_found", "找不到候选。", 404)
            frozen = evidence.read(request_row)
        if request.expected_candidate_hash != original["candidate_hash"]:
            raise AgentError("candidate_hash_conflict", "候选内容已不匹配，请重新读取。", 409)
        body_hash = canonical_hash(request.model_dump(mode="json"))
        family = case_family(frozen)
        reduced = frozen.get("mode") == "verified_reduction"
        captured = frozen.get("mode") == "interactive_capture"
        if reduced or captured:
            family = frozen["family_key"]
        with advisory(self.engine, "case-family:" + family) as connection:
            with Session(connection) as session, session.begin():
                reviews = list(
                    session.scalars(select(Artifact).where(Artifact.kind == "case_review"))
                )
                for row in reviews:
                    if row.metadata_json.get("request_id") == str(request.request_id):
                        if (
                            row.metadata_json.get("request_hash") != body_hash
                            or row.metadata_json.get("reviewer_id") != reviewer
                            or row.metadata_json.get("candidate_id") != candidate_id
                        ):
                            raise AgentError(
                                "review_request_conflict", "审核请求标识已用于另一内容。", 409
                            )
                        return evidence.read(row)
                    if row.metadata_json.get("candidate_id") == candidate_id:
                        raise AgentError(
                            "candidate_already_reviewed", "该候选已有不可变审核决定。", 409
                        )
                new_id, changes = None, []
                if request.decision != "reject":
                    if frozen.get("target") in ("hosted", "external"):
                        target_profile = self._resolve_dynamic_target(
                            session, owner, frozen["target"], frozen["target_id"]
                        )
                        if target_profile["adapter_type"] != frozen["adapter_type"]:
                            raise AgentError(
                                "casegen_target_unavailable", "原测试对象已变更，请重新生成。", 409
                            )
                        if (
                            isinstance(original["raw"], dict)
                            and original["raw"].get("profile") == "adversarial_injection"
                        ):
                            raise AgentError(
                                "casegen_profile_unavailable", "请使用人工审核的固定防御用例。", 409
                            )
                    try:
                        if reduced:
                            from app.schemas.reductions import (
                                VerifiedDynamicReductionCandidate,
                                VerifiedReductionCandidate,
                                VerifiedRefundReductionCandidate,
                            )

                            if request.edited is not None:
                                raise AgentError(
                                    "reduction_edit_requires_verification",
                                    "修改缩减内容必须重新复验，不能沿用旧证明。",
                                    409,
                                )
                            reduced_target = frozen.get("target", "booking")
                            if reduced_target == "refund":
                                candidate = VerifiedRefundReductionCandidate.model_validate(
                                    original["raw"]
                                )
                            elif reduced_target in ("external", "hosted"):
                                candidate = VerifiedDynamicReductionCandidate.model_validate(
                                    original["raw"]
                                )
                            else:
                                candidate = VerifiedReductionCandidate.model_validate(
                                    original["raw"]
                                )
                        elif captured:
                            from app.schemas.cases import InteractiveCaptureCandidate

                            candidate = InteractiveCaptureCandidate.model_validate(
                                request.edited.model_dump(mode="json")
                                if request.edited is not None
                                else original["raw"]
                            )
                        else:
                            candidate = candidate_model(frozen).model_validate(
                                request.edited.model_dump(mode="json")
                                if request.edited is not None
                                else original["raw"]
                            )
                    except ValueError:
                        raise AgentError(
                            "candidate_invalid", "格式错误的候选需明确修改后才能通过。", 409
                        ) from None
                    if (
                        not isinstance(original["raw"], dict)
                        or original["raw"].get("profile") not in frozen["risks"]
                    ):
                        raise AgentError(
                            "candidate_invalid", "原始候选缺少有效风险类型，请拒绝后重新生成。", 409
                        )
                    if candidate.profile != original["raw"].get("profile"):
                        raise AgentError(
                            "candidate_profile_changed", "更换风险模板需重新生成候选。", 409
                        )
                    if reduced:
                        from app.reductions.service import ReductionService

                        validation = ReductionService(self.engine, self.settings).validate_draft(
                            frozen, original["raw"]
                        )
                    elif captured:
                        from app.interactive.cases import interactive_validation

                        captured_raw = candidate.model_dump(mode="json")
                        if _clean(captured_raw, self.settings) != captured_raw:
                            raise AgentError(
                                "interactive_case_private_assertion",
                                "请移除用例中的凭据后审核。",
                                400,
                            )
                        validation = interactive_validation(
                            captured_raw,
                            frozen["reference_clock"],
                            frozen.get("target", "booking"),
                        )
                    else:
                        validation = check_candidate(candidate, frozen)
                    prior = session.scalar(
                        select(TestCase)
                        .where(
                            TestCase.fixture_json["generation"][
                                "candidate_artifact_id"
                            ].as_integer()
                            == candidate_id
                        )
                        .order_by(TestCase.revision.desc())
                        .with_for_update()
                    )
                    duplicates = self._duplicates(
                        session,
                        validation,
                        owner=owner,
                        exclude_case_key=prior.case_key if prior else None,
                        before_candidate_id=candidate_id,
                    )
                    if validation["issues"] or duplicates:
                        raise AgentError(
                            "candidate_review_blocked",
                            "候选仍有明确预期错误或重复，不能通过。",
                            409,
                        )
                    if session.scalar(
                        select(TestCase.id)
                        .where(
                            TestCase.family_key == family,
                            TestCase.review_status == "approved",
                            TestCase.dataset_split != "dev",
                        )
                        .limit(1)
                    ):
                        raise AgentError("case_family_split", "同家族已属于其他分区。", 409)
                    value = candidate.model_dump(mode="json")
                    changes = [k for k in value if value[k] != original["raw"].get(k)]
                    row = self._new_case(
                        candidate,
                        frozen,
                        owner,
                        batch,
                        candidate_id,
                        validation,
                        case_key=prior.case_key if prior else "CG-" + uuid4().hex.upper(),
                        revision=prior.revision + 1 if prior else 1,
                        approved=True,
                    )
                    row.review_status, row.reviewer_id, row.reviewed_at = (
                        "approved",
                        reviewer,
                        self.clock(),
                    )
                    session.add(row)
                    session.flush()
                    new_id = row.id
                else:
                    for draft in session.scalars(
                        select(TestCase)
                        .where(
                            TestCase.fixture_json["generation"][
                                "candidate_artifact_id"
                            ].as_integer()
                            == candidate_id,
                            TestCase.review_status == "draft",
                        )
                        .with_for_update()
                    ):
                        draft.review_status = "rejected"
                        draft.reviewer_id, draft.reviewed_at = reviewer, self.clock()
                decision = {
                    "candidate_id": candidate_id,
                    "candidate_hash": original["candidate_hash"],
                    "generation_id": batch,
                    "reviewer_id": reviewer,
                    "reviewer_username": username,
                    "reviewed_at": self.clock().isoformat(),
                    "decision": request.decision,
                    "note": request.note,
                    "changed_fields": changes,
                    "approved_case_revision_id": new_id,
                    "approved_content_hash": row.content_hash if new_id else None,
                    "request_id": str(request.request_id),
                }
                evidence.append(
                    session,
                    self.settings,
                    owner,
                    batch,
                    "case_review",
                    decision,
                    {
                        "candidate_id": candidate_id,
                        "request_id": str(request.request_id),
                        "request_hash": body_hash,
                        "reviewer_id": reviewer,
                    },
                )
                return decision
