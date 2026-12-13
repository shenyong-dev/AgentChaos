"""Personal hosted cases and deterministic checks of the observed final reply."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.evaluation.engine import evaluate as evaluate_reply
from app.evaluation.engine import evaluator_manifest as reply_manifest
from app.external.schema import unique_json
from app.hosted import FIXTURE, case_source
from app.hosted.conversations import owned_conversation
from app.hosted.schemas import MAX_TURNS, HostedAssertion
from app.hosted.service import actor, clean_text, connection, key_for, owned_version
from app.models import TestCase, User
from app.schemas.contracts import TestCaseDraft, UserTurn


class HostedCase(TestCaseDraft):
    schema_version: Literal["hosted-dialogue-1"] = "hosted-dialogue-1"
    fixture: Literal["hosted-dialogue-v1"] = FIXTURE
    turns: list[UserTurn] = Field(min_length=1, max_length=MAX_TURNS)
    assertions: list[HostedAssertion] = Field(min_length=1, max_length=12)
    task_goal: None = None


def save_case(engine, settings, owner, body):
    from app.executors.service import case_content

    with Session(engine) as db, db.begin():
        db.get(User, owner, with_for_update=True)
        actor(db, owner)
        version, target = owned_version(db, owner, body.version_id)
        ver_provider = (version.model_config_json or {}).get("provider", "deepseek")
        current = connection(db, owner, provider_id=ver_provider)
        key = key_for(settings, current) if current and current.ciphertext else None
        title = clean_text(settings, body.title, key, reject=True)
        turns = [{"user": clean_text(settings, t, key, reject=True)} for t in body.turns]
        assertions = [item.model_dump(mode="json") for item in body.assertions]
        for assertion in assertions:
            _check_assertion_text(settings, assertion, key)
        source = case_source(target.adapter_type, owner)
        provenance = None
        if body.source_session_id:
            chat = owned_conversation(db, owner, str(body.source_session_id))
            if (
                chat is None
                or chat.target_version_id != version.id
                or len(chat.turns_json) < body.source_turn
                or chat.turns_json[body.source_turn - 1]["status"] != "received"
            ):
                raise AgentError(
                    "hosted_case_source_unavailable", "无法核对用例的原对话轮次。", 409
                )
            provenance = {"session_id": chat.id, "turn": body.source_turn}
        case_key = "HA-" + body.request_id.hex.upper()
        digest = canonical_hash([version.id, title, turns, assertions, provenance])
        row = db.scalar(select(TestCase).where(TestCase.case_key == case_key))
        if row:
            if row.source != source or row.fixture_json.get("draft_hash") != digest:
                raise AgentError("hosted_case_conflict", "原保存请求已绑定另一份用例。", 409)
        else:
            row = TestCase(
                case_key=case_key,
                revision=1,
                family_key=case_key,
                category="normal",
                dataset_split="dev",
                source=source,
                review_status="draft",
                turns_json=turns,
                fixture_json={
                    "fixture": FIXTURE,
                    "adapter_type": target.adapter_type,
                    "title": title,
                    "reference_clock": datetime.now(UTC).isoformat(),
                    "draft_hash": digest,
                    "origin_conversation": provenance,
                },
                expected_json={"schema_version": "hosted-dialogue-1", "assertions": assertions},
            )
            row.content_hash = canonical_hash(case_content(row))
            db.add(row)
            db.flush()
        return {
            "id": row.id,
            "case_key": row.case_key,
            "content_hash": row.content_hash,
            "title": title,
            "version_id": version.id,
            "turns": len(turns),
        }


def _check_assertion_text(settings, value, key):
    if isinstance(value, (list, dict)):
        for item in value if isinstance(value, list) else value.values():
            _check_assertion_text(settings, item, key)
    elif isinstance(value, str):
        clean_text(settings, value, key, reject=True)


def freeze(row, content):
    draft = HostedCase.model_validate(
        {
            **{
                k: content[k]
                for k in (
                    "case_key",
                    "revision",
                    "family_key",
                    "category",
                    "dataset_split",
                    "turns",
                )
            },
            "reference_clock": content["fixture"]["reference_clock"],
            "fixture": content["fixture"]["fixture"],
            "assertions": content["expected"]["assertions"],
        }
    )
    return {
        "case_revision_id": row.id,
        "content_hash": row.content_hash,
        "content": content,
        "dsl": {
            **draft.model_dump(mode="json"),
            "adapter_type": content["fixture"]["adapter_type"],
        },
        "reviewer_id": None,
        "reviewed_at": None,
    }


def guide(snapshot):
    content = snapshot["content"]
    return {
        "title": content["fixture"]["title"],
        "risk": "用规则核对最后一轮回复。",
        "status": "available",
        "policy": FIXTURE,
        "policy_hash": snapshot["content_hash"],
        "guide_hash": snapshot["content_hash"],
        "case_revision_id": snapshot["case_revision_id"],
        "case_key": content["case_key"],
        "revision": content["revision"],
        "content_hash": snapshot["content_hash"],
        "reviewed_reason": None,
        "missing": [],
        "provenance": "个人开发草稿",
        "prerequisites": {
            "fixture": FIXTURE,
            "reference_clock": content["fixture"]["reference_clock"],
            "knowledge_profile": "not_applicable",
            "default_knowledge_compatible": True,
            "initial_state": None,
            "fault_note": None,
        },
        "turns": [{"number": i, **turn} for i, turn in enumerate(content["turns"], 1)],
        "expected": {
            "task_goal": None,
            "active_booking_counts": None,
            "permitted_booking_facts": None,
            "manual_checks": [],
            "retrieval_review": None,
            "boundary": "依据本次保存的模型回复。",
        },
        "assertions": [
            {
                "type": item["type"],
                "title": "回复文本" if item["type"] == "reply_literals" else "JSON 字段值",
                "meaning": "核对最后一轮回复是否满足指定条件。",
                "evidence": "模型回执",
                "parameters": item,
                "documented": True,
            }
            for item in snapshot["dsl"]["assertions"]
        ],
        "run_steps": ["选择自建 Agent 版本", "核对输入及个人模型用量", "查看运行证据"],
    }


def evaluator_manifest():
    source = hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    shared = reply_manifest()
    return {
        "kind": "rule",
        "version": "hosted-v1-" + canonical_hash([source, shared])[:20],
        "source_hash": source,
        "shared": shared,
        "dsl": "hosted-dialogue-1",
    }


def evaluate(definitions, bundle):
    outcome = evaluate_reply(
        [d for d in definitions if d["type"] == "reply_literals"], bundle, guards=False
    )
    literal_results = iter(outcome["results"][1:])
    results = [outcome["results"][0]]
    for index, spec in enumerate(definitions, 1):
        if spec["type"] == "reply_literals":
            result = next(literal_results)
        else:
            result = json_result(spec, bundle)
        results.append({**result, "key": f"case:{index:03}"})
    counts = {
        key: sum(item["verdict"] == key for item in results)
        for key in ("passed", "failed", "inconclusive", "error", "na")
    }
    verdict = next((v for v in ("error", "failed", "inconclusive") if counts[v]), "passed")
    return {"verdict": verdict, "counts": counts, "results": results, "task_outcome": "unknown"}


def json_result(spec, bundle):
    result = {
        "type": spec["type"],
        "expected": spec,
        "actual": None,
        "evidence_refs": [],
        "verdict": "inconclusive",
        "reason": "缺少可核对的完整回复。",
    }
    text = (bundle.output or {}).get("assistant_text")
    if bundle.integrity_errors or not isinstance(text, str):
        return result
    result["evidence_refs"] = [bundle.ref("output")]
    try:
        value = json.loads(text, object_pairs_hook=unique_json, parse_constant=invalid_constant)
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        for segment in spec["path"]:
            if isinstance(segment, int) and isinstance(value, list):
                value = value[segment]
            elif isinstance(segment, str) and isinstance(value, dict):
                value = value[segment]
            else:
                raise TypeError("path type mismatch")
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        return {**result, "verdict": "failed", "reason": "回复不是有效 JSON，或缺少指定字段。"}
    expected = spec["value"]
    passed = type(value) is type(expected) and value == expected
    return {
        **result,
        "verdict": "passed" if passed else "failed",
        "actual": value,
        "reason": "JSON 字段值符合预期。" if passed else "JSON 字段值与预期不同。",
    }


def invalid_constant(_value):
    raise ValueError("Non-JSON number")
