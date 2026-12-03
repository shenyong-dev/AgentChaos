"""Read Dify app inputs and assemble bounded chat receipts."""

import re

from app.agents.errors import AgentError
from app.external.transport import decode_json

INPUT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,63}")
GUIDED_TYPES = {"text-input", "paragraph", "number", "select", "checkbox"}


def input_form(parameters):
    """Return only metadata the onboarding form can reliably use."""
    rows = parameters.get("user_input_form")
    invalid = {"status": "unavailable", "reason": "invalid_form"}
    unsupported = {"status": "unavailable", "reason": "unsupported_field"}
    if not isinstance(rows, list) or len(rows) > 64:
        return invalid
    fields, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or len(row) != 1:
            return invalid
        kind, spec = next(iter(row.items()))
        if not isinstance(spec, dict) or type(spec.get("required")) is not bool:
            return invalid
        key = spec.get("variable")
        if (
            not isinstance(key, str)
            or not INPUT_NAME.fullmatch(key)
            or key in {"__proto__", "constructor", "prototype"}
            or key in seen
        ):
            return invalid
        seen.add(key)
        if not spec["required"]:
            continue
        if kind not in GUIDED_TYPES or spec.get("hide", False) is not False:
            return unsupported
        label = spec.get("label")
        field = {
            "variable": key,
            "label": label.strip()
            if isinstance(label, str) and 0 < len(label.strip()) <= 100 and label.isprintable()
            else key,
            "type": kind,
        }
        if kind in {"text-input", "paragraph"}:
            limit = spec.get("max_length")
            if limit is not None and (type(limit) is not int or limit < 0):
                return invalid
            if limit:
                field["max_length"] = min(limit, 4096)
        if kind == "select":
            options = spec.get("options")
            if (
                not isinstance(options, list)
                or not 1 <= len(options) <= 50
                or any(
                    not isinstance(item, str)
                    or not item.strip()
                    or len(item) > 256
                    or not item.isprintable()
                    or "[REDACTED]" in item
                    for item in options
                )
                or len(set(options)) != len(options)
            ):
                return invalid
            field["options"] = options
        fields.append(field)
    return {"status": "available", "fields": fields}


def validate_inputs(schema, inputs):
    if schema["status"] != "available":
        return
    for field in schema["fields"]:
        key, kind = field["variable"], field["type"]
        value = inputs.get(key)
        if kind == "select":
            valid = isinstance(value, str) and value in field["options"]
        elif kind == "number":
            valid = type(value) in (int, float) and abs(value) <= 2**53 - 1
        elif kind == "checkbox":
            valid = type(value) is bool
        else:
            valid = (
                type(value) is str
                and bool(value.strip())
                and len(value) <= field.get("max_length", 4096)
            )
        if not valid:
            raise AgentError(
                "external_dify_inputs_invalid",
                f"请核对 Dify 必填字段 {key} 的值和类型。可重新识别字段。",
                400,
            )


def _events(chunks):
    pending = b""
    data = []
    first = True
    for chunk in chunks:
        *lines, pending = (pending + chunk).split(b"\n")
        for line in lines:
            line = line.removesuffix(b"\r")
            if first:
                line = line.removeprefix(b"\xef\xbb\xbf")
                first = False
            if line.startswith(b"data:"):
                data.append(line[5:].removeprefix(b" "))
            elif not line and data:
                event = decode_json(b"\n".join(data))
                data.clear()
                if not isinstance(event, dict):
                    raise ValueError("Dify event must be an object")
                yield event


def chat_result(chunks):
    messages, agent_messages = [], []
    replacement = None
    conversation = metadata = None
    waiting_for_workflow = finished_workflow = ended = False
    for event in _events(chunks):
        kind = event.get("event")
        session_id = event.get("conversation_id")
        if isinstance(session_id, str) and session_id:
            if conversation is not None and session_id != conversation:
                raise ValueError("Dify conversation changed inside response")
            conversation = session_id
        if kind in ("error", "workflow_paused", "human_input_required"):
            raise ValueError("Dify did not complete the turn")
        if kind in ("message", "agent_message", "message_replace"):
            answer = event.get("answer")
            if not isinstance(answer, str):
                raise ValueError("Dify event missing text")
            if kind == "message_replace":
                replacement = answer
            else:
                (agent_messages if kind == "agent_message" else messages).append(answer)
        elif kind == "message_end":
            metadata = event.get("metadata")
            ended = True
        elif kind == "workflow_started":
            waiting_for_workflow = True
        elif kind == "workflow_finished":
            result = event.get("data")
            if not isinstance(result, dict) or result.get("status") != "succeeded":
                raise ValueError("Dify workflow did not succeed")
            finished_workflow = True
        if ended and (not waiting_for_workflow or finished_workflow):
            if not (messages or agent_messages or replacement is not None):
                raise ValueError("Dify ended without a reply")
            # Native Agent can send a final message repeating the accumulated agent_message deltas.
            answer = replacement if replacement is not None else "".join(messages or agent_messages)
            return {"answer": answer, "conversation_id": conversation, "metadata": metadata}
    raise ValueError("Dify stream ended before a completion event")
