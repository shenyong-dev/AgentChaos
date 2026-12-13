"""Input contracts for personal Agent definitions, turns and test drafts."""

import json
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.hosted.provider import OPERATORS
from app.schemas.assertions import ReplyLiterals

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
UserText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
MODEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}$"
MAX_TURNS = 12
MAX_TOKENS = 120_000
MAX_TOOL_ROUNDS = 2
MAX_RUN_REQUESTS = 120


def _normalize_operator(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("unknown operator")
    key = value.strip()
    if key in OPERATORS:
        return key
    for spec in OPERATORS.values():
        if spec["label"] == key:
            return spec["id"]
    raise ValueError("unknown operator")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ConnectionChange(Strict):
    api_key: SecretStr
    provider: str = "deepseek"
    expected_generation: int = Field(ge=0)
    base_url: str | None = Field(default=None, max_length=255)
    label: str | None = Field(default=None, max_length=64)

    @field_validator("provider", mode="before")
    @classmethod
    def catalog_provider(cls, value):
        normalized = _normalize_operator(value)
        if not normalized:
            raise ValueError("unknown operator")
        return normalized

    @model_validator(mode="after")
    def custom_fields(self):
        if self.provider == "custom":
            if not self.base_url or not self.base_url.strip():
                raise ValueError("Custom endpoint requires base_url")
            self.base_url = self.base_url.strip().rstrip("/")
        elif self.base_url is not None and self.base_url.strip():
            raise ValueError("base_url is only allowed for custom provider")
        else:
            self.base_url = None
        if self.label is not None:
            cleaned = self.label.strip()
            self.label = cleaned or None
        return self


class RevokeConnection(Strict):
    expected_generation: int = Field(ge=1)
    provider: str | None = None

    @field_validator("provider", mode="before")
    @classmethod
    def optional_provider(cls, value):
        return _normalize_operator(value)


class KnowledgeSnippet(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9._-]{1,40}$")
    title: Name
    content: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
    ]


class MockTool(Strict):
    name: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z0-9_-]{0,63}$")
    description: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
    ]
    parameters_schema: dict[str, JsonValue] = Field(
        default_factory=lambda: {"type": "object", "properties": {}}
    )
    mock_response: JsonValue = Field(default_factory=lambda: {"ok": True})

    @model_validator(mode="after")
    def bounded_sizes(self):
        if len(json.dumps(
            self.parameters_schema, ensure_ascii=False, allow_nan=False
        ).encode()) > 4096:
            raise ValueError("Tool parameters_schema exceeds 4 KB")
        if len(json.dumps(self.mock_response, ensure_ascii=False, allow_nan=False).encode()) > 4096:
            raise ValueError("Tool mock_response exceeds 4 KB")
        return self


class PublishVersion(Strict):
    target_id: int | None = Field(default=None, ge=1)
    name: Name
    system_prompt: UserText
    model: str = Field(pattern=MODEL_PATTERN)
    provider: str | None = None
    temperature: float = Field(default=0.2, ge=0, le=2, allow_inf_nan=False)
    max_output_tokens: int = Field(default=512, ge=64, le=2048)
    expected_generation: int | None = Field(default=None, ge=1)
    knowledge_snippets: list[KnowledgeSnippet] = Field(default_factory=list, max_length=10)
    mock_tools: list[MockTool] = Field(default_factory=list, max_length=8)

    @field_validator("provider", mode="before")
    @classmethod
    def optional_provider(cls, value):
        return _normalize_operator(value)

    @model_validator(mode="after")
    def unique_and_bounded_extras(self):
        snippet_ids = [s.id for s in self.knowledge_snippets]
        if len(snippet_ids) != len(set(snippet_ids)):
            raise ValueError("Duplicate knowledge snippet id")
        if sum(len(s.content.encode()) for s in self.knowledge_snippets) > 12_288:
            raise ValueError("Total knowledge snippets exceed 12 KB")
        tool_names = [t.name for t in self.mock_tools]
        if len(tool_names) != len(set(tool_names)):
            raise ValueError("Duplicate mock tool name")
        return self


class QuickTestVersion(Strict):
    model: str = Field(pattern=MODEL_PATTERN)
    expected_generation: int = Field(ge=1)
    provider: str | None = None

    @field_validator("provider", mode="before")
    @classmethod
    def optional_provider(cls, value):
        return _normalize_operator(value)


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
