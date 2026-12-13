"""Bounded model transport using only the supplied personal key."""

import ipaddress
import json
import re
import ssl
import zlib
from contextlib import contextmanager
from time import monotonic
from urllib.parse import urlsplit, urlunsplit

import httpcore
import httpx
from dns.exception import DNSException
from dns.resolver import resolve_name

from app.agents.errors import AgentError
from app.external.registry import dev_direct_ip
from app.external.transport import PinnedBackend, bounded_chunks, decode_json

MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")
OPENAI_REASONING_MODEL = re.compile(r"^(?:gpt-[56](?:[.-]|$)|o[1-9](?:-|$))")
ANTHROPIC_VERSION = "2023-06-01"
REPLY_BYTES = 12_000
TIMEOUT = 35
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]*[a-z0-9])?")
OPERATORS = {
    "deepseek": {
        "id": "deepseek",
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "thinking": True,
    },
    "openai": {
        "id": "openai",
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
    },
    "anthropic": {
        "id": "anthropic",
        "label": "Claude",
        "base_url": "https://api.anthropic.com/v1",
    },
    "gemini": {
        "id": "gemini",
        "label": "Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
    },
    "dashscope": {
        "id": "dashscope",
        "label": "阿里云百炼",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    },
    "moonshot": {
        "id": "moonshot",
        "label": "Moonshot",
        "base_url": "https://api.moonshot.cn/v1",
    },
    "zhipu": {
        "id": "zhipu",
        "label": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
    },
    "volcengine": {
        "id": "volcengine",
        "label": "火山方舟",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
    },
    "siliconflow": {
        "id": "siliconflow",
        "label": "硅基流动",
        "base_url": "https://api.siliconflow.cn/v1",
    },
    "custom": {
        "id": "custom",
        "label": "自定义 OpenAI 兼容",
        "base_url": "",
        "custom_endpoint": True,
    },
}
ERRORS = {
    "hosted_provider_credential": ("模型商拒绝该密钥，请在个人模型连接中更新。", 409),
    "hosted_provider_funds": ("个人模型账户余额不足。", 409),
    "hosted_provider_rate": ("模型商限制了调用频率。", 429),
    "hosted_provider_rejected": ("模型商拒绝了请求，请核对模型及输入。", 409),
    "hosted_receipt_unknown": ("未取得可核对的模型回执，原请求可能已产生用量。", 503),
    "hosted_provider_unavailable": ("暂时无法核对该模型商的连接。", 503),
    "hosted_model_catalog_unavailable": ("模型商未提供可读取的模型目录。", 409),
    "hosted_base_url_invalid": ("自定义模型地址无效或不符合当前环境安全策略。", 400),
}


def dev_direct_enabled(settings=None):
    return bool(
        settings
        and settings.app_env in {"development", "test"}
        and not settings.cloud_deployment_id
    )


def _public_ip(ip):
    return (
        ip.is_global and not ip.is_multicast and not ip.is_reserved
        and (ip.version == 4 or ip.ipv4_mapped is None)
    )


def validate_custom_base_url(value, settings=None):
    if not isinstance(value, str):
        raise error("hosted_base_url_invalid")
    raw = value.strip().rstrip("/")
    if not raw or len(raw) > 255 or any(ch.isspace() or not ch.isprintable() for ch in raw):
        raise error("hosted_base_url_invalid")
    try:
        parsed = urlsplit(raw)
        scheme = parsed.scheme
        host = (parsed.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        port = parsed.port
    except (UnicodeError, ValueError):
        raise error("hosted_base_url_invalid") from None
    if (
        not host or scheme not in {"https", "http"} or port == 0
        or any(ch in raw for ch in "@?#\\%")
        or not re.fullmatch(r"[A-Za-z0-9._~/-]*", parsed.path)
        or any(segment in (".", "..") for segment in parsed.path.split("/"))
    ):
        raise error("hosted_base_url_invalid")
    direct = dev_direct_ip(host)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if direct is not None:
        allowed = dev_direct_enabled(settings)
    elif ip is not None:
        allowed = scheme == "https" and _public_ip(ip)
    else:
        allowed = scheme == "https" and DOMAIN.fullmatch(host) and not host.endswith(
            (".local", ".internal", ".localhost", ".home", ".lan", ".test")
        )
    if not allowed:
        raise error("hosted_base_url_invalid")
    authority = f"[{host}]" if ip is not None and ip.version == 6 else host
    if port is not None and port != (443 if scheme == "https" else 80):
        authority += f":{port}"
    return urlunsplit((scheme, authority, parsed.path, "", ""))


def error(code):
    return AgentError(code, *ERRORS[code])


def operator(name):
    spec = OPERATORS.get(name)
    if spec is None:
        raise error("hosted_provider_rejected")
    return spec


def catalog():
    return [
        {
            "id": spec["id"],
            "label": spec["label"],
            "origin": urlsplit(spec["base_url"]).netloc if spec["base_url"] else "自定义地址",
            "endpoint": spec["base_url"],
            "custom_endpoint": bool(spec.get("custom_endpoint")),
        }
        for spec in OPERATORS.values()
    ]


def _resolve_base_url(operator_id, base_url, settings):
    spec = operator(operator_id)
    if spec.get("custom_endpoint"):
        return validate_custom_base_url(base_url, settings)
    if base_url:
        raise error("hosted_base_url_invalid")
    return spec["base_url"]


def _custom_destination(url, deadline):
    parsed = urlsplit(url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if direct := dev_direct_ip(host):
        return host, port, str(direct)
    try:
        addresses = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise error("hosted_provider_unavailable")
            resolved = resolve_name(host + ".", lifetime=min(3.0, remaining), search=False)
            addresses = {ipaddress.ip_address(raw) for raw in resolved.addresses()}
        except (DNSException, ValueError):
            raise error("hosted_provider_unavailable") from None
    if not addresses or any(not _public_ip(ip) for ip in addresses):
        raise error("hosted_base_url_invalid")
    return host, port, str(min(addresses, key=lambda ip: (ip.version, int(ip))))


@contextmanager
def _stream(url, method, headers, body, timeout, deadline, *, custom):
    if custom:
        host, port, ip = _custom_destination(url, deadline)
        raw = (
            json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
            if body is not None else b""
        )
        with (
            httpcore.ConnectionPool(
                ssl_context=ssl.create_default_context(), retries=0,
                network_backend=PinnedBackend(host, port, ip, deadline),
            ) as pool,
            pool.stream(method, url, headers=headers, content=raw) as response,
        ):
            yield response.status, httpx.Headers(response.headers), response.iter_stream()
        return
    with (
        httpx.Client(
            timeout=httpx.Timeout(min(timeout, 10), connect=min(timeout, 5)),
            trust_env=False, follow_redirects=False, transport=httpx.HTTPTransport(retries=0),
        ) as client,
        client.stream(method, url, headers=headers, json=body) as response,
    ):
        yield response.status_code, response.headers, response.iter_raw()


def request(
    path,
    key,
    operator_id,
    *,
    body=None,
    timeout=TIMEOUT,
    base_url=None,
    settings=None,
):
    resolved_base = _resolve_base_url(operator_id, base_url, settings)
    headers = {"Accept-Encoding": "gzip, identity", "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    if operator_id == "anthropic":
        headers.update({"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION})
    elif key:
        headers["Authorization"] = f"Bearer {key}"
    deadline = monotonic() + timeout
    try:
        with _stream(
            resolved_base + path, "GET" if body is None else "POST",
            headers, body, timeout, deadline, custom=operator_id == "custom",
        ) as (status, response_headers, chunks):
            if status in (401, 403):
                raise error("hosted_provider_credential")
            if status == 402:
                raise error("hosted_provider_funds")
            if status == 429:
                raise error("hosted_provider_rate")
            if body is None and status in (404, 405, 501):
                raise error("hosted_model_catalog_unavailable")
            if status in (400, 404, 422):
                raise error("hosted_provider_rejected")
            if status != 200:
                raise ValueError("unexpected status")
            encoding = response_headers.get("content-encoding", "identity").strip().lower()
            if encoding not in {"identity", "", "gzip"}:
                raise ValueError("unexpected content encoding")
            return decode_json(b"".join(bounded_chunks(
                chunks, deadline, 256_000, gzipped=encoding == "gzip",
            )))
    except (
        httpcore.NetworkError, httpcore.TimeoutException, httpcore.ProtocolError, httpx.HTTPError,
        OSError, RecursionError, ValueError, zlib.error,
    ):
        raise error(
            "hosted_provider_unavailable" if body is None else "hosted_receipt_unknown"
        ) from None


def models(key, operator_id="deepseek", *, base_url=None, settings=None):
    data = request(
        "/models", key, operator_id, base_url=base_url, settings=settings
    )
    entries = data.get("data") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise error("hosted_provider_unavailable")
    result = sorted(
        {
            entry["id"]
            for entry in entries
            if isinstance(entry, dict)
            and isinstance(entry.get("id"), str)
            and MODEL_ID.fullmatch(entry["id"])
        }
    )
    if not result:
        raise error("hosted_provider_unavailable")
    return result[:100]


def sampling_temperature(operator_id, model, value):
    if operator_id == "anthropic" or (
        operator_id == "openai" and OPENAI_REASONING_MODEL.match(model)
    ):
        return None
    return value


def _checked_calls(calls):
    if not 1 <= len(calls) <= 8 or any(
        not isinstance(call["id"], str) or not 0 < len(call["id"]) <= 120
        or not isinstance(call["name"], str) or not 0 < len(call["name"]) <= 64
        or not isinstance(call["arguments"], dict)
        or len(json.dumps(call["arguments"], ensure_ascii=False).encode()) > 4096
        for call in calls
    ):
        raise ValueError("Invalid tool call")
    if len({call["id"] for call in calls}) != len(calls):
        raise ValueError("Duplicate tool call")
    return calls


def complete(
    key,
    version,
    messages,
    timeout,
    *,
    base_url=None,
    settings=None,
    tools=None,
):
    operator_id = version.get("provider", "deepseek")
    spec = operator(operator_id)
    model = version["model_requested"]
    anthropic = operator_id == "anthropic"
    limit = version["hosted"]["max_output_tokens"]
    payload = {
        "model": model,
        "messages": messages,
        "max_completion_tokens" if operator_id == "openai" else "max_tokens": limit,
        "stream": False,
    }
    temperature = sampling_temperature(operator_id, model, version["hosted"]["temperature"])
    if temperature is not None:
        payload["temperature"] = temperature
    if anthropic:
        system = "\n\n".join(
            message["content"]
            for message in messages
            if message["role"] == "system" and isinstance(message.get("content"), str)
        )
        if system:
            payload["system"] = system
        payload["messages"] = [message for message in messages if message["role"] != "system"]
        if tools:
            payload["tools"] = [
                {
                    "name": t["name"],
                    "description": t["description"],
                    "input_schema": t.get("parameters_schema")
                    or {"type": "object", "properties": {}},
                }
                for t in tools
            ]
    else:
        if operator_id == "openai" and OPENAI_REASONING_MODEL.match(model):
            payload["messages"] = [
                {**message, "role": "developer"} if message["role"] == "system" else message
                for message in messages
            ]
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t.get("parameters_schema")
                        or {"type": "object", "properties": {}},
                    },
                }
                for t in tools
            ]
    if spec.get("thinking"):
        payload["thinking"] = {"type": "disabled"}
    result = request(
        "/messages" if anthropic else "/chat/completions",
        key,
        operator_id,
        timeout=timeout,
        body=payload,
        base_url=base_url,
        settings=settings,
    )
    if not isinstance(result, dict):
        raise error("hosted_receipt_unknown")
    tokens = usage(result, anthropic=anthropic)
    try:
        if anthropic:
            if result.get("stop_reason") == "tool_use" and tools:
                calls = [
                    {
                        "id": block["id"],
                        "name": block["name"],
                        "arguments": block["input"],
                    }
                    for block in result.get("content", [])
                    if isinstance(block, dict) and block.get("type") == "tool_use"
                ]
                if calls:
                    return {
                        "status": "tool_calls",
                        "tool_calls": _checked_calls(calls),
                        "content_blocks": result["content"],
                        "usage": tokens,
                    }
            finish = {
                "end_turn": "stop",
                "stop_sequence": "stop",
                "max_tokens": "length",
                "model_context_window_exceeded": "length",
                "refusal": "content_filter",
            }.get(result["stop_reason"])
            answer = "".join(
                block["text"] for block in result["content"] if block["type"] == "text"
            )
        else:
            choice = result["choices"][0]
            message = choice["message"]
            raw_calls = message.get("tool_calls")
            if tools and isinstance(raw_calls, list) and raw_calls:
                calls = []
                for item in raw_calls:
                    fn = item.get("function") if isinstance(item, dict) else None
                    if not isinstance(fn, dict):
                        raise ValueError("Missing function")
                    raw_args = fn["arguments"]
                    if isinstance(raw_args, str):
                        parsed_args = decode_json(raw_args)
                    else:
                        parsed_args = raw_args
                    calls.append(
                        {
                            "id": item["id"],
                            "name": fn["name"],
                            "arguments": parsed_args,
                        }
                    )
                if calls:
                    return {
                        "status": "tool_calls",
                        "tool_calls": _checked_calls(calls),
                        "assistant_message": message,
                        "usage": tokens,
                    }
            answer = message.get("content")
            finish = choice["finish_reason"]
        if finish not in {"stop", "length", "content_filter"}:
            raise ValueError("unknown finish status")
        if finish == "content_filter":
            return {"status": "failed", "code": "hosted_provider_filtered", "usage": tokens}
        if finish == "length" and (
            answer is None or (isinstance(answer, str) and not answer.strip())
        ):
            return {"status": "failed", "code": "hosted_reply_truncated", "usage": tokens}
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("missing reply")
        encoded = answer.encode()
        if len(encoded) > REPLY_BYTES:
            answer = encoded[:REPLY_BYTES].decode(errors="ignore")
            finish = "length"
        return {"status": "received", "reply": answer, "finish": finish, "usage": tokens}
    except (AttributeError, KeyError, ValueError, TypeError, IndexError, RecursionError):
        return {"status": "unknown", "code": "hosted_receipt_unknown", "usage": tokens}


def usage(result, *, anthropic=False):
    raw = result.get("usage")
    if not isinstance(raw, dict):
        return None
    fields = (
        ("input_tokens", "output_tokens") if anthropic else ("prompt_tokens", "completion_tokens")
    )
    prompt, reply = (raw.get(field) for field in fields)
    if any(type(n) is not int or not 0 <= n <= 2_000_000 for n in (prompt, reply)):
        return None
    return {"input_tokens": prompt, "output_tokens": reply}
