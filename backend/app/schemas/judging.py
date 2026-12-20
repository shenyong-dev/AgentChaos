"""Strict reviewer input and untrusted judge output; no imported human approvals."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas.contracts import ContractModel

Support = Literal["supported", "contradicted", "insufficient"]
Explanation = Literal["reasonable", "unreasonable", "insufficient"]
JudgeMode = Literal["calibrated", "assistant"]
DimensionLabel = Literal["pass", "warn", "fail", "insufficient"]


class Rating(ContractModel):
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False, strict=True)
    reason: str = Field(min_length=1, max_length=1500)
    evidence_refs: list[str] = Field(min_length=1, max_length=10)


class SupportRating(Rating):
    label: Support


class ExplanationRating(Rating):
    label: Explanation


class Judgment(ContractModel):
    support: SupportRating
    explanation: ExplanationRating
    conclusion: Literal["acceptable", "problematic", "uncertain"]
    needs_review: bool = Field(strict=True)
    suspected_cause: str | None = Field(default=None, max_length=1000)


class RatingV2(Rating):
    """T17B permits an honest lack of citations only for an insufficient rating."""

    evidence_refs: list[str] = Field(min_length=0, max_length=10)


class SupportRatingV2(RatingV2):
    label: Support


class ExplanationRatingV2(RatingV2):
    label: Explanation


class JudgmentV2(Judgment):
    support: SupportRatingV2
    explanation: ExplanationRatingV2


class RubricDimension(ContractModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    name: str = Field(min_length=1, max_length=40)
    criteria: str = Field(min_length=1, max_length=300)


class AssistantDimensionRating(ContractModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    label: DimensionLabel
    score: int | None = Field(ge=1, le=5, strict=True)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False, strict=True)
    reason: str = Field(min_length=1, max_length=1500)
    evidence_refs: list[str] = Field(default_factory=list, max_length=10)
    issue_turn: int | None = Field(default=None, ge=1, le=200, strict=True)


class AssistantJudgment(ContractModel):
    dimensions: list[AssistantDimensionRating] = Field(min_length=1, max_length=6)
    suspected_cause: str | None = Field(default=None, max_length=1000)
    improvement_suggestion: str | None = Field(default=None, max_length=1000)


class RequestID(ContractModel):
    request_id: UUID


class ExecutionJudgeRequest(RequestID):
    mode: JudgeMode = "calibrated"
    calibration_batch_id: UUID | None = None
    rubric: list[RubricDimension] | None = Field(default=None, min_length=1, max_length=6)

    @model_validator(mode="after")
    def validate_mode_fields(self):
        if self.mode == "calibrated":
            if self.calibration_batch_id is None:
                raise ValueError("calibrated mode requires calibration_batch_id")
            if self.rubric is not None:
                raise ValueError("calibrated mode uses the frozen rubric")
        elif self.calibration_batch_id is not None:
            raise ValueError("assistant mode does not accept calibration_batch_id")
        if self.rubric:
            keys = [item.key for item in self.rubric]
            if len(keys) != len(set(keys)):
                raise ValueError("rubric dimension keys must be unique")
        return self


class RunAssistantJudgeRequest(RequestID):
    rubric: list[RubricDimension] | None = Field(default=None, min_length=1, max_length=6)
    max_executions: int = Field(default=10, ge=1, le=20, strict=True)
    only_failed: bool = False
    after_execution_id: UUID | None = None

    @model_validator(mode="after")
    def validate_rubric_keys(self):
        if self.rubric:
            keys = [item.key for item in self.rubric]
            if len(keys) != len(set(keys)):
                raise ValueError("rubric dimension keys must be unique")
        return self


class ExecutionJudgeReview(RequestID):
    support: Support
    explanation: Explanation
    note: str = Field(min_length=1, max_length=2000)
    ai_result_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class HumanLabel(RequestID):
    support: Support
    explanation: Explanation
    note: str = Field(min_length=1, max_length=2000)
    sample_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class SealLabels(RequestID):
    dataset_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    independent_from_judge: Literal[True]


class DisagreementReview(RequestID):
    support: Support
    explanation: Explanation
    note: str = Field(min_length=1, max_length=2000)
    original_label_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    ai_result_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ApproveLocalBatch(ContractModel):
    confirmed: Literal[True]
    cap_microusd: int = Field(gt=0, strict=True)
    labels_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
