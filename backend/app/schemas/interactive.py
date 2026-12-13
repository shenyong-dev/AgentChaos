"""Creation is idempotent and version-bound; trusted context is never accepted."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.model_sources import ModelRouteRequest


class InteractionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    version_id: int = Field(ge=1)
    model_route: ModelRouteRequest | None = None


class InteractionUpgrade(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    expected_revision: int = Field(ge=0)
