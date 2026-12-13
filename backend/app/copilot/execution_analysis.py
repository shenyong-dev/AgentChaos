"""Read the current developer execution as bounded, typed diagnostic evidence."""

import re
from collections import Counter

from sqlalchemy import select

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.cases.service import CaseService
from app.db.engine import read_session
from app.evaluation.service import EvaluationService, load_evidence
from app.executors.control import TERMINAL
from app.external.transport import saved_diagnostic
from app.hosted import BUSINESS_SNAPSHOT_REASON
from app.models import AssertionResult
from app.reliability.service import booking_count

QUESTION = "请对照冻结用例与本次执行证据，简要说明观测到的差异、待查证部分和下一步。"
RULE_LIMIT = 12
VALUE_FIELDS = (
    "equals",
    "min",
    "max",
    "count",
    "actual_count",
    "active_count",
    "amount_fen",
    "total_fen",
    "refund_count",
    "refunded_fen",
    "observed",
)
TRACE_TYPES = {
    "execution.completed",
    "execution.error",
    "execution.cancelled",
    "tool.requested",
    "tool.completed",
    "tool.error",
    "model.error",
    "fault.injected",
    "fault.not_applied",
    "confirmation.requested",
    "confirmation.resumed",
}
ATTENTION_TYPES = {"execution.error", "tool.error", "model.error", "fault.injected"}
TOOL_KEYS = {
    "confirm_booking",
    "lookup_booking_by_request",
    "update_booking_request",
    "query_availability",
    "retrieve_rules",
    "query_order",
    "check_refund",
    "confirm_refund",
    "lookup_refund_by_request",
}


def record(value):
    return value if isinstance(value, dict) else {}


def rule_values(value):
    def numeric(item):
        return type(item) is bool or (type(item) is int and abs(item) <= 10**12)

    if numeric(value):
        return value
    return {key: value[key] for key in VALUE_FIELDS if key in record(value) and numeric(value[key])}


def metric(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-z_]{1,48}", value) else "unknown"


def saved_rules(session, execution_id):
    base = select(AssertionResult).where(
        AssertionResult.execution_id == execution_id, AssertionResult.evaluator_kind == "rule"
    )
    latest = session.scalar(base.order_by(AssertionResult.id.desc()).limit(1))
    if latest is None:
        return {"verdict": "not_evaluated", "counts": {}, "items": [], "total": 0}
    rows = list(
        session.scalars(
            base.where(AssertionResult.evaluator_version == latest.evaluator_version).order_by(
                AssertionResult.id
            )
        )
    )
    counts = Counter(row.verdict for row in rows)
    verdict = next((v for v in ("error", "failed", "inconclusive", "passed") if counts[v]), "na")
    ordered = sorted(rows, key=lambda row: row.verdict not in ("failed", "error", "inconclusive"))
    return {
        "verdict": verdict,
        "counts": dict(counts),
        "total": len(rows),
        "version": latest.evaluator_version,
        "items": [
            {
                "id": row.id,
                "metric": metric(row.metric_name),
                "verdict": row.verdict,
                "expected": rule_values(row.expected_json),
                "actual": rule_values(record(row.actual_json).get("value")),
            }
            for row in ordered[:RULE_LIMIT]
        ],
    }


def hosted_snapshot_valid(value):
    return (
        isinstance(value, dict)
        and value.get("status") == "not_applicable"
        and value.get("reason") == BUSINESS_SNAPSHOT_REASON
    )


def refund_count(value):
    if not isinstance(value, list) or any(
        record(row).get("status") != "posted"
        or type(row.get("amount_fen")) is not int
        or not 0 < row["amount_fen"] <= 10**12
        for row in value
    ):
        return None
    return len(value)


def external_receipts(execution, output):
    intents = record(record(execution.timing_json).get("external_intents"))
    sends = [
        (identifier, intent)
        for identifier, intent in intents.items()
        if record(record(intent).get("request")).get("operation") == "execute"
        and intent["request"].get("request_id") == identifier
    ]
    received = sum(intent.get("state") == "received" for _, intent in sends)
    transport = record(record(record(output).get("external_evidence")).get("transport"))
    request_id = transport.get("request_id")
    diagnostic = saved_diagnostic(transport, request_id) if isinstance(request_id, str) else None
    if diagnostic is None:
        diagnostic = next(
            (
                value
                for identifier, intent in reversed(sends)
                if intent.get("state") != "received"
                and (value := saved_diagnostic(intent.get("transport_error"), identifier))
            ),
            None,
        )
    # A late read-back may settle the original request. Keep its original diagnostic
    # separate from the current counts and never forward the raw request or response.
    return {
        "received": received if sends else None,
        "unknown": len(sends) - received if sends else None,
        "diagnostic": {
            key: diagnostic[key] for key in ("error_kind", "http_status") if key in diagnostic
        }
        if diagnostic
        else None,
    }


def trace_excerpt(events):
    relevant = [event for event in events if event["type"] in TRACE_TYPES]
    attention = [event for event in relevant if event["type"] in ATTENTION_TYPES]
    picked = {event["event_id"]: event for event in attention[:4] + relevant[-4:]}
    return [
        {
            "id": event["event_id"],
            "type": event["type"],
            "seq": event["run_seq"],
            "tool": tool
            if isinstance(tool := event["payload"].get("tool"), str) and tool in TOOL_KEYS
            else None,
        }
        for event in sorted(picked.values(), key=lambda value: value["run_seq"])
    ]


def execution_evidence(engine, owner, run_id, execution_id):
    with read_session(engine) as session:
        CaseService.role(session, owner, "operator")
        run, execution = EvaluationService.owned(session, owner, execution_id)
        if run.run_uuid != str(run_id):
            raise AgentError("execution_not_found", "当前运行下找不到该执行。", 404)
        manifest, frozen = run.manifest_json, execution.input_snapshot_json
        content = record(frozen.get("content"))
        cases = manifest.get("cases")
        if (
            content.get("dataset_split") != "dev"
            or not isinstance(cases, list)
            or not cases
            or any(
                record(record(case).get("content")).get("dataset_split") != "dev" for case in cases
            )
        ):
            raise AgentError("copilot_protected_dataset", "运行分析仅用于开发集执行。", 403)
        if (
            canonical_hash(manifest) != run.manifest_hash
            or canonical_hash(content) != frozen.get("content_hash")
            or frozen not in cases
        ):
            raise AgentError("copilot_evidence_integrity", "冻结用例或运行清单校验未通过。", 409)

        bundle = load_evidence(session, run, execution, lock_events=False)
        events = bundle.events or []
        rules = saved_rules(session, execution.id)
        expectation = record(content.get("expected"))
        definitions = expectation.get("assertions")
        if not isinstance(definitions, list):
            raise AgentError("copilot_expectation_missing", "冻结用例缺少测试预期。", 409)
        from app.adapters import domain_of

        adapter = manifest.get("adapter_type", "langgraph_booking")
        domain = domain_of(adapter)
        gaps = {gap.split(":", 1)[0] for gap in bundle.issues + bundle.integrity_errors}
        if domain == "external":
            business = {"kind": "external", **external_receipts(execution, bundle.output)}
        elif domain == "hosted":
            receipt = record(bundle.output).get("hosted_receipt")
            turns = record(receipt).get("turns")
            statuses = (
                [record(item).get("status") for item in turns] if isinstance(turns, list) else []
            )
            business = {
                "kind": "hosted",
                "status": "not_applicable",
                "turns": None,
                "received": None,
                "unknown": None,
            }
            if statuses and all(
                status in ("received", "pending", "unknown", "failed") for status in statuses
            ):
                business.update(
                    turns=len(statuses),
                    received=statuses.count("received"),
                    unknown=statuses.count("pending") + statuses.count("unknown"),
                )
            else:
                gaps.add("hosted_receipt_missing" if receipt is None else "hosted_receipt_invalid")
            if bundle.before is not None and not hosted_snapshot_valid(bundle.before):
                gaps.add("business_before_snapshot_invalid")
            if bundle.after is not None and not hosted_snapshot_valid(bundle.after):
                gaps.add("business_after_snapshot_invalid")
        elif domain == "refund":
            business = {
                "kind": "refund",
                "before": refund_count(bundle.before),
                "after": refund_count(bundle.after),
            }
        else:
            business = {
                "kind": "booking",
                "before": booking_count(bundle.before),
                "after": booking_count(bundle.after),
            }
        if business["kind"] not in {"external", "hosted"}:
            if bundle.before is not None and business["before"] is None:
                gaps.add("business_before_snapshot_invalid")
            if bundle.after is not None and business["after"] is None:
                gaps.add("business_after_snapshot_invalid")
        complete = bundle.complete and not gaps
        return {
            "run_id": run.run_uuid,
            "execution_id": execution.execution_uuid,
            "case_key": content["case_key"],
            "case_revision": content["revision"],
            "attempt": execution.attempt_no,
            "manifest_hash": run.manifest_hash,
            "status": execution.status,
            "task_outcome": execution.task_outcome
            if complete and execution.task_outcome
            else "unknown",
            "terminal": execution.status in TERMINAL,
            "complete": complete,
            "gaps": sorted(gaps),
            "expectations": [
                {"metric": metric(item.get("type")), "values": rule_values(item)}
                for item in definitions[:RULE_LIMIT]
                if isinstance(item, dict)
            ],
            "expectations_total": len(definitions),
            "rules": rules,
            "business": business,
            "event_count": len(events),
            "last_event_id": events[-1]["event_id"] if events else None,
            "events": trace_excerpt(events),
        }
