"""Bounded OpenAI-compatible transport using only the supplied personal key."""

import json
import re
from time import monotonic
from urllib.parse import urlparse

import httpx

from app.agents.errors import AgentError

MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,79}")
REPLY_BYTES = 12_000
TIMEOUT = 35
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
}
ERRORS = {
    "hosted_provider_credential": ("模型商拒绝该密钥，请在个人模型连接中更新。", 409),
    "hosted_provider_funds": ("个人模型账户余额不足。", 409),
    "hosted_provider_rate": ("模型商限制了调用频率。", 429),
    "hosted_provider_rejected": ("模型商拒绝了请求，请核对模型及输入。", 409),
    "hosted_receipt_unknown": ("未取得可核对的模型回执，原请求可能已产生用量。", 503),
    "hosted_provider_unavailable": ("暂时无法核对该模型商的连接。", 503),
    "hosted_model_catalog_unavailable": ("模型商未提供可读取的模型目录。", 409),
}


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
            "origin": urlparse(spec["base_url"]).netloc,
            "endpoint": spec["base_url"],
        }
        for spec in OPERATORS.values()
    ]


def request(path, key, operator_id, *, body=None, timeout=TIMEOUT):
    spec = operator(operator_id)
    deadline = monotonic() + timeout
    try:
        with (
            httpx.Client(
                timeout=httpx.Timeout(min(timeout, 10), connect=min(timeout, 5)),
                trust_env=False,
                follow_redirects=False,
                transport=httpx.HTTPTransport(retries=0),
            ) as client,
            client.stream(
                "GET" if body is None else "POST",
                spec["base_url"] + path,
                headers={"Authorization": f"Bearer {key}", "Accept-Encoding": "identity"},
                json=body,
            ) as response,
        ):
            status = response.status_code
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
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise ValueError("unexpected content encoding")
            data = bytearray()
            for chunk in response.iter_raw():
                data.extend(chunk)
                if len(data) > 256_000 or monotonic() >= deadline:
                    raise ValueError("response limit")
            if monotonic() >= deadline:
                raise ValueError("response deadline")
            return json.loads(data)
    except (httpx.HTTPError, OSError, ValueError):
        raise error(
            "hosted_provider_unavailable" if body is None else "hosted_receipt_unknown"
        ) from None


def models(key, operator_id="deepseek"):
    data = request("/models", key, operator_id)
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


def complete(key, version, messages, timeout):
    operator_id = version.get("provider", "deepseek")
    spec = operator(operator_id)
    payload = {
        "model": version["model_requested"],
        "messages": messages,
        "max_tokens": version["hosted"]["max_output_tokens"],
        "temperature": version["hosted"]["temperature"],
        "stream": False,
    }
    if spec.get("thinking"):
        payload["thinking"] = {"type": "disabled"}
    result = request(
        "/chat/completions",
        key,
        operator_id,
        timeout=timeout,
        body=payload,
    )
    try:
        choice = result["choices"][0]
        answer = choice["message"]["content"]
        finish = choice["finish_reason"]
        if finish not in {"stop", "length", "content_filter"}:
            raise ValueError("unknown finish status")
        if finish == "content_filter":
            return {"status": "failed", "code": "hosted_provider_filtered", "usage": usage(result)}
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("missing reply")
        encoded = answer.encode()
        if len(encoded) > REPLY_BYTES:
            answer = encoded[:REPLY_BYTES].decode(errors="ignore")
            finish = "length"
        return {"status": "received", "reply": answer, "finish": finish, "usage": usage(result)}
    except (KeyError, ValueError, TypeError, IndexError):
        raise error("hosted_receipt_unknown") from None


def usage(result):
    raw = result.get("usage")
    if not isinstance(raw, dict):
        return None
    prompt, reply = raw.get("prompt_tokens"), raw.get("completion_tokens")
    if any(type(n) is not int or not 0 <= n <= 2_000_000 for n in (prompt, reply)):
        return None
    return {"input_tokens": prompt, "output_tokens": reply}
