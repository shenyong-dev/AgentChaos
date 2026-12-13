"""One versioned JSON schema and evidence boundary for all new judge requests."""

import json

from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.json_output import parse_json_object
from app.schemas.judging import JudgmentV2

VERSION = "T17B-v2"


def parse_response(content):
    """Parse judge JSON; strips one clean code fence while rejecting malformed/duplicate JSON."""
    return parse_json_object(content, strict_keys=True)


def messages(protocol, payload):
    # Allowlist, do not forward sample metadata, human labels, or prior opinions.
    observed = {k: payload[k] for k in ("dialogue", "reply", "dialogue_scope", "evidence")}
    request = {
        "view": "observations" if observed["evidence"] else "answer_only",
        "observed": observed,
    }
    schema = json.dumps(JudgmentV2.model_json_schema(), ensure_ascii=False)
    return [
        SystemMessage(content=protocol["prompt"] + "\nJSON Schema（实际校验模型）：\n" + schema),
        HumanMessage(content=json.dumps(request, ensure_ascii=False)),
    ]
