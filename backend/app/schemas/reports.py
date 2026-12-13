from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ExportReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expires_hours: int = Field(default=24, ge=1, le=168)


class DefectReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expected_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision: Literal["confirmed", "rejected", "fixed", "verified"]
    note: str = Field(min_length=1, max_length=4000)
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    fixed_version_id: int | None = Field(default=None, ge=1)
    verification_execution_id: UUID | None = None
    human_attestation: Literal[True]


class RunRetrospectiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID


class CompareRetrospectiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    left: UUID
    right: UUID
    mode: Literal["version", "fault"] = "version"


ClusterCategory = Literal[
    "prompt_rule",
    "tool_validation",
    "state_machine",
    "fault_handling",
    "safety_boundary",
    "data_or_retrieval",
    "environment_or_unknown",
]
FixLayer = Literal["prompt", "tool", "state_machine", "test_case", "configuration"]


class FailureCluster(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    title: str = Field(min_length=2, max_length=120)
    severity: Literal["high", "medium", "low"]
    category: ClusterCategory
    summary: str = Field(min_length=4, max_length=600)
    execution_ids: list[str] = Field(min_length=1, max_length=30)
    sample_turn: int | None = Field(default=None, ge=1, le=200)
    evidence_refs: list[str] = Field(min_length=1, max_length=10)


class ActionableFix(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    layer: FixLayer
    title: str = Field(min_length=2, max_length=120)
    recommendation: str = Field(min_length=4, max_length=600)
    related_cluster_indices: list[int] = Field(default_factory=list, max_length=8)
    suggested_case_focus: str | None = Field(default=None, max_length=240)


class RunRetrospectiveModelOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    headline: str = Field(min_length=4, max_length=240)
    clusters: list[FailureCluster] = Field(max_length=8)
    fixes: list[ActionableFix] = Field(max_length=6)
    caveats: list[Annotated[str, Field(min_length=2, max_length=300)]] = Field(
        max_length=6
    )


class CompareRetrospectiveModelOutput(RunRetrospectiveModelOutput):
    regression_summary: str = Field(min_length=4, max_length=600)
