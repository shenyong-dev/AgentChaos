"""Unified model source selection, personal credential routing and billing attribution.

Shared by Platform Copilot, Interactive Booking Agent and Interactive Refund Agent.
Never falls back silently from a failed/revoked personal key to the platform DeepSeek key.
"""

from __future__ import annotations

import re
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal
from uuid import uuid4

import httpcore
import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.core.model_routing import is_deepseek_base_url, resolve_role_config
from app.external.transport import PinnedBackend
from app.hosted import provider as hosted_provider
from app.hosted.provider import MODEL_ID, OPERATORS
from app.models import HostedConnection, User

_NON_CHAT_MODEL_RE = re.compile(
    r"(?:^|[-_/:])(embed|embedding|rerank|reranker|bge|text-embedding|tts|whisper|dall-e|imagen|"
    r"moderation|audio|realtime|transcribe|speech|veo|sora|flux|stable-diffusion|midjourney)"
    r"(?:$|[-_/:.])",
    re.I,
)

PERSONAL_SETUP_ROUTE = "/hosted-agents"
PLATFORM_SOURCE_LABEL = "平台 DeepSeek（免费）"


class ModelRouteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["platform", "personal"] = "platform"
    provider: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{1,31}$")
    model: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_fields(self):
        if self.source == "platform":
            if self.provider is not None or self.model is not None:
                raise ValueError("Platform model source does not accept provider or model.")
            return self
        if not self.provider or not self.model:
            raise ValueError("Personal model source requires provider and model.")
        if not MODEL_ID.fullmatch(self.model):
            raise ValueError("Personal model identifier format is invalid.")
        return self


@dataclass(frozen=True)
class ResolvedModelRoute:
    source: Literal["platform", "personal"]
    billing: Literal["platform", "personal"]
    provider: str
    provider_label: str
    model: str
    base_url: str
    thinking: str = "disabled"
    connection_label: str | None = None
    connection_generation: int | None = None
    key_suffix: str | None = None
    owner_id: int | None = None
    secret_resolver: Callable[[], str] | None = field(
        default=None, repr=False, compare=False, hash=False
    )

    def public_summary(self) -> dict:
        data: dict = {
            "source": self.source,
            "billing": self.billing,
            "provider": self.provider,
            "provider_label": self.provider_label,
            "model": self.model,
        }
        if self.source == "personal":
            data.update(
                {
                    "connection_label": self.connection_label,
                    "connection_generation": self.connection_generation,
                    "key_suffix": self.key_suffix,
                }
            )
        return data

    def continuation_record(self) -> dict:
        data = self.public_summary()
        if self.source == "personal" and self.provider == "custom":
            data["base_url"] = self.base_url
        return data

    def request_payload(self) -> dict:
        if self.source == "platform":
            return {"source": "platform"}
        return {"source": "personal", "provider": self.provider, "model": self.model}


class PersonalCallBudget:
    """Bounded per-call envelope for personal API keys; never touches platform Redis ledgers."""

    def __init__(self, redis, max_input_bytes: int = 256_000):
        self.redis = redis
        self.max_input_bytes = max_input_bytes

    def reserve(self, prompt_bytes: int, max_output: int) -> dict:
        _ = max_output
        if prompt_bytes > self.max_input_bytes:
            raise AgentError("model_input_too_large", "本轮模型输入超出安全上限。", 400)
        return {"call_id": str(uuid4()), "upper_microusd": None}

    def settle(self, ticket: dict, usage: dict | None):
        _ = (ticket, usage)
        return None

    def unknown(self, ticket: dict):
        _ = ticket
        return None


def compatible_provider(provider_id: str) -> tuple[bool, str | None]:
    if provider_id not in OPERATORS:
        return False, "不支持该个人模型商。"
    if provider_id == "anthropic":
        return (
            False,
            "该入口需要 OpenAI 兼容的工具调用、流式与结构化输出能力，暂不支持 Claude 个人连接。",
        )
    return True, None


def filter_chat_models(models: list[str] | None) -> list[str]:
    if not models:
        return []
    return [
        item
        for item in models
        if isinstance(item, str)
        and MODEL_ID.fullmatch(item)
        and not _NON_CHAT_MODEL_RE.search(item)
    ]


def platform_route(settings, role: str) -> ResolvedModelRoute:
    resolved = resolve_role_config(settings, role)
    base_url = resolved["base_url"]
    official = is_deepseek_base_url(base_url)
    return ResolvedModelRoute(
        source="platform",
        billing="platform",
        provider="deepseek" if official else "openai_compatible",
        provider_label="DeepSeek" if official else "平台默认模型",
        model=resolved["model"],
        base_url=base_url,
        thinking=resolved["thinking"],
    )


def normalize_saved_route(raw: dict | None, settings, role: str) -> dict:
    if isinstance(raw, dict) and raw.get("source") in {"platform", "personal"}:
        if raw["source"] == "platform":
            default = platform_route(settings, role).public_summary()
            return {
                "source": "platform",
                "billing": "platform",
                "provider": raw.get("provider") or default["provider"],
                "provider_label": raw.get("provider_label") or default["provider_label"],
                "model": raw.get("model") or default["model"],
            }
        spec = OPERATORS.get(str(raw.get("provider") or ""), {})
        return {
            "source": "personal",
            "billing": "personal",
            "provider": str(raw.get("provider") or ""),
            "provider_label": raw.get("provider_label") or spec.get("label") or "个人模型",
            "model": str(raw.get("model") or ""),
            "connection_label": raw.get("connection_label"),
            "connection_generation": raw.get("connection_generation"),
            "key_suffix": raw.get("key_suffix"),
        }
    return platform_route(settings, role).public_summary()


def model_options(
    engine,
    settings,
    owner: int | None,
    *,
    role: str,
    platform_available: bool,
    platform_reason: str = "",
) -> dict:
    default = platform_route(settings, role)
    personal_rows: list[dict] = []
    role_restricted = False
    if owner is not None and engine is not None:
        from app.hosted.service import connections as hosted_connections

        with Session(engine) as db:
            user = db.get(User, owner)
            if user is None or not user.enabled or user.role not in {"admin", "operator", "user"}:
                role_restricted = True
            else:
                rows = hosted_connections(db, owner)
                for row in rows:
                    if not row.ciphertext:
                        continue
                    ok, reason = compatible_provider(row.provider)
                    if ok and row.provider == "custom":
                        try:
                            hosted_provider.validate_custom_base_url(row.base_url, settings)
                        except AgentError:
                            ok = False
                            reason = "自定义模型地址不符合当前环境安全策略，请重新配置。"
                    spec = OPERATORS.get(row.provider, {})
                    models = filter_chat_models(row.models_json) if ok else []
                    personal_rows.append(
                        {
                            "provider": row.provider,
                            "provider_label": spec.get("label", row.provider),
                            "label": row.label,
                            "generation": row.generation,
                            "key_suffix": row.key_suffix if row.provider != "custom" else None,
                            "catalog": "discovered" if models else "manual",
                            "models": models,
                            "base_url": row.base_url if row.provider == "custom" else None,
                            "compatible": ok,
                            "incompatible_reason": reason,
                        }
                    )
    return {
        "default_source": "platform",
        "platform": {
            "source": "platform",
            "label": PLATFORM_SOURCE_LABEL,
            "provider": default.provider,
            "provider_label": default.provider_label,
            "model": default.model,
            "billing": "platform",
            "available": bool(platform_available),
            "reason": platform_reason if not platform_available else "",
        },
        "personal": {
            "available": any(item["compatible"] for item in personal_rows),
            "setup_route": None if role_restricted else PERSONAL_SETUP_ROUTE,
            "role_restricted": role_restricted,
            "connections": personal_rows,
        },
    }


def _load_active_personal_connection(
    engine,
    settings,
    owner: int,
    provider_id: str,
    *,
    expected_generation: int | None = None,
    expected_base_url: str | None = None,
) -> tuple[HostedConnection, str, str]:
    with Session(engine) as db:
        user = db.get(User, owner)
        if user is None or not user.enabled:
            raise AgentError("account_disabled", "当前账号不可发起模型调用。", 403)
        if user.role not in {"admin", "operator", "user"}:
            raise AgentError("hosted_role_required", "当前角色无法使用个人模型连接。", 403)
        row = db.scalar(
            select(HostedConnection).where(
                HostedConnection.owner_id == owner,
                HostedConnection.provider == provider_id,
            )
        )
        if row is None or not row.ciphertext:
            raise AgentError(
                "hosted_key_missing",
                "未找到可用的个人模型连接，请修复个人模型配置或手动切换为平台 DeepSeek。",
                409,
            )
        if expected_generation is not None and row.generation != expected_generation:
            raise AgentError(
                "hosted_key_changed",
                "原请求使用的个人密钥已更新，请检查配置后发起新请求，或手动切换为平台 DeepSeek。",
                409,
            )
        resolved_base = hosted_provider._resolve_base_url(row.provider, row.base_url, settings)
        if expected_base_url is not None and resolved_base != expected_base_url:
            raise AgentError(
                "hosted_key_changed",
                "原请求使用的自定义模型地址已变化，请发起新请求或手动切换为平台 DeepSeek。",
                409,
            )
        from app.hosted.service import key_for

        secret = key_for(settings, row)
        db.expunge(row)
        return row, resolved_base, secret


def resolve_model_route(
    engine,
    settings,
    owner: int,
    requested: ModelRouteRequest | dict | None,
    *,
    role: str,
    expected_generation: int | None = None,
    expected_base_url: str | None = None,
) -> ResolvedModelRoute:
    if requested is None:
        return platform_route(settings, role)
    req = (
        requested
        if isinstance(requested, ModelRouteRequest)
        else ModelRouteRequest.model_validate(requested)
    )
    if req.source == "platform":
        return platform_route(settings, role)
    assert req.provider is not None and req.model is not None
    ok, reason = compatible_provider(req.provider)
    if not ok:
        raise AgentError(
            "model_source_incompatible", reason or "所选个人模型商暂不支持该入口。", 400
        )
    if _NON_CHAT_MODEL_RE.search(req.model):
        raise AgentError(
            "model_source_incompatible",
            "所选模型非对话模型，无法用于工具调用和对话，请选择对话模型。",
            400,
        )
    row, resolved_base, _ = _load_active_personal_connection(
        engine,
        settings,
        owner,
        req.provider,
        expected_generation=expected_generation,
        expected_base_url=expected_base_url,
    )
    spec = OPERATORS[row.provider]
    pinned_gen = row.generation
    pinned_base = resolved_base

    def _decrypt_fresh() -> str:
        _, _, fresh_secret = _load_active_personal_connection(
            engine,
            settings,
            owner,
            row.provider,
            expected_generation=pinned_gen,
            expected_base_url=pinned_base if row.provider == "custom" else None,
        )
        return fresh_secret

    return ResolvedModelRoute(
        source="personal",
        billing="personal",
        provider=row.provider,
        provider_label=spec["label"],
        model=req.model,
        base_url=resolved_base,
        thinking="disabled",
        connection_label=row.label,
        connection_generation=pinned_gen,
        key_suffix=row.key_suffix if row.provider != "custom" else None,
        owner_id=owner,
        secret_resolver=_decrypt_fresh,
    )


def route_request_from_saved(
    saved: dict | None,
) -> tuple[ModelRouteRequest, int | None, str | None]:
    if not isinstance(saved, dict) or saved.get("source") != "personal":
        return ModelRouteRequest(source="platform"), None, None
    req = ModelRouteRequest(
        source="personal",
        provider=saved.get("provider"),
        model=saved.get("model"),
    )
    gen = saved.get("connection_generation")
    base_url = saved.get("base_url") if saved.get("provider") == "custom" else None
    return (
        req,
        gen if isinstance(gen, int) else None,
        base_url if isinstance(base_url, str) else None,
    )


def verify_continuation_route(
    saved: dict | None,
    requested: ModelRouteRequest | dict | None,
) -> tuple[ModelRouteRequest, int | None, str | None]:
    """Ensure resume/retry/decision follows the original tool-chain route."""
    expected_req, expected_gen, expected_base = route_request_from_saved(saved)
    if requested is not None:
        req = (
            requested
            if isinstance(requested, ModelRouteRequest)
            else ModelRouteRequest.model_validate(requested)
        )
        if (req.source, req.provider, req.model) != (
            expected_req.source,
            expected_req.provider,
            expected_req.model,
        ):
            raise AgentError(
                "model_route_mismatch",
                "继续当前确认或失败恢复须沿用原请求的模型来源，请先完成/取消或开启新轮次后再切换。",
                409,
            )
    return expected_req, expected_gen, expected_base


class _AsyncDeadlineStream(httpcore.AsyncNetworkStream):
    def __init__(self, stream: httpcore.AsyncNetworkStream, deadline: float):
        self.stream, self.deadline = stream, deadline

    def _remaining(self, timeout: float | None) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise httpcore.ReadTimeout("Personal model request deadline reached")
        return min(left, timeout) if timeout is not None else left

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self.stream.read(max_bytes, timeout=self._remaining(timeout))

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self.stream.write(buffer, timeout=self._remaining(timeout))

    async def aclose(self) -> None:
        await self.stream.aclose()

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        tls_stream = await self.stream.start_tls(
            ssl_context, server_hostname=server_hostname, timeout=self._remaining(timeout)
        )
        return _AsyncDeadlineStream(tls_stream, self.deadline)

    def get_extra_info(self, info: str):
        return self.stream.get_extra_info(info)


class AsyncPinnedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, hostname: str, port: int, ip: str, deadline: float):
        self.hostname, self.port, self.ip, self.deadline = hostname, port, ip, deadline
        self.backend = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ) -> httpcore.AsyncNetworkStream:
        if host != self.hostname or port != self.port:
            raise httpcore.ConnectError("Unregistered origin")
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise httpcore.ConnectTimeout("Personal model request deadline reached")
        stream = await self.backend.connect_tcp(
            self.ip, port, min(timeout or left, left), local_address, socket_options
        )
        return _AsyncDeadlineStream(stream, self.deadline)

    async def sleep(self, seconds: float) -> None:
        await self.backend.sleep(seconds)


def build_pinned_clients(
    base_url: str, deadline: float, *, need_async: bool = False
) -> tuple[httpx.Client, httpx.AsyncClient | None]:
    """Resolve DNS once and pin sync/async httpx clients to the validated IP with TLS SNI."""
    host, port, ip = hosted_provider._custom_destination(base_url, deadline)
    sync_transport = httpx.HTTPTransport(retries=0)
    sync_transport._pool = httpcore.ConnectionPool(
        ssl_context=ssl.create_default_context(),
        retries=0,
        network_backend=PinnedBackend(host, port, ip, deadline),
    )
    sync_client = httpx.Client(
        transport=sync_transport,
        follow_redirects=False,
        trust_env=False,
    )
    async_client = None
    if need_async:
        async_transport = httpx.AsyncHTTPTransport(retries=0)
        async_transport._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            retries=0,
            network_backend=AsyncPinnedBackend(host, port, ip, deadline),
        )
        async_client = httpx.AsyncClient(
            transport=async_transport,
            follow_redirects=False,
            trust_env=False,
        )
    return sync_client, async_client
