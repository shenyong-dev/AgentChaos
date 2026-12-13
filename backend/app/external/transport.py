"""One fixed endpoint/IP, TLS verifies original hostname; no DNS, proxy, redirect or retry."""

import base64
import json
import ssl
import time
import zlib
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpcore

from app.agents.errors import AgentError
from app.external.registry import address, credential
from app.external.schema import Envelope, unique_json

# Only known media types enter saved diagnostics. Other header values can be arbitrary text.
DIAGNOSTIC_MEDIA_TYPES = {
    b"application/json",
    b"application/problem+json",
    b"application/octet-stream",
    b"application/xml",
    b"text/event-stream",
    b"text/html",
    b"text/plain",
}
HTTP_STATUS_HINTS = {
    400: "外部服务拒绝了请求。请核对必填字段和服务支持的响应模式。",
    401: "外部服务拒绝鉴权。请核对服务访问令牌。",
    403: "外部服务拒绝访问。请核对令牌权限和服务访问规则。",
    404: "外部服务未找到对应接口。请核对服务地址和路径。",
    429: "外部服务触发了限流。请查看服务配额，并查证原请求的结果。",
}
RECEIPT_HINTS = {
    "encoding": "外部服务返回了不支持的响应编码。请核对接口的压缩设置。",
    "media_type": "外部服务返回了不支持的响应类型。请核对接口的响应格式。",
    "invalid_response": "外部响应无法解析。请核对响应格式和大小。",
    "timeout": "等待外部服务响应超时。请按原请求查证。",
    "network": "外部服务通信中断。请核对服务可用性，并按原请求查证。",
    "answer_mapping": "回复字段缺失或格式不符。请核对回复路径及字段类型。",
    "session_mapping": "返回的会话标识缺失或发生变化。请核对会话字段映射。",
    "simulated_timeout": "故障组已模拟回执超时。",
    "simulated_429": "故障组已模拟 HTTP 429 限流。",
    "simulated_503": "故障组已模拟 HTTP 503 服务异常。",
    "simulated_truncated": "故障组已模拟响应截断。",
    "simulated_latency": "故障组已注入网络高延迟。",
    "unknown": "外部调用未取得可信回执，保留原请求标识，请先查证。",
}
SIMULATED_KINDS = {
    "simulated_timeout",
    "simulated_truncated",
}
SIMULATED_STATUS = {"simulated_429": 429, "simulated_503": 503}
LOCAL_CALL_HINTS = {
    "external_address_invalid": "外部对象地址未满足服务端登记策略。",
    "external_calls_disabled": "外部对象调用开关尚未开启。",
    "external_credential_missing": "找不到该 Agent 的凭据。请核对凭据配置。",
    "external_input_limit": "外部对象请求超过输入上限。",
}
MAPPING_CODES = {
    "answer_mapping": "external_response_mapping",
    "session_mapping": "external_session_mapping",
}
DIAGNOSTIC_TYPES = {item.decode("ascii") for item in DIAGNOSTIC_MEDIA_TYPES}
LEGACY_KINDS = {code: kind for kind, code in MAPPING_CODES.items()}
LEGACY_HINTS = {
    hint: kind for kind, hint in RECEIPT_HINTS.items()
    if kind not in SIMULATED_KINDS and kind not in SIMULATED_STATUS
}


def receipt_diagnostic(request_id, kind, *, http_status=None, content_type=None):
    """Project only platform-defined diagnostic fields, even when recovering an older intent."""
    status = http_status if type(http_status) is int and 100 <= http_status <= 599 else None
    if kind == "http_status":
        reason = HTTP_STATUS_HINTS.get(
            status, "外部服务返回了非预期的 HTTP 状态。请查看服务端记录。"
        )
    elif kind in LOCAL_CALL_HINTS:
        reason = LOCAL_CALL_HINTS[kind]
    else:
        reason = RECEIPT_HINTS[kind]
    if kind in SIMULATED_STATUS:
        return {
            "request_id": request_id,
            "status": "simulated_no_request",
            "error_kind": kind,
            "reason": reason,
            "simulated_http_status": SIMULATED_STATUS[kind],
        }
    diagnostic = {
        "request_id": request_id,
        "status": "receipt_timeout" if kind in SIMULATED_KINDS else "unknown",
        "error_kind": kind,
        "reason": reason,
    }
    if kind not in SIMULATED_KINDS:
        diagnostic["code"] = (
            kind if kind in LOCAL_CALL_HINTS else MAPPING_CODES.get(kind, "external_result_unknown")
        )
    if status is not None:
        diagnostic["http_status"] = status
    if isinstance(content_type, str) and content_type in DIAGNOSTIC_TYPES:
        diagnostic["content_type"] = content_type
    return diagnostic


class HttpReceiptError(AgentError):
    def __init__(self, kind, *, http_status=None, content_type=None):
        self.kind = kind
        self.http_status = http_status
        self.content_type = content_type
        diagnostic = self.diagnostic(None)
        super().__init__(
            diagnostic["code"], diagnostic["reason"], 409 if kind in MAPPING_CODES else 503
        )

    def diagnostic(self, request_id):
        return receipt_diagnostic(
            request_id, self.kind, http_status=self.http_status, content_type=self.content_type
        )


def call_diagnostic(error, request_id):
    if isinstance(error, HttpReceiptError):
        return error.diagnostic(request_id)
    kind = error.code if error.code in LOCAL_CALL_HINTS else "unknown"
    return receipt_diagnostic(request_id, kind)


def saved_diagnostic(value, request_id):
    if not isinstance(value, dict) or value.get("request_id") != request_id:
        return None
    status = value.get("status")
    if status in ("receipt_timeout", "simulated_no_request"):
        sim_kind = value.get("error_kind")
        if isinstance(sim_kind, str) and sim_kind in SIMULATED_STATUS:
            return receipt_diagnostic(request_id, sim_kind)
        if not isinstance(sim_kind, str) or sim_kind not in SIMULATED_KINDS:
            sim_kind = "simulated_timeout"
        return receipt_diagnostic(request_id, sim_kind, http_status=value.get("http_status"))
    if status != "unknown":
        return None
    kind = value.get("error_kind")
    http_status = value.get("http_status")
    if type(http_status) is int and 100 <= http_status <= 599 and http_status != 200:
        kind = "http_status"
    elif (
        not isinstance(kind, str)
        or (kind not in RECEIPT_HINTS and kind not in LOCAL_CALL_HINTS)
        or kind in SIMULATED_KINDS or kind in SIMULATED_STATUS
    ):
        code, reason = value.get("code"), value.get("reason")
        kind = LEGACY_HINTS.get(reason, "unknown") if isinstance(reason, str) else "unknown"
        if isinstance(code, str):
            kind = code if code in LOCAL_CALL_HINTS else LEGACY_KINDS.get(code, kind)
    return receipt_diagnostic(
        request_id, kind, http_status=http_status, content_type=value.get("content_type")
    )


class DeadlineStream(httpcore.NetworkStream):
    def __init__(self, stream, deadline):
        self.stream, self.deadline = stream, deadline

    def remaining(self, timeout):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise httpcore.ReadTimeout("External request deadline reached")
        return min(left, timeout) if timeout is not None else left

    def read(self, max_bytes, timeout=None):
        return self.stream.read(max_bytes, timeout=self.remaining(timeout))

    def write(self, buffer, timeout=None):
        return self.stream.write(buffer, timeout=self.remaining(timeout))

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        return DeadlineStream(
            self.stream.start_tls(ssl_context, server_hostname, self.remaining(timeout)),
            self.deadline,
        )

    def close(self):
        self.stream.close()

    def get_extra_info(self, info):
        return self.stream.get_extra_info(info)


class PinnedBackend(httpcore.NetworkBackend):
    def __init__(self, hostname, port, ip, deadline):
        self.hostname, self.port, self.ip, self.deadline = hostname, port, ip, deadline
        self.backend = httpcore.SyncBackend()

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if host != self.hostname or port != self.port:
            raise httpcore.ConnectError("Unregistered origin")
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise httpcore.ConnectTimeout("External request deadline reached")
        stream = self.backend.connect_tcp(
            self.ip, port, min(timeout or left, left), local_address, socket_options
        )
        return DeadlineStream(stream, self.deadline)


class Client:
    def __init__(self, entry, settings, *, owner=None, access_token=None):
        self.entry, self.settings = entry, settings
        self.owner, self._access_token = owner, access_token

    def call(self, request, *, deadline=None):
        try:
            decoded = self.json("POST", body=request, deadline=deadline)
        except HttpReceiptError:
            raise unknown() from None
        try:
            value = Envelope.model_validate(decoded)
            data = value.model_dump()
            for key in ("protocol", "revision", "operation", "request_id", "binding"):
                if data[key] != request[key]:
                    raise ValueError("Response binding mismatch")
            return value.data
        except ValueError:
            raise unknown() from None

    def json(
        self,
        method,
        *,
        body=None,
        path=None,
        query=None,
        extra_headers=None,
        deadline=None,
        response_limit=65536,
        event_reader=None,
        include_media_type=False,
    ):
        if not self.settings.external_agent_calls_enabled:
            raise AgentError("external_calls_disabled", "外部对象调用开关尚未开启。", 403)
        host, port, ip = address(self.entry, self.settings)
        endpoint = urlsplit(self.entry.endpoint)
        url = urlunsplit(
            (endpoint.scheme, endpoint.netloc, path or endpoint.path, urlencode(query or {}), "")
        )
        raw = (
            json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
            if body is not None
            else b""
        )
        if len(raw) > 65536:
            raise AgentError("external_input_limit", "外部对象请求超过输入上限。", 400)
        deadline = min(deadline or float("inf"), time.monotonic() + self.entry.timeout_seconds)
        timeout = max(0.01, deadline - time.monotonic())
        token = self._access_token or credential(self.entry, self.settings, owner=self.owner)
        auth_type = self.entry.auth_type
        secrets = (token,)
        if auth_type == "x-api-key":
            auth_headers = {self.entry.auth_header or "X-API-Key": token}
        elif auth_type == "basic":
            encoded = (
                base64.b64encode(token.encode("utf-8")).decode("ascii") if ":" in token else token
            )
            auth_headers = {"Authorization": "Basic " + encoded}
            secrets += (auth_headers["Authorization"], encoded)
        else:
            auth_headers = {"Authorization": "Bearer " + token}
        headers = {
            **auth_headers,
            "Content-Type": "application/json",
            "Accept": "text/event-stream, application/json" if event_reader else "application/json",
            "Accept-Encoding": "gzip, identity",
            "Connection": "close",
            **(extra_headers or {}),
        }
        http_status = content_type = None
        try:
            with (
                httpcore.ConnectionPool(
                    ssl_context=ssl.create_default_context(),
                    retries=0,
                    network_backend=PinnedBackend(host, port, ip, deadline),
                    max_connections=1,
                    max_keepalive_connections=0,
                ) as pool,
                pool.stream(
                    method,
                    url,
                    headers=headers,
                    content=raw,
                    extensions={
                        "timeout": {
                            "connect": timeout,
                            "read": timeout,
                            "write": timeout,
                            "pool": timeout,
                        }
                    },
                ) as response,
            ):
                http_status = response.status
                response_headers = {k.lower(): v for k, v in response.headers}
                media_type = (
                    response_headers.get(b"content-type", b"").split(b";")[0].strip().lower()
                )
                if media_type in DIAGNOSTIC_MEDIA_TYPES:
                    content_type = media_type.decode("ascii")
                if http_status != 200:
                    raise HttpReceiptError(
                        "http_status",
                        http_status=http_status,
                        content_type=content_type,
                    )
                encoding = response_headers.get(b"content-encoding", b"identity").strip().lower()
                if encoding not in (b"identity", b"", b"gzip"):
                    raise HttpReceiptError(
                        "encoding",
                        http_status=http_status,
                        content_type=content_type,
                    )
                chunks = bounded_chunks(
                    response.iter_stream(), deadline, response_limit, gzipped=(encoding == b"gzip")
                )
                if media_type == b"text/event-stream" and event_reader:
                    decoded = event_reader(chunks)
                    if encoding == b"gzip":
                        # The terminal event may arrive before the gzip trailer.
                        for _ in chunks:
                            pass
                elif media_type == b"application/json":
                    decoded = decode_json(b"".join(chunks))
                else:
                    raise HttpReceiptError(
                        "media_type",
                        http_status=http_status,
                        content_type=content_type,
                    )
            result = without_credentials(decoded, sorted(set(secrets), key=len, reverse=True))
            return (result, content_type) if include_media_type else result
        except httpcore.TimeoutException:
            raise HttpReceiptError(
                "timeout",
                http_status=http_status,
                content_type=content_type,
            ) from None
        except zlib.error:
            raise HttpReceiptError(
                "encoding",
                http_status=http_status,
                content_type=content_type,
            ) from None
        except (ValueError, RecursionError):
            raise HttpReceiptError(
                "invalid_response",
                http_status=http_status,
                content_type=content_type,
            ) from None
        except (httpcore.NetworkError, httpcore.ProtocolError, OSError):
            # Keep provider exception text, bodies and arbitrary headers out of evidence.
            raise HttpReceiptError(
                "network",
                http_status=http_status,
                content_type=content_type,
            ) from None


def bounded_chunks(chunks, deadline, limit, *, gzipped=False):
    remaining = limit
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS) if gzipped else None
    raw_remaining = limit
    for chunk in chunks:
        if time.monotonic() >= deadline:
            raise httpcore.ReadTimeout("External request deadline reached")
        if decompressor is not None:
            raw_remaining -= len(chunk)
            if raw_remaining < 0:
                raise ValueError("Compressed response exceeds size limit")
            out = decompressor.decompress(chunk, remaining + 1)
            if len(out) > remaining or decompressor.unconsumed_tail:
                raise ValueError("Decompressed response exceeds size limit")
            if decompressor.unused_data:
                raise zlib.error("Unexpected data after gzip member")
            remaining -= len(out)
            if out:
                yield out
        else:
            remaining -= len(chunk)
            if remaining < 0:
                raise ValueError("Response exceeds size limit")
            yield chunk
    if decompressor is not None and not decompressor.eof:
        raise zlib.error("Incomplete gzip response")


def decode_json(raw):
    return json.loads(raw, object_pairs_hook=unique_json, parse_constant=invalid_number)


def invalid_number(value):
    raise ValueError("Non-finite JSON number")


def without_credentials(value, secrets):
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[REDACTED]")
        return value
    if isinstance(value, list):
        return [without_credentials(item, secrets) for item in value]
    if isinstance(value, dict):
        return {
            without_credentials(k, secrets): without_credentials(v, secrets)
            for k, v in value.items()
        }
    return value


def unknown():
    return AgentError(
        "external_result_unknown", "外部调用未取得可信回执，保留原请求标识，请先查证。", 503
    )
