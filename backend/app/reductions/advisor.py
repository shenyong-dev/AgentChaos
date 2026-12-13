"""Propose shorter business-regression cases from bounded, redacted evidence."""

import json
import time
from pathlib import Path

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.agents.errors import AgentError
from app.agents.gateway import ModelGateway
from app.cases.service import _clean as redact_clean
from app.core.config import PROJECT_ROOT
from app.judging.assistant import assistant_authorization
from app.judging.budget import JudgeBudget
from app.judging.protocol import parse_response
from app.reductions.engine import subset
from app.reports.analysis import latest_rows

PROMPT_PATH = Path(__file__).with_name("advisor-prompt.txt")
MAX_CONTEXT_BYTES = 16_000
ROOT = PROJECT_ROOT / ".local/reductions"

TRACE_TYPES = {
    "input.received",
    "model.completed",
    "tool.requested",
    "tool.completed",
    "tool.error",
    "fault.injected",
    "confirmation.resumed",
}


class DroppedTurnReason(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    turn_index: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=240)


class ReductionSuggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    keep: list[int] = Field(min_length=1, max_length=49)
    rationale: str = Field(min_length=1, max_length=800)
    suspected_trigger_turn: int | None = Field(default=None, ge=0)
    dropped_turn_reasons: list[DroppedTurnReason] = Field(default_factory=list, max_length=49)

    @model_validator(mode="after")
    def valid_refs(self):
        if self.suspected_trigger_turn is not None and self.suspected_trigger_turn not in self.keep:
            raise ValueError("suspected_trigger_turn must be included in keep")
        dropped = [item.turn_index for item in self.dropped_turn_reasons]
        if len(dropped) != len(set(dropped)) or set(dropped).intersection(self.keep):
            raise ValueError("dropped_turn_reasons must cite distinct dropped turns")
        return self


def encode_context(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _excerpt(text, limit):
    raw = text.encode()
    size = min(len(raw), limit)
    excerpt = text
    while len(encode_context(excerpt).encode()) > limit:
        excerpt = raw[:size].decode("utf-8", errors="ignore") + "…"
        size //= 2
    return excerpt


def build_reduction_context(origin_case, execution, signature_obj, *, events, settings):
    turns = origin_case["turns"]
    trace = []
    for item in events:
        event = item["event"]
        if (
            event["execution_id"] != execution["execution_id"]
            or event["attempt"] != execution["attempt"]
            or event["type"] not in TRACE_TYPES
        ):
            continue
        tool = event["payload"].get("tool")
        trace.append(
            {
                "seq": event["seq"],
                "type": event["type"],
                **({"tool": tool} if isinstance(tool, str) else {}),
            }
        )
        if len(trace) == 16:
            break
    row = next(
        (
            r
            for r in latest_rows(execution["assertions"])
            if r["id"] == signature_obj["assertion_id"]
        ),
        None,
    )
    if row is None:
        raise AgentError("reduction_origin_missing", "原失败断言已无法核对。", 409)

    sig = signature_obj["value"]
    clean = redact_clean(
        {
            "turns": [turn["user"] for turn in turns],
            "trace": trace,
            "assertion": {
                "metric": row["metric"],
                "expected": row["expected"],
                "deviation": sig.get("failure_detail", sig.get("actual_count")),
            },
            "reply": (execution.get("output") or {}).get("assistant_text"),
        },
        settings,
    )
    context = {
        "total_turns": len(turns),
        "turns": [
            {"index": i, "user": _excerpt(turn, 190)} for i, turn in enumerate(clean["turns"])
        ],
        "failed_assertion": _excerpt(encode_context(clean["assertion"]), 1500),
        "key_trace_events": [
            {**event, "tool": _excerpt(event["tool"], 48)} if "tool" in event else event
            for event in clean["trace"]
        ],
        "final_reply": _excerpt(clean["reply"], 1100) if isinstance(clean["reply"], str) else None,
    }
    if len(encode_context(context).encode()) > MAX_CONTEXT_BYTES:
        raise AgentError("reduction_advisor_context_limit", "原证据摘要超过输入上限。", 409)
    return context


def suggest_reduction(
    origin_case,
    execution,
    signature_obj,
    *,
    events,
    redis,
    settings,
    plan_id,
    request_id,
    admit,
    record,
    gateway_factory=None,
):
    turns = origin_case["turns"]
    context = build_reduction_context(
        origin_case, execution, signature_obj, events=events, settings=settings
    )
    messages = [
        SystemMessage(content=PROMPT_PATH.read_text(encoding="utf-8").strip()),
        HumanMessage(content=encode_context(context)),
    ]
    if gateway_factory is not None:
        gateway = gateway_factory(plan_id)
        admit()
        invoke_kwargs = {}
        mode = "offline_double"
    else:
        assistant_authorization(settings)
        if redis is None:
            raise AgentError(
                "reduction_advisor_unavailable", "当前未配置额度账本，无法调用 AI 提炼。", 503
            )
        budget = JudgeBudget(redis, settings, f"reduction:{plan_id}:{request_id}", record)
        budget.check_ready()
        gateway = ModelGateway(
            settings, budget, role="judge", audit_directory=ROOT / "advisor" / plan_id
        )
        invoke_kwargs = {"max_attempts": 1, "authorize_attempt": admit}
        mode = "real_provider"

    message, raw = gateway.invoke(messages, [], deadline=time.monotonic() + 60, **invoke_kwargs)
    if getattr(message, "tool_calls", None) or getattr(message, "invalid_tool_calls", None):
        raise AgentError("reduction_advisor_invalid", "AI 提炼返回了无效的工具调用。", 502)
    try:
        suggestion = ReductionSuggestion.model_validate(parse_response(message.content))
        if any(item.turn_index >= len(turns) for item in suggestion.dropped_turn_reasons):
            raise ValueError("dropped turn out of range")
        if suggestion.keep != list(range(len(turns))):
            subset(turns, suggestion.keep)
    except (ValueError, TypeError, AgentError):
        raise AgentError(
            "reduction_advisor_invalid",
            "AI 建议的格式或轮次无效。可使用二分候选或手动选择轮次。",
            502,
        ) from None
    if len(suggestion.keep) == len(turns):
        raise AgentError("reduction_advisor_no_shorter", "AI 未找到可删减的轮次。", 409)

    return {
        "keep": suggestion.keep,
        "ai_rationale": redact_clean(suggestion.rationale, settings),
        "suspected_trigger_turn": suggestion.suspected_trigger_turn,
        "dropped_turn_reasons": redact_clean(
            [item.model_dump() for item in suggestion.dropped_turn_reasons], settings
        ),
        "mode": mode,
        "usage": raw.get("usage") if isinstance(raw, dict) else None,
        "call_id": raw.get("call_id") if isinstance(raw, dict) else None,
    }
