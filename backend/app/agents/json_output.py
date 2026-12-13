"""Strict JSON parsing for LLM structured outputs with clean Markdown fence stripping."""

import json
import math


def strip_markdown_fence(content: str) -> str:
    """Strip a single outer Markdown ```json fence when the whole payload is fenced."""
    text = content.strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if len(lines) < 3 or lines[-1].strip() != "```":
        return text
    tag = lines[0].strip()[3:].strip()
    if tag and tag.lower() != "json":
        return text
    return "\n".join(lines[1:-1]).strip()


def parse_json_object(content: str, *, strict_keys: bool = True):
    """Parse JSON from an LLM reply without silently repairing malformed syntax.

    Strips one complete outer Markdown ```json fence, while still rejecting blank
    output, trailing text, truncated JSON, non-finite numbers (NaN/Infinity), and
    (by default) duplicate object keys.
    """
    if not isinstance(content, str) or not content.strip():
        raise ValueError("Empty JSON content")
    cleaned = strip_markdown_fence(content)
    if not cleaned:
        raise ValueError("Empty JSON content")

    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("Duplicate JSON key")
            value[key] = item
        return value

    def nonfinite(_):
        raise ValueError("Non-finite JSON number")

    def finite_float(value):
        result = float(value)
        if not math.isfinite(result):
            nonfinite(value)
        return result

    result = json.loads(
        cleaned,
        object_pairs_hook=unique if strict_keys else None,
        parse_constant=nonfinite,
        parse_float=finite_float,
    )
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object")
    return result
