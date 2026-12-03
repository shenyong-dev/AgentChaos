"""Read public definitions from two fixed, credential-free sources."""

import asyncio
import csv
import json
import re
from datetime import UTC, datetime
from io import StringIO

import httpx

from app.agents.errors import AgentError

DIFY_SPEC = "https://docs.dify.ai/zh/api-reference/openapi_service.json"
HTTP_REGISTRY = "https://www.iana.org/assignments/http-status-codes"
HTTP_CSV = f"{HTTP_REGISTRY}/http-status-codes-1.csv"

DIFY_TOPICS = {
    "dify-parameters": (
        "应用参数与必填字段",
        "get",
        "/parameters",
        "https://docs.dify.ai/zh/api-reference/applications/get-app-parameters",
        "用应用 API 密钥读取应用参数。在 user_input_form 中核对变量名、类型和必填项。"
        "在 AgentChaos 接入表单可先点「识别必填字段」，识别不了时按应用配置手动填写 inputs。",
    ),
    "dify-chat": (
        "对话请求与流式响应",
        "post",
        "/chat-messages",
        "https://docs.dify.ai/zh/api-reference/chat-messages/send-chat-message",
        "query 是本轮消息，inputs 对应应用变量。response_mode 选择阻塞响应或流式响应。"
        "继续已有对话时使用原 conversation_id，具体字段及事件以该应用的 API 文档为准。",
    ),
}

HTTP_TOPICS = {
    "200": ("请求成功", "HTTP 请求成功响应。业务是否完成还需要看回复内容或业务快照。"),
    "202": ("已受理", "服务器已受理请求，处理可能尚未完成。通过原任务的状态入口查进度。"),
    "400": ("请求有误", "先核对请求结构、字段类型及必填项，再看服务返回的具体错误。"),
    "401": ("认证未通过", "请求缺少有效身份凭据。核对密钥是否属于该应用及认证头格式。"),
    "403": ("服务拒绝访问", "服务端拒绝执行这个请求。核对权限、访问策略或所用应用。"),
    "404": ("找不到资源", "核对 API 基础地址、接口路径和资源标识。"),
    "408": ("服务器等候请求超时", "服务器没有及时收到完整请求。平台自身的等待超时需查看原回执。"),
    "409": ("当前状态冲突", "请求与资源当前状态冲突。先查已有操作或资源当前状态。"),
    "413": ("请求体过大", "请求体超过服务接受的大小。检查输入、附件或历史消息体积。"),
    "415": ("不支持请求媒体类型", "服务端不支持请求的媒体类型。核对 Content-Type 与接口要求。"),
    "422": (
        "请求内容无法处理",
        "服务端能理解请求内容的格式，但无法处理其中的指令。核对字段约束。",
    ),
    "429": ("请求太频繁", "请求触发了速率限制。若服务提供 Retry-After，按其等待时间处理。"),
    "500": ("服务器内部错误", "服务遇到意外情况。单凭状态码无法定位具体原因。"),
    "502": ("网关收到无效响应", "网关或代理从上游收到无效响应。检查代理和上游服务。"),
    "503": ("服务暂不可用", "服务暂时无法处理请求。核对维护状态、服务容量和 Retry-After。"),
    "504": (
        "网关等待上游超时",
        "网关未及时收到上游响应。若请求可能产生业务副作用，先查原请求状态。",
    ),
}

TOPICS = {
    **{
        key: {
            "id": key,
            "group": "Dify",
            "label": label,
            "keyword": f"Dify {method.upper()} {path}",
            "source": "Dify API 文档",
            "url": url,
        }
        for key, (label, method, path, url, _) in DIFY_TOPICS.items()
    },
    **{
        f"http-{code}": {
            "id": f"http-{code}",
            "group": "HTTP 状态码",
            "label": f"{code} {label}",
            "keyword": f"HTTP {code}",
            "source": "IANA 状态码登记表",
            "url": HTTP_REGISTRY,
        }
        for code, (label, _) in HTTP_TOPICS.items()
    },
}


def knowledge(question):
    topics = {}
    if re.search(r"(?<![a-z0-9])dify(?![a-z0-9])", question, re.I):
        if re.search(r"参数|必填|inputs|/parameters|字段|配置|怎么接", question, re.I):
            topics["dify-parameters"] = DIFY_TOPICS["dify-parameters"][-1]
        if re.search(r"对话|流式|chat-messages|conversation_id|sse", question, re.I):
            topics["dify-chat"] = DIFY_TOPICS["dify-chat"][-1]
    if re.search(r"HTTP|状态码|API|报错|响应|回执", question, re.I):
        for code in re.findall(r"(?<!\d)[245]\d{2}(?!\d)", question):
            if code in HTTP_TOPICS:
                topics[f"http-{code}"] = HTTP_TOPICS[code][1]
    return [{**TOPICS[key], "text": text} for key, text in list(topics.items())[:3]]


async def _read(url: str, media_type: str, limit: int) -> bytes:
    async with asyncio.timeout(15):
        async with (
            httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=10) as client,
            client.stream("GET", url, headers={"Accept": media_type}) as response,
        ):
            response.raise_for_status()
            if response.headers.get("content-type", "").split(";", 1)[0] != media_type:
                raise ValueError("Unexpected official reference media type")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > limit:
                    raise ValueError("Official reference size limit")
                body.extend(chunk)
            return bytes(body)


def lookup(identifier: str) -> dict:
    topic = TOPICS[identifier]
    try:
        if identifier in DIFY_TOPICS:
            _, method, path, _, explanation = DIFY_TOPICS[identifier]
            spec = json.loads(asyncio.run(_read(DIFY_SPEC, "application/json", 3_000_000)))
            operation = spec["paths"][path][method]
            title = " ".join(operation["summary"].split())
            detail = " ".join(operation["description"].replace("**", "").split())[:160]
            if not title or not detail or len(title) > 100:
                raise ValueError("Incomplete Dify definition")
            registered = f"{method.upper()} {path} · {title}"
        else:
            code = identifier.removeprefix("http-")
            _, explanation = HTTP_TOPICS[code]
            content = asyncio.run(_read(HTTP_CSV, "text/csv", 32_000)).decode("utf-8-sig")
            rows = [row for row in csv.DictReader(StringIO(content)) if row["Value"] == code]
            if len(rows) != 1 or not rows[0]["Description"] or not rows[0]["Reference"]:
                raise ValueError("Incomplete IANA registration")
            registered = f"{code} {rows[0]['Description']}"
            detail = rows[0]["Reference"]
            if len(registered) > 160 or len(detail) > 160:
                raise ValueError("IANA registration size limit")
    except (httpx.HTTPError, TimeoutError, AttributeError, KeyError, TypeError, ValueError):
        raise AgentError(
            "copilot_official_source_unavailable",
            "暂时无法读取这份官方资料。你可以打开原文，或稍后再查。",
            503,
        ) from None
    return {
        **topic,
        "registered": registered,
        "detail": detail,
        "explanation": explanation,
        "read_at": datetime.now(UTC).isoformat(),
    }
