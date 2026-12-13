"""Bounded deletion proposals and a strict SQL failure identity, never an LLM verdict."""

from copy import deepcopy

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.reports.analysis import latest_rows

TRIAL_SOURCE = "reduction_trial:T17M"
REPEATS = 3
MAX_CANDIDATES = 2
MAX_VARIANTS = 8

STRATEGY_LABELS = {
    "baseline": "原例基线",
    "legacy_drop_first": "删首轮",
    "legacy_trim_edges": "删首尾轮",
    "dd_second_half": "Delta 二分后半",
    "dd_first_half": "Delta 二分前半",
    "dd_trim_edges": "Delta 去首尾",
    "dd_drop_first": "Delta 删首轮",
    "dd_drop_last": "Delta 删末轮",
    "dd_quarter_complement": "Delta 删中段",
    "dd_bisect_right": "Delta 细化后半",
    "dd_bisect_left": "Delta 细化前半",
    "llm_trace_guided": "AI 轨迹推荐",
}


def input_size(turns):
    return {"turns": len(turns), "utf8_bytes": sum(len(t["user"].encode()) for t in turns)}


def proposals(turns):
    """Start with largest deletions; fixed bounded search, not a shortest-path claim."""
    count = len(turns)
    if count < 2:
        return []
    # Users may choose another deletion set before it is frozen. No word rewriting.
    options = [list(range(1, count)), list(range(1, count - 1)) if count > 2 else [0]]
    result = []
    for keep in options:
        if keep not in [item["keep"] for item in result]:
            result.append({"keep": keep, "turns": [deepcopy(turns[i]) for i in keep]})
    return result[:MAX_CANDIDATES]


def delta_proposals(turns, *, max_candidates=4):
    """Delta Debugging (ddmin) initial binary partitions & edge trims. Never rewrites wording."""
    count = len(turns)
    if count < 2:
        return []
    mid = count // 2
    candidates_spec: list[tuple[str, list[int]]] = [
        ("dd_second_half", list(range(mid, count))),
        ("dd_first_half", list(range(0, mid))),
    ]
    if count >= 3:
        candidates_spec.append(("dd_trim_edges", list(range(1, count - 1))))
    candidates_spec.extend(
        [
            ("dd_drop_first", list(range(1, count))),
            ("dd_drop_last", list(range(0, count - 1))),
        ]
    )
    if count >= 5:
        q = max(1, count // 4)
        candidates_spec.append(
            ("dd_quarter_complement", [i for i in range(count) if not (q <= i < 2 * q)])
        )
        candidates_spec.append(
            ("dd_quarter_complement", [i for i in range(count) if not (2 * q <= i < 3 * q)])
        )
    seen: set[tuple[int, ...]] = set()
    result = []
    for strategy, keep in candidates_spec:
        if not keep or len(keep) >= count:
            continue
        key = tuple(keep)
        if key in seen:
            continue
        seen.add(key)
        result.append(
            {
                "keep": keep,
                "turns": [deepcopy(turns[i]) for i in keep],
                "strategy": strategy,
            }
        )
        if len(result) >= max_candidates:
            break
    return result


def dd_next_splits(turns, current_keep, tried_keeps, *, max_splits=2):
    """Next Delta Debugging binary bisection splits from a verified failing subset."""
    n = len(current_keep)
    if n < 2:
        return []
    mid = n // 2
    raw_specs: list[tuple[str, list[int]]] = [
        ("dd_bisect_right", list(current_keep[mid:])),
        ("dd_bisect_left", list(current_keep[:mid])),
    ]
    if n >= 3:
        raw_specs.extend(
            [
                ("dd_drop_first", list(current_keep[1:])),
                ("dd_drop_last", list(current_keep[:-1])),
            ]
        )
    tried = {tuple(k) for k in tried_keeps}
    tried.add(tuple(current_keep))
    result = []
    for strategy, keep in raw_specs:
        if not keep or len(keep) >= n:
            continue
        key = tuple(keep)
        if key in tried:
            continue
        tried.add(key)
        result.append(
            {
                "keep": keep,
                "turns": subset(turns, keep),
                "strategy": strategy,
            }
        )
        if len(result) >= max_splits:
            break
    return result


def subset(turns, keep):
    if not keep or keep != sorted(set(keep)) or len(keep) >= len(turns):
        raise AgentError("reduction_not_smaller", "只能按原顺序删除完整轮次，须至少保留一轮。", 400)
    if keep[0] < 0 or keep[-1] >= len(turns):
        raise AgentError("reduction_index_invalid", "保留轮次超出原对话范围。", 400)
    return [deepcopy(turns[i]) for i in keep]


def proof_ready(execution):
    integrity = execution.get("evidence_integrity", {})
    return (
        integrity.get("complete") is True
        and not integrity.get("errors")
        and execution.get("attempt") == 1
        and not execution.get("external_user_inputs")
    )


def signature(execution):
    """V1 supports count invariants with complete SQL, object fields and rule inputs."""
    if (
        execution.get("status") != "failed"
        or not proof_ready(execution)
        or not isinstance(execution.get("after"), list)
        or not isinstance(execution.get("before"), list)
    ):
        return None
    rows = [
        r
        for r in latest_rows(execution.get("assertions", []))
        if r.get("metric") == "booking_count"
        and r.get("evaluator_kind") == "rule"
        and r.get("verdict") == "failed"
        and r.get("expected", {}).get("type") == "booking_count"
    ]
    if len(rows) != 1:
        return None
    row = rows[0]
    actual = row.get("actual") or {}
    observed = actual.get("value")
    if not isinstance(observed, dict):
        return None
    count = observed.get("active_count")
    expected_count = row["expected"].get("equals")
    bookings = execution["after"]
    fields = ("room_code", "start_at", "end_at", "attendees", "status")
    if (
        type(count) is not int
        or type(expected_count) is not int
        or count == expected_count
        or any(not isinstance(row, dict) for row in bookings + execution["before"])
        or count != sum(b.get("status") == "confirmed" for b in bookings)
    ):
        return None
    if not actual.get("evaluator") or not actual.get("input_hash") or not row.get("evidence_refs"):
        return None
    if any(any(key not in b for key in fields) for b in bookings + execution["before"]):
        return None
    value = {
        "invariant": "booking_count",
        "metric": row["metric"],
        "expected": row["expected"],
        "actual_count": count,
        "evaluator": actual["evaluator"],
        "before": sorted(
            [{k: b[k] for k in fields} for b in execution["before"]], key=canonical_hash
        ),
        "after": sorted([{k: b[k] for k in fields} for b in bookings], key=canonical_hash),
    }
    return {"value": value, "hash": canonical_hash(value), "assertion_id": row["id"]}


def universal_signature(execution, *, assertion_id=None, expected_hint=None):
    """Identify a supported business-rule failure using the exact observed deviation."""
    if execution.get("status") != "failed" or not proof_ready(execution):
        return None

    hint = expected_hint or {}
    if hint.get("invariant") in (None, "booking_count"):
        found = signature(execution)
        if found and (assertion_id is None or found["assertion_id"] == assertion_id):
            return found
        if hint.get("invariant") == "booking_count":
            return None
    if hint and hint.get("invariant") != "rule_assertion":
        return None

    case = execution["case"]
    adapter = (case.get("dsl") or {}).get("adapter_type") or (
        case.get("content", {}).get("fixture", {}).get("adapter_type")
    )
    for row in latest_rows(execution.get("assertions", [])):
        if row["verdict"] != "failed" or (assertion_id is not None and row["id"] != assertion_id):
            continue
        if hint and (row["key"], row["metric"]) != (hint["assertion_key"], hint["metric"]):
            continue
        actual = row.get("actual") or {}
        observed = actual.get("value")
        if (
            not actual.get("input_hash")
            or not actual.get("evaluator")
            or not row.get("evidence_refs")
            or not isinstance(observed, dict)
        ):
            continue
        expected = row["expected"]
        if (
            row["metric"] == "reply_literals"
            and expected.get("type") == "reply_literals"
            and ((adapter or "").startswith(("hosted_dialogue:", "external_http:")))
        ):
            reply = (execution.get("output") or {}).get("assistant_text")
            if not isinstance(reply, str):
                continue
            detail = {
                "missing": [v for v in expected.get("contains", []) if v not in reply],
                "forbidden_present": [v for v in expected.get("excludes", []) if v in reply],
            }
            if not any(detail.values()) or any(
                observed.get(key) != values for key, values in detail.items()
            ):
                continue
        elif (
            row["metric"] == "refund.ledger"
            and expected.get("type") == "refund_ledger"
            and (adapter == "reference_refund")
        ):
            detail = refund_deviation(execution, expected, observed)
            if detail is None:
                continue
        else:
            continue
        value = {
            "invariant": "rule_assertion",
            "adapter_type": adapter,
            "metric": row["metric"],
            "assertion_key": row["key"],
            "expected": expected,
            "evaluator": actual["evaluator"],
            "failure_detail": detail,
        }
        return {"value": value, "hash": canonical_hash(value), "assertion_id": row["id"]}
    return None


def refund_deviation(execution, expected, observed):
    fields = ("order_id", "amount_fen", "status")
    snapshots = {}
    for phase in ("before", "after"):
        rows = execution.get(phase)
        if not isinstance(rows, list) or any(
            not isinstance(row, dict)
            or any(key not in row for key in fields)
            or type(row["amount_fen"]) is not int
            or row["amount_fen"] <= 0
            or row["status"] != "posted"
            for row in rows
        ):
            return None
        snapshots[phase] = sorted(
            [{key: row[key] for key in fields} for row in rows], key=canonical_hash
        )
    after = snapshots["after"]
    count, total = len(after), sum(row["amount_fen"] for row in after)
    if any(type(observed.get(key)) is not int for key in ("count", "total_fen")) or (
        observed["count"],
        observed["total_fen"],
    ) != (count, total):
        return None
    if (count, total) == (expected["count"], expected["total_fen"]) and all(
        row["order_id"] == expected["order_id"] for row in after
    ):
        return None
    return snapshots


def repeat_summary(expected, observations, *, planned=REPEATS):
    counts = {"same_failure": 0, "different_failure": 0, "not_reproduced": 0, "unproven": 0}
    details = []
    expected_val = (expected or {}).get("value") or {}
    use_v1 = expected_val.get("invariant") == "booking_count"
    seen = set()
    for item in observations:
        identifier = item.get("execution_id")
        if not identifier or identifier in seen or not proof_ready(item):
            counts["unproven"] += 1
            details.append({"execution_id": identifier, "outcome": "unproven"})
            continue
        seen.add(identifier)
        found = signature(item) if use_v1 else universal_signature(item, expected_hint=expected_val)
        if not found and not use_v1 and item.get("status") == "failed":
            # Check if a different failure occurred when evidence is complete
            found = universal_signature(item)
        state = (
            "same_failure"
            if found and found["hash"] == expected["hash"]
            else "different_failure"
            if found
            else "not_reproduced"
            if item.get("status") == "passed"
            else "unproven"
        )
        counts[state] += 1
        details.append({"execution_id": item.get("execution_id"), "outcome": state})
    valid = counts["same_failure"] + counts["different_failure"] + counts["not_reproduced"]
    return {
        **counts,
        "valid": valid,
        "planned": planned,
        "observed": len(observations),
        "verified": len(observations) == planned and counts["same_failure"] == planned,
        "rate": counts["same_failure"] / valid if valid else None,
        "details": details,
    }


def conditions(report, execution):
    manifest = report["run"]["manifest"]
    content = execution["case"]["content"]
    result = {
        **{
            key: manifest.get(key)
            for key in (
                "target_version_id",
                "target",
                "limits",
                "fault_profile",
                "roles",
                "pricing",
                "evaluation",
                "trace_schema",
                "relation_comparator",
            )
        },
        "budget": report["run"]["budget"],
        "seed": execution["seed"],
        "expected": content["expected"],
        "fixture": content["fixture"],
        "gateway_mode": execution["gateway_mode"],
    }
    adapter_type = manifest.get("adapter_type")
    if adapter_type and adapter_type != "langgraph_booking":
        result["adapter_type"] = adapter_type
    if manifest.get("external_fault"):
        result["external_fault"] = manifest["external_fault"]
        if manifest.get("external_fault_turn") is not None:
            result["external_fault_turn"] = manifest["external_fault_turn"]
    if "credential_generation" in manifest:
        result["credential_generation"] = manifest["credential_generation"]
    return result


def usage_metrics(observations):
    tickets = [
        t for item in observations for t in (item.get("usage") or {}).get("tickets", {}).values()
    ]
    settled = [
        t for t in tickets if t.get("state") == "settled" and isinstance(t.get("usage"), dict)
    ]
    unknown = len(tickets) - len(settled)
    known_input = sum(t["usage"]["input_tokens"] for t in settled)
    known_output = sum(t["usage"]["output_tokens"] for t in settled)
    return {
        "observed_calls": len(tickets),
        "unknown_calls": unknown,
        "known_input_tokens": known_input,
        "known_output_tokens": known_output,
        "input_tokens": known_input if tickets and not unknown else None,
        "estimated_microusd": sum(t.get("estimate_microusd", 0) for t in settled)
        if tickets and not unknown
        else None,
        "unknown_reservation_microusd": sum(
            t.get("upper_microusd", 0) for t in tickets if t not in settled
        ),
    }
