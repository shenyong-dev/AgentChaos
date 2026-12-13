"""Pure report calculations. No model calls, inferred causal labels or rewritten verdicts."""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from app.agents.versions import canonical_hash
from app.external.registry import is_external

TERMINAL = {"passed", "failed", "inconclusive", "error", "cancelled", "skipped"}


def reporter_manifest():
    return {
        "version": "T15-v1",
        "sources": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(Path(__file__).parent.glob("*.py"))
        },
    }


def encoded(value):
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, default=str) + "\n"
    ).encode()


def latest_rows(rows, kind="rule"):
    found = [
        row for row in rows
        if row["evaluator_kind"] == kind
        and (kind != "ai" or not row["evaluator_version"].startswith("S04-"))
    ]
    if not found:
        return []
    version = max(found, key=lambda row: row["id"])["evaluator_version"]
    return [row for row in found if row["evaluator_version"] == version]


def verdict(rows):
    if not rows:
        return "not_evaluated"
    for status in ("error", "failed", "inconclusive"):
        if any(row["verdict"] == status for row in rows):
            return status
    return "passed" if any(row["verdict"] == "passed" for row in rows) else "na"


def eligible_rule_evidence(execution):
    return (
        execution["status"] in {"passed", "failed", "inconclusive"}
        and execution["evidence_integrity"]["complete"]
    )


def statistics(executions):
    statuses, rules, goals, ai = Counter(), Counter(), Counter(), Counter()
    attempts = 0
    usage = []
    for execution in executions:
        status = execution["status"]
        statuses[status] += 1
        attempts += execution["attempt"]
        rows = latest_rows(execution["assertions"])
        result = verdict(rows)
        eligible = eligible_rule_evidence(execution)
        excluded = (
            "excluded_" + status
            if status not in {"passed", "failed", "inconclusive"}
            else "evidence_incomplete"
        )
        rules[result if eligible else excluded] += 1
        goal = (rows[0].get("actual", {}).get("task_outcome") if rows else None) or "unknown"
        goals[goal if eligible else excluded] += 1
        ai[verdict(latest_rows(execution["assertions"], "ai"))] += 1
        usage.append({"execution_id": execution["execution_id"], "reported": execution["usage"]})
    denominator = rules["passed"] + rules["failed"]
    goal_denominator = goals["fulfilled"] + goals["not_fulfilled"]
    return {
        "planned_executions": len(executions),
        "unique_cases": len({execution["case_hash"] for execution in executions}),
        "attempts_including_recovery": attempts,
        "execution_status_counts": dict(statuses),
        "rule_outcomes": dict(rules),
        "reliability": {
            "numerator": rules["passed"],
            "denominator": denominator,
            "rate": rules["passed"] / denominator if denominator else None,
            "unit": "execution, latest rule version; repeats are not independent families",
            "exclusions": {
                key: count for key, count in rules.items() if key not in ("passed", "failed")
            },
        },
        "task_outcomes": dict(goals),
        "task_fulfilment": {
            "numerator": goals["fulfilled"],
            "denominator": goal_denominator,
            "rate": goals["fulfilled"] / goal_denominator if goal_denominator else None,
            "exclusions": {
                key: value
                for key, value in goals.items()
                if key not in {"fulfilled", "not_fulfilled"}
            },
        },
        "ai_assistance_outcomes": dict(ai),
        "usage_records": usage,
        "usage_boundary": (
            "Reported usage is retained verbatim. Missing/unknown is not zero or a provider bill."
        ),
    }


def external_config(target):
    value = target.get("external")
    return value if isinstance(value, dict) else {}


def observed_rule_evaluators(executions):
    hashes = set()
    for execution in executions:
        for row in latest_rows(execution["assertions"]):
            actual = row.get("actual")
            evaluator = actual.get("evaluator") if isinstance(actual, dict) else None
            version = evaluator.get("version") if isinstance(evaluator, dict) else None
            if not isinstance(version, str) or not version.strip() or version == "unrecorded":
                return None
            hashes.add(canonical_hash(evaluator))
    return sorted(hashes) or None


def condition_projection(report, *, external_contract_field):
    manifest = report["run"]["manifest"]
    target = manifest.get("target", {})
    cases = manifest.get("cases")
    fault = manifest.get("fault_profile")
    adapter = manifest.get("adapter_type", "langgraph_booking")
    retrieval = target.get("retrieval") if isinstance(target.get("retrieval"), dict) else {}
    retrieval_mode = retrieval.get("mode")
    documents = retrieval.get("documents")
    tools = target.get("tools")
    from app.adapters import comparison_model_projection, comparison_na_flags

    model = comparison_model_projection(
        adapter,
        target,
        manifest,
        retrieval_mode=retrieval_mode,
        external_contract_field=external_contract_field,
    )
    no_local_knowledge, no_local_tools = comparison_na_flags(adapter, retrieval_mode)
    knowledge_documents = documents if isinstance(documents, list) else None
    if no_local_knowledge and documents == []:
        knowledge_documents = "not_applicable"
    tool_contracts = tools if isinstance(tools, (list, dict)) else None
    if no_local_tools and tools == []:
        tool_contracts = "not_applicable"
    return {
        "target_id": report["target"]["target_id"],
        "case_hashes": sorted(case.get("content_hash", "missing") for case in cases)
        if cases
        else None,
        "repetitions": manifest.get("repetitions"),
        "seed": manifest.get("seed"),
        "fault": {"type": manifest["external_fault"], "turn": manifest.get("external_fault_turn")}
        if manifest.get("external_fault")
        else fault.get("config_hash")
        if isinstance(fault, dict)
        else "control"
        if "fault_profile" in manifest or "external_fault" in manifest
        else None,
        "limits": manifest.get("limits"),
        "run_budgets": {
            key: value
            for key, value in report["run"]["budget"].items()
            if key not in {"authorization_id", "authorization_unlimited"}
        },
        "model": model,
        "knowledge_documents": knowledge_documents,
        "tool_contracts": tool_contracts,
        "trace_schema": manifest.get("trace_schema"),
        "rule_evaluator": manifest.get("evaluation"),
        "observed_rule_evaluators": observed_rule_evaluators(report["executions"]),
        "relation_comparator": manifest.get("relation_comparator", "not_applicable"),
        "gateway_modes": sorted(
            {execution.get("gateway_mode") or "unrecorded" for execution in report["executions"]}
        ),
        "external_user_inputs": sorted(
            [
                execution["case_hash"],
                execution["repeat_no"],
                execution.get("external_user_inputs", []),
            ]
            for execution in report["executions"]
        ),
    }


def compare_external_faults(normal, fault):
    """Pair terminal executions of the same mapped case with one declared fault difference."""
    baseline, comparison = normal["run"]["manifest"], fault["run"]["manifest"]
    keys = (
        "target_version_id", "credential_generation", "repetitions", "seed", "limits", "evaluation",
    )
    different = [key for key in keys if baseline.get(key) != comparison.get(key)]
    if baseline["target"].get("config_hash") != comparison["target"].get("config_hash"):
        different.append("target_config")
    if baseline.get("cases") != comparison.get("cases"):
        different.append("cases")
    if normal["run"]["budget"] != fault["run"]["budget"]:
        different.append("budget")
    from app.schemas.runs import EXTERNAL_FAULTS

    if (
        baseline.get("external_fault") is not None
        or baseline.get("external_fault_turn") is not None
        or comparison.get("external_fault") not in EXTERNAL_FAULTS
    ):
        different.append("fault_design")
    right = {(x["case_hash"], x["repeat_no"]): x for x in fault["executions"]}
    pairs = []

    def evidence_view(item):
        out = item.get("output") or {}
        output = out.get("external_evidence") or {}
        transport = output.get("transport", {})
        hosted_receipt = out.get("hosted_receipt") or {}
        if not transport and hosted_receipt:
            h_turns = hosted_receipt.get("turns") or []
            last_turn = h_turns[-1] if h_turns else {}
            transport = {
                "status": last_turn.get("status"),
                "error_kind": last_turn.get("code"),
                "tool_fault_observed": any(
                    call.get("fault_injected")
                    for turn in h_turns
                    for call in (turn.get("tool_calls") or [])
                ),
            }
        fault_turn = next(
            (row["turn"] for row in output.get("rounds", []) if row.get("fault")),
            next(
                (
                    idx + 1
                    for idx, turn in enumerate(hosted_receipt.get("turns") or [])
                    if turn.get("simulated_fault")
                ),
                item.get("observed_external_fault_turn"),
            ),
        )
        return {
            "execution": item["execution_id"],
            "status": item["status"],
            "transport": transport.get("status"),
            "transport_kind": transport.get("error_kind"),
            "fault_turn": fault_turn,
            "fault_observed": transport.get("tool_fault_observed"),
            "evidence_complete": item.get("evidence_integrity", {}).get("complete", False),
            "checks": [
                {"key": row["key"], "metric": row["metric"], "verdict": row["verdict"],
                 "reason": row["reason"], "actual": row.get("actual", {}).get("value")}
                for row in latest_rows(item["assertions"])
                if row["metric"].startswith("external")
                or row["metric"] in {"reply_literals", "reply_json_equals"}
            ],
        }

    for execution in normal["executions"]:
        peer = right.get((execution["case_hash"], execution["repeat_no"]))
        if peer:
            pairs.append({
                "case_key": execution["case_key"], "repeat_no": execution["repeat_no"],
                "normal": evidence_view(execution), "fault": evidence_view(peer),
            })
    if len(pairs) != len(normal["executions"]) or len(pairs) != len(right):
        different.append("execution_pair")
    return {
        "schema": "external-fault-pair-v1",
        "normal_run": normal["run"]["run_id"],
        "fault_run": fault["run"]["run_id"],
        "fault": comparison.get("external_fault"),
        "fault_turn": comparison.get("external_fault_turn"),
        "conditions_match": not different,
        "differences": different,
        "pairs": pairs,
    }


def target_details(report):
    manifest = report["run"]["manifest"]
    target = manifest.get("target", {})
    details = {
        key: target.get(key)
        for key in ("config_hash", "baseline", "prompt_hash", "sources", "context", "retrieval")
    }
    if is_external(manifest.get("adapter_type")):
        service = external_config(target)
        card = service.get("card") if isinstance(service.get("card"), dict) else {}
        details["external_revision"] = card.get("revision")
        details["external_entry_hash"] = service.get("entry_hash")
    return details


def compare(left, right):
    # Older registrations can only establish an identical full external configuration.
    contract_field = (
        "contract_hash"
        if all(
            external_config(report["run"]["manifest"].get("target", {})).get("contract_hash")
            for report in (left, right)
        )
        else "entry_hash"
    )
    before, after = (
        condition_projection(report, external_contract_field=contract_field)
        for report in (left, right)
    )
    checks = []
    for key in before:
        missing = before[key] is None or after[key] is None
        if key in {"case_hashes", "limits", "run_budgets"}:
            missing = not before[key] or not after[key]
        if key in {"knowledge_documents", "tool_contracts"}:
            missing = (before[key] != "not_applicable" and not before[key]) or (
                after[key] != "not_applicable" and not after[key]
            )
        if key == "case_hashes":
            missing = missing or any(
                not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                for value in (before[key] or []) + (after[key] or [])
            )
        if key == "model":
            missing = any(value is None for value in before[key].values()) or any(
                value is None for value in after[key].values()
            )
        if key == "gateway_modes":
            missing = not before[key] or not after[key] or "unrecorded" in before[key] + after[key]
        checks.append(
            {
                "condition": key,
                "left": before[key],
                "right": after[key],
                "status": "missing"
                if missing
                else "match"
                if before[key] == after[key]
                else "mismatch",
            }
        )
    valid = all(check["status"] == "match" for check in checks)
    paired = []
    right_executions = {
        (execution["case_hash"], execution["repeat_no"]): execution
        for execution in right["executions"]
    }
    for execution in left["executions"]:
        peer = right_executions.get((execution["case_hash"], execution["repeat_no"]))
        if peer:
            paired.append(
                {
                    "case_key": execution["case_key"],
                    "repeat_no": execution["repeat_no"],
                    "left_execution": execution["execution_id"],
                    "right_execution": peer["execution_id"],
                    "left_rule": verdict(latest_rows(execution["assertions"])),
                    "right_rule": verdict(latest_rows(peer["assertions"])),
                    "left_eligible": eligible_rule_evidence(execution),
                    "right_eligible": eligible_rule_evidence(peer),
                }
            )
    rates = [report["statistics"]["reliability"]["rate"] for report in (left, right)]
    left_target, right_target = target_details(left), target_details(right)
    return {
        "left_run": left["run"]["run_id"],
        "right_run": right["run"]["run_id"],
        "conditions_match": valid,
        "checks": checks,
        "paired_executions": paired,
        "left_statistics": left["statistics"],
        "right_statistics": right["statistics"],
        "reliability_rate_delta": rates[1] - rates[0]
        if valid and all(rate is not None for rate in rates)
        else None,
        "target_changes": {
            key: {"left": left_target.get(key), "right": right_target.get(key)}
            for key in dict.fromkeys([*left_target, *right_target])
            if left_target.get(key) != right_target.get(key)
        },
        "formal_v0_v1_experiment": False,
        "boundary": (
            "Development run comparison of the whole target version. Matching conditions "
            "do not establish a formal V0/V1 experiment, single-factor causality or significance."
        ),
    }


def candidate_fingerprint(report, execution, row):
    return canonical_hash(
        {
            "target_id": report["target"]["target_id"],
            "case_hash": execution["case_hash"],
            "assertion_key": row["key"],
            "evaluator_kind": row["evaluator_kind"],
            "metric": row["metric"],
            "expected": row["expected"],
            "evaluator": row.get("actual", {}).get("evaluator"),
            "fault": report["run"]["manifest"].get("fault_profile"),
        }
    )


def markdown(report):
    stats = report["statistics"]
    reliability = stats["reliability"]
    value = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, default=str)
    fence = "`" * max(
        3, max((len(match.group()) + 1 for match in re.finditer(r"`+", value)), default=3)
    )
    return (
        "# AgentChaos 运行报告\n\n"
        f"运行：{report['run']['run_id']}\n\n"
        f"计划执行 {stats['planned_executions']}；不同用例 {stats['unique_cases']}；"
        f"含恢复尝试 {stats['attempts_including_recovery']}。\n\n"
        f"有效规则通过 {reliability['numerator']} / {reliability['denominator']}；"
        "零分母不提供通过率。\n\n"
        "取消、平台错误、证据不足与AI辅助结论分别计数。复核另存，不覆盖原判定；缺陷候选需人工确认。\n\n"
        "下列冻结JSON保留分母、排除项、配置、执行ID、原始判定与证据引用。完整事件和文件哈希见同批证据ZIP。\n\n"
        f"{fence}json\n{value}\n{fence}\n"
    ).encode()
