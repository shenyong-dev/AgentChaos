from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.adapters.refund_cases import RefundExpected
from app.schemas.assertions import Assertion, ReplyLiterals
from app.schemas.cases import Candidate, CaseCategory
from app.schemas.contracts import UserTurn


class VerifiedReductionCandidate(Candidate):
    turns: list[UserTurn] = Field(min_length=1, max_length=50)
    assertions: list[Assertion] = Field(min_length=1, max_length=100)


class VerifiedRefundReductionCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: Literal["normal"] = "normal"
    title: str = Field(min_length=1, max_length=100)
    rationale: str = Field(min_length=1, max_length=1200)
    turns: list[UserTurn] = Field(min_length=1, max_length=50)
    assertions: list[RefundExpected] = Field(min_length=1, max_length=1)


class VerifiedDynamicReductionCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: Literal["regression_variant"] = "regression_variant"
    title: str = Field(min_length=1, max_length=100)
    rationale: str = Field(min_length=1, max_length=1200)
    category: CaseCategory = "robustness"
    turns: list[UserTurn] = Field(min_length=1, max_length=50)
    assertions: list[ReplyLiterals] = Field(min_length=1, max_length=30)


class ReductionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    repeats: Literal[1, 3] = 3
    strategy: Literal["legacy", "delta"] = "legacy"


class ReductionReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expected_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    keep: list[int] = Field(min_length=1, max_length=49)
    semantic_preserved: bool
    human_attestation: bool
    note: str = Field(min_length=1, max_length=2000)


class ReductionExecute(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expected_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    paid_attestation: bool


class ReductionStage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expected_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ReductionSuggest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expected_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ReductionRefine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expected_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
