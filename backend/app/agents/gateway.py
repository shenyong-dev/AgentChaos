"""One DeepSeek streaming boundary with real usage and sanitized observable evidence."""

import asyncio
import json
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path

import httpx
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    message_chunk_to_message,
    messages_to_dict,
)
from langchain_deepseek import ChatDeepSeek
from langchain_openai import ChatOpenAI
from openai import (
    APIConnectionError,
    APITimeoutError,
    DefaultAsyncHttpxClient,
    DefaultHttpxClient,
    LengthFinishReasonError,
)

from app.agents.budget import AgentBudget, pricing_for
from app.agents.errors import AgentError
from app.core.config import PROJECT_ROOT, Settings
from app.core.model_probe import remember_success
from app.core.model_routing import (
    is_deepseek_base_url,
    normalize_base_url,
    resolve_role_config,
    valid_model_name,
)
from app.core.model_sources import (
    PersonalCallBudget,
    ResolvedModelRoute,
    build_pinned_clients,
    platform_route,
)
from app.hosted.provider import OPENAI_REASONING_MODEL

RETRYABLE_HTTP_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
CALL_SUMMARY_FIELDS = (
    "call_id",
    "role",
    "model_source",
    "provider",
    "provider_label",
    "billing",
    "key_suffix",
    "model_requested",
    "usage",
    "estimated_peak_microusd",
    "status",
    "elapsed_ms",
    "error_code",
)


def _is_retryable_provider_error(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    return not isinstance(exc, AgentError) and (
        isinstance(exc, (APIConnectionError, TimeoutError))
        or isinstance(status, int) and status in RETRYABLE_HTTP_STATUSES
    )


class _ThinkingDeepSeek(ChatDeepSeek):
    def _get_request_payload(self, input_, **kwargs):
        messages = self._convert_input(input_).to_messages()
        payload = super()._get_request_payload(messages, **kwargs)
        # The pinned LangChain serializer drops provider-specific assistant fields.
        for original, outgoing in zip(messages, payload["messages"], strict=True):
            reasoning = original.additional_kwargs.get("reasoning_content")
            if isinstance(original, AIMessage) and isinstance(reasoning, str):
                outgoing["reasoning_content"] = reasoning
        return payload


class _PersonalOpenAI(ChatOpenAI):
    personal_provider: str = "custom"

    def _get_request_payload(self, input_, **kwargs):
        payload = super()._get_request_payload(input_, **kwargs)
        if self.personal_provider != "openai":
            if "max_completion_tokens" in payload and "max_tokens" not in payload:
                payload["max_tokens"] = payload.pop("max_completion_tokens")
        elif re.match(r"^(?:gpt-[56](?:[.-]|$)|o\d)", self.model_name or ""):
            for message in payload.get("messages", []):
                if message.get("role") == "system":
                    message["role"] = "developer"
        return payload


def _open_gateway_clients(
    active_route, is_personal, base_url, remaining, effective_deadline, need_async
):
    if is_personal and active_route.provider == "custom":
        return build_pinned_clients(
            base_url,
            min(effective_deadline, time.monotonic() + remaining),
            need_async=need_async,
        )
    if is_personal:
        http_client = httpx.Client(
            transport=httpx.HTTPTransport(retries=0), follow_redirects=False, trust_env=False
        )
        async_client = (
            httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(retries=0),
                follow_redirects=False,
                trust_env=False,
            )
            if need_async
            else None
        )
        return http_client, async_client
    http_client = DefaultHttpxClient(follow_redirects=False)
    async_client = DefaultAsyncHttpxClient(follow_redirects=False) if need_async else None
    return http_client, async_client


class ModelGateway:
    def __init__(
        self,
        settings: Settings,
        budget: AgentBudget,
        *,
        audit_directory: Path | None = None,
        control=None,
        role="agent",
        authorize_call=None,
        route: ResolvedModelRoute | None = None,
    ):
        if role not in ("agent", "case_generator", "judge", "copilot"):
            raise ValueError("Unsupported role")
        self.settings, self.budget = settings, budget
        self.role = role
        resolved = resolve_role_config(settings, role)
        self.tier = resolved["tier"]
        self.model = resolved["model"]
        self.thinking = resolved["thinking"]
        self.max_output = resolved["max_output_tokens"]
        self.base_url = resolved["base_url"]
        self.max_retries = resolved["max_retries"]
        self.retry_backoff_base = 0.5
        self.audit_directory = audit_directory or PROJECT_ROOT / ".local/t04/model-calls"
        self.control = control
        self.authorize_call = authorize_call
        self.route = route
        self._scoped_route: ContextVar[ResolvedModelRoute | None] = ContextVar(
            f"gateway_route_{id(self)}", default=None
        )

    @contextmanager
    def use_route(self, route: ResolvedModelRoute | None):
        token = self._scoped_route.set(route)
        try:
            yield
        finally:
            self._scoped_route.reset(token)

    def _active_route(self) -> ResolvedModelRoute:
        scoped = self._scoped_route.get()
        if scoped is not None:
            return scoped
        if self.route is not None:
            return self.route
        default = platform_route(self.settings, self.role)
        # Preserve any test-time monkeypatched self.model / self.base_url / self.thinking.
        official = is_deepseek_base_url(self.base_url)
        return ResolvedModelRoute(
            source="platform",
            billing="platform",
            provider="deepseek" if official else "openai_compatible",
            provider_label=default.provider_label if official else "平台默认模型",
            model=self.model,
            base_url=self.base_url,
            thinking=self.thinking,
        )

    def invoke(
        self, messages, tools, *, deadline=None, tool_choice=None,
        max_attempts=None, authorize_attempt=None, on_delta=None,
    ):
        from contextlib import nullcontext

        from app.core.cloud import invocation_guard

        guard = (
            invocation_guard(self.budget.redis, self.settings, self.role)
            if self.settings.cloud_deployment_id
            else nullcontext()
        )
        with guard:
            return self._invoke(
                messages, tools, deadline=deadline, tool_choice=tool_choice,
                max_attempts=max_attempts, authorize_attempt=authorize_attempt,
                on_delta=on_delta,
            )

    def _write_audit(self, record, secret):
        self.audit_directory.mkdir(parents=True, exist_ok=True)
        path = self.audit_directory / f"{record['call_id']}.json"
        serialized = json.dumps(record, ensure_ascii=False, indent=2, default=str)
        escaped_secret = json.dumps(secret, ensure_ascii=False)[1:-1]
        if escaped_secret:
            serialized = serialized.replace(escaped_secret, "[REDACTED]")
        temporary = path.with_suffix(".tmp")
        temporary.write_text(serialized + "\n", encoding="utf-8")
        temporary.replace(path)

    def _invoke(
        self,
        messages: list[BaseMessage],
        tools: list[dict],
        *,
        deadline: float | None = None,
        tool_choice=None,
        max_attempts=None,
        authorize_attempt=None,
        on_delta=None,
    ) -> tuple[AIMessage, dict]:
        s = self.settings
        active_route = self._active_route()
        is_personal = active_route.source == "personal"
        active_budget = (
            PersonalCallBudget(getattr(self.budget, "redis", None))
            if is_personal
            else self.budget
        )
        from app.core.cloud import require_capacity

        require_capacity(s)
        if self.role == "copilot":
            copilot_window = (
                max(45, min(120, s.model_timeout_seconds))
                if not is_personal and active_route.thinking == "enabled"
                else 45
            )
            deadline = min(deadline or float("inf"), time.monotonic() + copilot_window)
        if is_personal:
            if active_route.secret_resolver is None:
                raise AgentError(
                    "hosted_key_missing",
                    "个人模型凭据不可用，请检查配置或手动切换为平台 DeepSeek。",
                    409,
                )
            base_url = active_route.base_url
            model_name = active_route.model
            thinking_mode = "disabled"
        else:
            if not s.deepseek_api_key.get_secret_value():
                raise AgentError("model_key_missing", "本地模型密钥未配置。", 503)
            model_name = active_route.model
            thinking_mode = active_route.thinking
            try:
                base_url = normalize_base_url(active_route.base_url, app_env=s.app_env)
            except ValueError:
                raise AgentError("model_config_invalid", "模型服务地址配置无效。", 400) from None
        if not valid_model_name(model_name):
            raise AgentError("model_config_invalid", "模型名称配置无效。", 400)
        effective_deadline = deadline if deadline is not None else time.monotonic() + 120
        request = {"messages": messages_to_dict(messages), "tools": tools}
        if self.role == "judge" or self.role == "copilot" and not tools:
            request["response_format"] = {"type": "json_object"}
        request_bytes = len(json.dumps(request, ensure_ascii=False, default=str).encode())
        prior_attempts: list[dict] = []
        last_record = None
        backoff = None
        attempts = self.max_retries + 1
        if max_attempts is not None:
            attempts = min(attempts, max_attempts)
        if attempts <= 0:
            raise AgentError("model_attempt_limit", "本轮模型请求次数已达上限。", 429)
        official = not is_personal and is_deepseek_base_url(base_url)
        personal_deepseek = is_personal and active_route.provider == "deepseek"
        personal_reasoning = personal_deepseek and "reasoner" in model_name.lower()
        extra_body = (
            {"thinking": {"type": thinking_mode}}
            if not is_personal and (official or thinking_mode == "enabled")
            else {"thinking": {"type": "enabled" if personal_reasoning else "disabled"}}
            if personal_deepseek
            else None
        )
        for attempt in range(attempts):
            try:
                retry_at = time.monotonic() + (backoff or 0.0)
                while backoff is not None:
                    if self.control:
                        self.control.check()
                    left = retry_at - time.monotonic()
                    if left <= 0:
                        break
                    time.sleep(min(0.1, left))
                if time.monotonic() >= effective_deadline:
                    raise AgentError("agent_deadline", "本轮对话达到总时限。", 504)
                if self.control:
                    self.control.check()
                if authorize_attempt is not None:
                    authorize_attempt()
                if self.authorize_call is not None:
                    self.authorize_call()
                secret = (
                    active_route.secret_resolver()
                    if is_personal and active_route.secret_resolver is not None
                    else s.deepseek_api_key.get_secret_value()
                )
                ticket = active_budget.reserve(request_bytes, self.max_output)
            except Exception as exc:
                if last_record is not None:
                    exc.agent_record = last_record
                raise
            record = {
                "call_id": ticket["call_id"],
                "role": self.role,
                "tier": "personal" if is_personal else self.tier,
                "model_source": active_route.source,
                "provider": active_route.provider,
                "provider_label": active_route.provider_label,
                "billing": active_route.billing,
                "connection_generation": active_route.connection_generation,
                "key_suffix": active_route.key_suffix,
                "base_url": base_url,
                "model_requested": model_name,
                "started_at": datetime.now(UTC).isoformat(),
                "thinking": thinking_mode,
                "request": request,
                "reservation_microusd": ticket["upper_microusd"],
                "pricing": (
                    {"billing": "personal", "source": "provider_account"}
                    if is_personal
                    else pricing_for(model_name, base_url)
                ),
                "chunks": [],
                "attempt_index": attempt + 1,
                "max_retries": attempts - 1,
                "prior_call_ids": [item["call_id"] for item in prior_attempts],
                "prior_attempts": list(prior_attempts),
                "model_requests": attempt + 1,
                "status": "reserved",
            }
            started = time.monotonic()
            try:
                self._write_audit(record, secret)
            except OSError:
                active_budget.unknown(ticket)
                error = AgentError("model_audit_unavailable", "审计记录无法保存，未发送请求。", 503)
                if last_record is not None:
                    error.agent_record = last_record
                raise error from None
            backoff = None
            http_client = None
            async_client = None
            provider_active = False
            try:
                if self.control:
                    self.control.check()
                remaining = min(s.model_timeout_seconds, effective_deadline - time.monotonic())
                if remaining <= 0:
                    raise AgentError("agent_deadline", "本轮对话达到总时限。", 504)
                http_client, async_client = _open_gateway_clients(
                    active_route,
                    is_personal,
                    base_url,
                    remaining,
                    effective_deadline,
                    self.role == "copilot",
                )
                if is_personal and active_route.provider != "deepseek":
                    openai_kwargs: dict = {
                        "model": model_name,
                        "api_key": secret,
                        "base_url": base_url,
                        "timeout": remaining,
                        "max_retries": 0,
                        "http_client": http_client,
                        "http_socket_options": (),
                        "personal_provider": active_route.provider,
                    }
                    if async_client is not None:
                        openai_kwargs["http_async_client"] = async_client
                    if (
                        active_route.provider == "openai"
                        and OPENAI_REASONING_MODEL.match(model_name)
                    ):
                        openai_kwargs["max_completion_tokens"] = self.max_output
                    else:
                        openai_kwargs["max_tokens"] = self.max_output
                    if self.role == "judge" or self.role == "copilot" and not tools:
                        openai_kwargs["model_kwargs"] = {
                            "response_format": {"type": "json_object"}
                        }
                    model = _PersonalOpenAI(**openai_kwargs)
                else:
                    client_kwargs = {
                        "model": model_name,
                        "api_key": secret,
                        "api_base": base_url,
                        "temperature": None,
                        "timeout": remaining,
                        # Always keep SDK retries disabled so every provider attempt reserves its
                        # own budget ticket and writes its own audit record in ModelGateway.
                        "max_retries": 0,
                        "max_tokens": self.max_output,
                        "http_client": http_client,
                    }
                    if async_client is not None:
                        client_kwargs["http_async_client"] = async_client
                    if extra_body is not None:
                        client_kwargs["extra_body"] = extra_body
                    if self.role == "judge" or self.role == "copilot" and not tools:
                        client_kwargs["response_format"] = {"type": "json_object"}
                    factory = (
                        _ThinkingDeepSeek
                        if (official and thinking_mode == "enabled") or personal_reasoning
                        else ChatDeepSeek
                    )
                    model = factory(**client_kwargs)
                bound = (
                    model.bind_tools(tools, **({"tool_choice": tool_choice} if tool_choice else {}))
                    if tools
                    else model
                )
                provider_active = True
                if self.role == "copilot":
                    combined = asyncio.run(
                        self._copilot_stream(
                            bound,
                            messages,
                            record,
                            min(effective_deadline, time.monotonic() + remaining),
                            getattr(model, "root_async_client", None),
                            on_delta=on_delta,
                        )
                    )
                else:
                    combined = None
                    stream = bound.stream(messages, stream_usage=True)
                    last_checked = 0.0
                    try:
                        for chunk in stream:
                            if self.control and time.monotonic() - last_checked >= 0.25:
                                self.control.check()
                                last_checked = time.monotonic()
                            if time.monotonic() > effective_deadline:
                                raise AgentError("agent_deadline", "本轮对话达到总时限。", 504)
                            record["chunks"].append(
                                {
                                    "content": chunk.content,
                                    "tool_call_chunks": chunk.tool_call_chunks,
                                    "usage": chunk.usage_metadata,
                                }
                            )
                            combined = chunk if combined is None else combined + chunk
                    finally:
                        stream.close()
                provider_active = False
                if combined is None:
                    raise AgentError("model_empty_stream", "模型未返回可观察输出。", 503)
                message = message_chunk_to_message(combined)
                metadata = message.response_metadata
                reasoning = message.additional_kwargs.get("reasoning_content")
                response_record = {
                    "content": message.content,
                    "tool_calls": message.tool_calls,
                    "invalid_tool_calls": message.invalid_tool_calls,
                    "model_returned": metadata.get("model_name") or metadata.get("model"),
                    "finish_reason": metadata.get("finish_reason"),
                    "id": message.id,
                }
                if isinstance(reasoning, str) and reasoning:
                    response_record["reasoning_content"] = reasoning
                record.update(
                    {
                        "response": response_record,
                        "usage": message.usage_metadata,
                        "provider_token_usage": metadata.get("token_usage"),
                    }
                )
                record["estimated_peak_microusd"] = active_budget.settle(
                    ticket, message.usage_metadata
                )
                if metadata.get("finish_reason") == "length":
                    raise AgentError(
                        "model_output_truncated", "模型输出达到上限，不能作为完整结果。", 503
                    )
                if self.role == "judge" and not message.content.strip():
                    raise AgentError("judge_blank_json", "裁判返回空白JSON，不自动重试。", 503)
                if (
                    not message.content
                    and not message.tool_calls
                    and not message.invalid_tool_calls
                ):
                    raise AgentError("model_empty_response", "模型没有返回内容或工具调用。", 503)
                record["status"] = "completed"
                if self.role == "agent" and not is_personal:
                    try:
                        remember_success(s, record)
                    except OSError:
                        record["local_observation_write"] = "unavailable"
                return message, record
            except Exception as exc:
                active_budget.unknown(ticket)
                http_status = getattr(exc, "status_code", None)
                record.update(
                    {
                        "status": "error",
                        "error_type": type(exc).__name__,
                        "http_status": http_status,
                    }
                )
                if isinstance(exc, AgentError):
                    record["error_code"] = exc.code
                    exc.agent_record = record
                    raise
                code = "model_service_error"
                status = 503
                message = (
                    "个人模型请求未完成，请核对个人模型配置或手动切换为平台 DeepSeek。"
                    if is_personal
                    else "模型请求未完成；未知用量保留预留。"
                )
                if "response" in record:
                    code, message = "budget_settlement_failed", "已收到模型回执，预算结算待核对。"
                elif isinstance(exc, LengthFinishReasonError):
                    code, message = "model_output_truncated", "模型输出达到上限，不能作为完整结果。"
                elif isinstance(exc, (APITimeoutError, TimeoutError)):
                    code, status = "model_timeout", 504
                elif is_personal and http_status in (401, 403):
                    code, status = "hosted_provider_credential", 409
                    message = (
                        "个人模型密钥无效或被厂商拒绝，请前往个人模型配置修复，"
                        "或手动切换为平台 DeepSeek。"
                    )
                elif is_personal and http_status == 402:
                    code, status = "hosted_provider_funds", 409
                    message = "个人模型账户余额不足，请充值或手动切换为平台 DeepSeek。"
                elif is_personal and http_status in (400, 404, 422):
                    code, status = "hosted_provider_rejected", 409
                    message = (
                        "个人模型拒绝了本次请求，请核对所选模型是否支持工具调用与流式输出，"
                        "或手动切换为平台 DeepSeek。"
                    )
                elif http_status == 429:
                    code = "hosted_provider_rate" if is_personal else "model_rate_limited"
                    if is_personal:
                        status = 429
                        message = "个人模型厂商触发限流，请稍后再试或手动切换为平台 DeepSeek。"
                record["error_code"] = code
                if provider_active and attempt + 1 < attempts and _is_retryable_provider_error(exc):
                    delay = min(self.retry_backoff_base * 2**attempt, 4.0)
                    if effective_deadline - time.monotonic() - delay >= 1.0:
                        record["retrying"] = True
                        record["retry_backoff_seconds"] = delay
                        backoff = delay
                if backoff is None:
                    error = AgentError(code, message, status)
                    error.agent_record = record
                    raise error from None
            finally:
                if http_client is not None:
                    http_client.close()
                if async_client is not None and not async_client.is_closed:
                    asyncio.run(async_client.aclose())
                record["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
                try:
                    self._write_audit(record, secret)
                except OSError:
                    error = AgentError(
                        "model_audit_unavailable", "本次回执无法保存，请核对原记录。", 503
                    )
                    error.agent_record = record
                    raise error from None
            last_record = record
            prior_attempts.append({key: record.get(key) for key in CALL_SUMMARY_FIELDS})

    async def _copilot_stream(
        self, bound, messages, record, deadline, client=None, *, on_delta=None
    ):
        # Cancel pending network reads and close this call's client before its loop ends.
        combined = None
        remaining = max(0, deadline - time.monotonic())
        try:
            async with asyncio.timeout(remaining):
                stream = bound.astream(messages, stream_usage=True)
                try:
                    async for chunk in stream:
                        if self.control:
                            self.control.check()
                        record["chunks"].append(
                            {
                                "content": chunk.content,
                                "tool_call_chunks": chunk.tool_call_chunks,
                                "usage": chunk.usage_metadata,
                            }
                        )
                        if (
                            on_delta is not None
                            and isinstance(chunk.content, str)
                            and chunk.content
                        ):
                            try:
                                on_delta(chunk.content)
                            except Exception:
                                pass
                        combined = chunk if combined is None else combined + chunk
                finally:
                    await stream.aclose()
        finally:
            if client is not None:
                await client.close()
        return combined
