"""Input contracts for personal Agent definitions, turns and test drafts."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.hosted.provider import OPERATORS
from app.schemas.assertions import ReplyLiterals

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
UserText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
MODEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,79}$"
MAX_TURNS = 12
MAX_TOKENS = 120_000


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConnectionChange(Strict):
    api_key: SecretStr
    provider: str = "deepseek"
    expected_generation: int = Field(ge=0)

    @field_validator("provider", mode="before")
    @classmethod
    def catalog_provider(cls, value):
        if not isinstance(value, str):
            raise ValueError("unknown operator")
        key = value.strip()
        if key in OPERATORS:
            return key
        for spec in OPERATORS.values():
            if spec["label"] == key:
                return spec["id"]
        raise ValueError("unknown operator")


class RevokeConnection(Strict):
    expected_generation: int = Field(ge=1)


class PublishVersion(Strict):
    target_id: int | None = Field(default=None, ge=1)
    name: Name
    system_prompt: UserText
    model: str = Field(pattern=MODEL_PATTERN)
    temperature: float = Field(default=0.2, ge=0, le=2, allow_inf_nan=False)
    max_output_tokens: int = Field(default=512, ge=64, le=2048)
    expected_generation: int | None = Field(default=None, ge=1)


class QuickTestVersion(Strict):
    model: str = Field(pattern=MODEL_PATTERN)
    expected_generation: int = Field(ge=1)


class SendTurn(Strict):
    request_id: UUID
    session_id: UUID
    version_id: int = Field(ge=1)
    text: UserText
    expected_turns: int = Field(ge=0, lt=MAX_TURNS)


class ReplyJson(Strict):
    type: Literal["reply_json_equals"]
    path: list[
        Annotated[str, Field(min_length=1, max_length=80)]
        | Annotated[int, Field(strict=True, ge=0, le=1000)]
    ] = Field(min_length=1, max_length=8)
    value: Annotated[str, Field(max_length=400)] | Annotated[int, Field(strict=True)] | bool | None


HostedAssertion = Annotated[ReplyLiterals | ReplyJson, Field(discriminator="type")]


class SaveCase(Strict):
    request_id: UUID
    version_id: int = Field(ge=1)
    title: Name
    turns: list[UserText] = Field(min_length=1, max_length=MAX_TURNS)
    assertions: list[HostedAssertion] = Field(min_length=1, max_length=12)
    source_session_id: UUID | None = None
    source_turn: int | None = Field(default=None, ge=1, le=MAX_TURNS)

    @model_validator(mode="after")
    def source_pair(self):
        if (self.source_session_id is None) != (self.source_turn is None):
            raise ValueError("Both source identifiers are required")
        return self
