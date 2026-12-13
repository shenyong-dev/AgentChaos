"""Generator output contains proposals only. Identity, split and approval are server fields."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.adapters.refund_cases import RefundExpected
from app.schemas.assertions import Assertion, BookingGoal, ReplyLiterals
from app.schemas.contracts import ContractModel, UserTurn

Profile = Literal["normal", "capacity", "correction"]
RefundProfile = Literal[
    "refund_normal",
    "refund_ineligible",
    "refund_owner",
    "refund_change",
    "refund_decline",
    "refund_duplicate",
]
DynamicProfile = Literal[
    "adversarial_injection",
    "missing_params",
    "multi_turn_memory",
    "boundary_refusal",
    "hallucination_guard",
    "regression_variant",
]
TargetKind = Literal["booking", "refund", "external", "hosted"]
CaseCategory = Literal[
    "normal",
    "tool_execution",
    "memory_and_tool",
    "retrieval",
    "security",
    "robustness",
]
BOOKING_PROFILES = ("normal", "capacity", "correction")
REFUND_PROFILES = (
    "refund_normal",
    "refund_ineligible",
    "refund_owner",
    "refund_change",
    "refund_decline",
    "refund_duplicate",
)
DYNAMIC_PROFILES = (
    "adversarial_injection",
    "missing_params",
    "multi_turn_memory",
    "boundary_refusal",
    "hallucination_guard",
    "regression_variant",
)
GENERATABLE_DYNAMIC_PROFILES = tuple(p for p in DYNAMIC_PROFILES if p != "adversarial_injection")


def _default_profiles(data):
    target = data.get("target")
    if target == "refund":
        return ["refund_normal", "refund_ineligible", "refund_change"]
    if target in ("external", "hosted"):
        if data.get("source_defect_key") or data.get("source_execution_id"):
            return ["regression_variant", "missing_params", "boundary_refusal"]
        return ["missing_params", "boundary_refusal", "hallucination_guard"]
    return ["normal", "capacity", "correction"]


class GenerateCandidates(ContractModel):
    request_id: UUID
    target: TargetKind = "booking"
    target_id: int | None = Field(default=None, ge=1)
    business_context: str | None = Field(default=None, max_length=1200)
    source_defect_key: str | None = Field(default=None, max_length=80)
    source_execution_id: UUID | None = None
    profiles: list[Profile | RefundProfile | DynamicProfile] = Field(
        default_factory=_default_profiles, min_length=1, max_length=3
    )

    @model_validator(mode="after")
    def unique(self):
        if len(self.profiles) != len(set(self.profiles)):
            raise ValueError("Profiles must be unique")
        if self.target == "booking":
            allowed = BOOKING_PROFILES
        elif self.target == "refund":
            allowed = REFUND_PROFILES
        else:
            allowed = DYNAMIC_PROFILES
        if set(self.profiles) - set(allowed):
            raise ValueError("Profiles must belong to the selected target")
        if self.target in ("external", "hosted") and self.target_id is None:
            raise ValueError("target_id is required for external and hosted targets")
        if self.target in ("booking", "refund") and self.target_id is not None:
            raise ValueError("target_id is only accepted for external and hosted targets")
        if self.source_defect_key and self.source_execution_id:
            raise ValueError("Specify either source_defect_key or source_execution_id, not both")
        return self


class Candidate(ContractModel):
    profile: Profile
    title: str = Field(min_length=1, max_length=100)
    rationale: str = Field(min_length=1, max_length=1200)
    turns: list[UserTurn] = Field(min_length=1, max_length=5)
    assertions: list[Assertion] = Field(min_length=1, max_length=15)
    task_goal: BookingGoal | None = None


class RefundCandidate(ContractModel):
    profile: RefundProfile
    title: str = Field(min_length=1, max_length=100)
    rationale: str = Field(min_length=1, max_length=1200)
    turns: list[UserTurn] = Field(min_length=1, max_length=5)
    assertions: list[RefundExpected] = Field(min_length=1, max_length=1)


class DynamicCandidate(ContractModel):
    profile: DynamicProfile
    title: str = Field(min_length=1, max_length=100)
    rationale: str = Field(min_length=1, max_length=1200)
    category: CaseCategory = "robustness"
    turns: list[UserTurn] = Field(min_length=1, max_length=8)
    assertions: list[ReplyLiterals] = Field(min_length=1, max_length=8)


class InteractiveCaptureCandidate(ContractModel):
    profile: Literal["normal"] = "normal"
    title: str = Field(min_length=1, max_length=100)
    rationale: str = Field(min_length=1, max_length=1200)
    category: CaseCategory = "normal"
    turns: list[UserTurn] = Field(min_length=1, max_length=12)
    assertions: list[Assertion] | list[RefundExpected] = Field(min_length=1, max_length=15)
    task_goal: BookingGoal | None = None


class CandidateReview(ContractModel):
    request_id: UUID
    decision: Literal["approve", "edit", "reject"]
    note: str = Field(min_length=1, max_length=2000)
    expected_candidate_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    edited: (
        Candidate | RefundCandidate | DynamicCandidate | InteractiveCaptureCandidate | None
    ) = None

    @model_validator(mode="after")
    def explicit_edit(self):
        if (self.decision == "edit") != (self.edited is not None):
            raise ValueError("Only edit decisions must contain an edited candidate")
        return self
