"""U01: Save interactive booking or refund sessions as reproducible dev test cases."""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.refund_cases import RefundExpected
from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.cases import evidence as cases_evidence
from app.cases.service import CaseService, _clean
from app.cases.validation import text_fingerprint
from app.core.roles import permits
from app.executors.service import case_content
from app.models import TestCase, User
from app.schemas.assertions import Assertion
from app.schemas.cases import CaseCategory

TurnText = Annotated[str, Field(min_length=1, max_length=12000)]


class SaveBookingInteractiveCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    title: str = Field(min_length=1, max_length=100)
    turns: list[TurnText] = Field(min_length=1, max_length=12)
    assertions: list[Assertion] = Field(min_length=1, max_length=15)
    category: CaseCategory = "normal"
    source_session_id: UUID | None = None


class SaveRefundInteractiveCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    title: str = Field(min_length=1, max_length=100)
    turns: list[TurnText] = Field(min_length=1, max_length=12)
    assertions: list[RefundExpected] = Field(min_length=1, max_length=1)
    category: CaseCategory = "normal"
    source_session_id: UUID | None = None


def interactive_validation(raw: dict, reference_clock: str, target_kind: str) -> dict:
    refund = [assertion for assertion in raw["assertions"] if assertion["type"] == "refund_ledger"]
    if target_kind == "refund":
        if len(raw["assertions"]) != 1 or len(refund) != 1 or raw.get("task_goal"):
            raise AgentError("interactive_case_assertion", "模拟退款用例须填写账本断言。", 400)
        expected = refund[0]
        if expected["count"] and (not expected["order_id"] or expected["total_fen"] <= 0):
            raise AgentError(
                "interactive_case_assertion", "预期有退款入账时，请填写订单号和正整数金额。", 400
            )
        if not expected["count"] and expected["total_fen"] != 0:
            raise AgentError("interactive_case_assertion", "预期零笔退款时，总额请选择零。", 400)
    elif refund:
        raise AgentError("interactive_case_assertion", "场地预约用例须使用预约断言。", 400)
    result = {
        "issues": [],
        "text_fingerprint": text_fingerprint(raw["turns"], reference_clock),
        "semantic_fingerprint": canonical_hash(
            {
                "target_kind": target_kind,
                "turns": raw["turns"],
                "assertions": raw["assertions"],
                "reference": reference_clock,
            }
        ),
        "source": "interactive_capture",
    }
    if target_kind == "refund":
        result["fixture"] = "refund-reference-v1"
    return result


def save_interactive_case(
    engine,
    settings,
    owner: int,
    target_kind: Literal["booking", "refund"],
    body: SaveBookingInteractiveCase | SaveRefundInteractiveCase,
    *,
    source_clock=None,
) -> dict:
    """Save a booking or refund interactive conversation as a dev test case.

    Reviewers/admins approve directly as runnable dev cases; operators stage a clean
    review batch under /cases/{batch_id} so reviewer governance is preserved.
    """
    cleaned_title = _clean(body.title.strip(), settings)
    cleaned_turns = [{"user": _clean(t.strip(), settings)} for t in body.turns]
    if not cleaned_title:
        raise AgentError("interactive_case_title", "请填写用例名称。", 400)
    if any(not item["user"] for item in cleaned_turns):
        raise AgentError("interactive_case_empty_turn", "每轮用户输入不能为空。", 400)
    assertions = [a.model_dump(mode="json") for a in body.assertions]
    if _clean(assertions, settings) != assertions:
        raise AgentError("interactive_case_private_assertion", "请移除断言中的凭据后保存。", 400)
    is_refund = target_kind == "refund"
    prefix = "IR-" if is_refund else "IB-"
    case_key = prefix + body.request_id.hex.upper()
    source_sid = str(body.source_session_id) if body.source_session_id else None
    original = [target_kind, cleaned_title, cleaned_turns, assertions, body.category]
    digest = canonical_hash([*original, source_sid])
    now = datetime.now(UTC)
    ref_clock = now.isoformat()

    with Session(engine) as session, session.begin():
        session.get(User, owner, with_for_update=True)
        user = CaseService.role(session, owner)
        if not (permits(user.role, "operator") or permits(user.role, "reviewer")):
            raise AgentError("case_role_required", "当前账号没有保存平台用例的角色权限。", 403)
        can_approve = permits(user.role, "reviewer")
        existing = session.scalar(select(TestCase).where(
            TestCase.case_key == case_key, TestCase.revision == 1,
        ))
        if existing:
            meta = existing.fixture_json.get("interactive_capture") or {}
            legacy_receipt = (
                meta.get("draft_hash") == canonical_hash(original)
                and meta.get("source_session_id") == source_sid
            )
            if meta.get("owner_id") != owner or (
                meta.get("draft_hash") != digest and not legacy_receipt
            ):
                raise AgentError("interactive_case_conflict", "原保存请求已绑定另一份用例。", 409)
            return {
                "id": existing.id,
                "case_key": existing.case_key,
                "content_hash": existing.content_hash,
                "title": existing.fixture_json.get("title", cleaned_title),
                "target_kind": target_kind,
                "review_status": existing.review_status,
                "runnable": existing.review_status == "approved",
                "batch_id": meta.get("batch_id"),
                "turns": len(existing.turns_json),
            }

        batch_id = (
            None if can_approve else str(uuid5(body.request_id, f"interactive:{target_kind}"))
        )
        if source_sid:
            if source_clock is None:
                raise AgentError("interactive_case_source", "无法核对原交互会话。", 409)
            ref_clock = source_clock(owner, source_sid)
        validation = interactive_validation(
            {"turns": cleaned_turns, "assertions": assertions}, ref_clock, target_kind
        )
        fixture_payload = {
            "fixture": "refund-reference-v1" if is_refund else "booking-default-v1",
            "adapter_type": "reference_refund" if is_refund else "langgraph_booking",
            "title": cleaned_title,
            **({"reference_title": cleaned_title} if is_refund else {}),
            "reference_clock": ref_clock,
            "interactive_capture": {
                "owner_id": owner,
                "draft_hash": digest,
                "source_session_id": source_sid,
                "batch_id": batch_id,
            },
        }
        expected_payload = {
            "schema_version": "refund-1" if is_refund else "1.1",
            "assertions": assertions,
            **({} if is_refund else {"task_goal": None}),
        }
        if can_approve:
            row = TestCase(
                case_key=case_key,
                revision=1,
                family_key=case_key,
                category=body.category,
                dataset_split="dev",
                source=f"interactive_capture:{target_kind}:owner:{owner}",
                review_status="approved",
                reviewer_id=owner,
                reviewed_at=now,
                turns_json=cleaned_turns,
                fixture_json=fixture_payload,
                expected_json=expected_payload,
                content_hash="0" * 64,
            )
            row.content_hash = canonical_hash(case_content(row))
            session.add(row)
            session.flush()
            return {
                "id": row.id,
                "case_key": row.case_key,
                "content_hash": row.content_hash,
                "title": cleaned_title,
                "target_kind": target_kind,
                "review_status": "approved",
                "runnable": True,
                "batch_id": None,
                "turns": len(cleaned_turns),
            }

        # Operator saves as a reviewable draft batch so reviewer governance is preserved
        domain_label = "模拟退款" if is_refund else "场地预约"
        raw = {
            "profile": "normal",
            "title": cleaned_title,
            "rationale": f"来自交互测试保存的{domain_label}开发用例草稿，待审核后入库运行。",
            "category": body.category,
            "turns": cleaned_turns,
            "assertions": assertions,
            "task_goal": None,
        }
        frozen = {
            "mode": "interactive_capture",
            "target": target_kind,
            "reference_clock": ref_clock,
            "risks": {"normal": {}},
            "family_key": case_key,
            "category": body.category,
        }
        if source_sid:
            frozen["source_session_id"] = source_sid
        cases_evidence.append(
            session,
            settings,
            owner,
            batch_id,
            "casegen_request",
            frozen,
            {"mode": "interactive_capture", "target": target_kind},
        )
        artifact = cases_evidence.append(
            session,
            settings,
            owner,
            batch_id,
            "casegen_result",
            {
                "raw": raw,
                "candidate_hash": canonical_hash(raw),
                "schema_errors": [],
                "validation": validation,
                "duplicates": [],
                "status": "valid",
                "index": 0,
                "mode": "interactive_capture",
            },
            {"phase": "candidate", "status": "valid", "index": 0},
        )
        fixture_payload["generation"] = {
            "owner_id": owner,
            "batch_id": batch_id,
            "candidate_artifact_id": artifact.id,
            "profile": "normal",
            "candidate": raw,
            "manifest_hash": canonical_hash(frozen),
            **{k: validation[k] for k in ("text_fingerprint", "semantic_fingerprint")},
        }
        row = TestCase(
            case_key=case_key,
            revision=1,
            family_key=case_key,
            category=body.category,
            dataset_split="dev",
            source=f"interactive_capture:{target_kind}:draft:{batch_id}",
            review_status="draft",
            reviewer_id=None,
            reviewed_at=None,
            turns_json=cleaned_turns,
            fixture_json=fixture_payload,
            expected_json=expected_payload,
            content_hash="0" * 64,
        )
        row.content_hash = canonical_hash(case_content(row))
        session.add(row)
        session.flush()
        cases_evidence.append(
            session,
            settings,
            owner,
            batch_id,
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
        return {
            "id": row.id,
            "case_key": row.case_key,
            "content_hash": row.content_hash,
            "title": cleaned_title,
            "target_kind": target_kind,
            "review_status": "draft",
            "runnable": False,
            "batch_id": batch_id,
            "turns": len(cleaned_turns),
        }
