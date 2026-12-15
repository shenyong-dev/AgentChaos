"""Read only recorded development executions. Never accept caller-supplied transcripts."""

import json
from typing import Literal
from uuid import UUID

from langchain_core.messages import messages_to_dict
from pydantic import Field, model_validator
from sqlalchemy import select

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.copilot.sources import clean, is_development_run
from app.evaluation.service import load_evidence
from app.executors.service import RunService
from app.external.registry import is_external
from app.hosted import MODE, is_hosted
from app.judging.engine import manifest
from app.judging.protocol import messages
from app.models import Target, TargetVersion, TestExecution
from app.schemas.contracts import ContractModel
from app.schemas.judging import RequestID
from app.workbench.service import version_target_name


class Selection(ContractModel):
    run_id: UUID
    execution_id: UUID
    source_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class RunBatchRequest(RequestID):
    scene: Literal["run"]
    selections: list[Selection] = Field(min_length=1, max_length=12)
    share_with_reviewers: Literal[True]

    @model_validator(mode="after")
    def unique(self):
        if len({s.execution_id for s in self.selections}) != len(self.selections):
            raise ValueError("不能重复选择同一条执行。")
        return self


def _source(session, owner, identifier):
    run = RunService.owned_run(session, owner, identifier)
    if run.status not in {"completed", "failed", "cancelled"}:
        raise AgentError("judge_run_active", "运行尚未结束，暂不能抽取样本。", 409)
    manifest = run.manifest_json
    if canonical_hash(manifest) != run.manifest_hash:
        raise AgentError("judge_run_changed", "运行清单校验失败。", 409)
    if not is_development_run(manifest):
        raise AgentError("judge_protected_dataset", "只能从开发集运行中抽取样本。", 403)
    name, version, adapter, target_owner = session.execute(
        select(
            version_target_name(), TargetVersion.version_no, Target.adapter_type, Target.owner_id
        )
        .join_from(TargetVersion, Target, Target.id == TargetVersion.target_id)
        .where(TargetVersion.id == run.target_version_id)
    ).one()
    if (
        run.target_version_id != manifest.get("target_version_id")
        or adapter != manifest.get("adapter_type", "langgraph_booking")
        or ((is_hosted(adapter) or is_external(adapter)) and target_owner != owner)
    ):
        raise AgentError("judge_run_unavailable", "当前身份无法使用此运行。", 403)
    return run, {"target": name, "version": version, "adapter": adapter}


def _invalid(reason):
    raise AgentError("judge_sample_unavailable", reason, 409)


def _dialogue(adapter, execution, output, events, reply):
    hosted = is_hosted(adapter)
    if hosted:
        receipt = output.get("hosted_receipt")
        records = receipt.get("turns") if isinstance(receipt, dict) else None
    elif is_external(adapter) and "external_evidence" in output:
        receipt = output["external_evidence"]
        records = receipt.get("rounds") if isinstance(receipt, dict) else None
    else:
        # Only recorded inputs, including manual follow-ups. Never invent unexecuted turns.
        inputs = {}
        for event in events:
            if event["type"] != "input.received":
                continue
            entry = event["payload"]
            if entry.get("source") == "recovery":
                continue
            key, text = entry.get("request_id"), entry.get("text")
            if not isinstance(key, str) or not key or not isinstance(text, str) or not text.strip():
                _invalid("用户输入缺少完整的请求记录。")
            if inputs.setdefault(key, text) != text:
                _invalid("同一请求标识存在不同输入。")
        if not inputs:
            _invalid("没有可核对的用户输入。")
        return [{"turn": i, "user": text} for i, text in enumerate(inputs.values(), 1)]
    turns = execution.input_snapshot_json["dsl"]["turns"]
    if not isinstance(records, list) or not records or len(records) != len(turns):
        _invalid("对话未完整结束，无法核对最后一轮。")
    dialogue = []
    for i, (turn, record) in enumerate(zip(turns, records, strict=True), 1):
        user = turn.get("user") if isinstance(turn, dict) else None
        if not isinstance(record, dict) or not isinstance(user, str) or not user.strip():
            _invalid("回执缺少对应的对话内容。")
        if hosted:
            if (
                record.get("user") != user
                or record.get("status") != "received"
                or record.get("finish") != "stop"
            ):
                _invalid("模型回执不完整或与输入不一致。")
            answer = record.get("reply")
        else:
            if record.get("turn") != i:
                _invalid("外部回复轮次不一致。")
            answer = record.get("assistant_text")
        if not isinstance(answer, str) or not answer.strip():
            _invalid("对话缺少输入或回复。")
        row = {"turn": i, "user": user}
        if i < len(records):
            row["assistant"] = answer
        elif answer != reply:
            _invalid("最终回复与末轮回执不一致。")
        dialogue.append(row)
    return dialogue


def _sample(session, settings, protocol, run, info, execution):
    adapter = info["adapter"]
    hosted, external = is_hosted(adapter), is_external(adapter)
    mode = MODE if hosted else "external_http" if external else "real_provider"
    if (execution.timing_json or {}).get("gateway_mode") != mode:
        _invalid("未核实真实调用来源，不能使用离线或未知记录。")
    output = execution.final_output_json
    reply = output.get("assistant_text") if isinstance(output, dict) else None
    if not isinstance(reply, str) or not reply.strip():
        _invalid("未收到完整的最终回复。")
    if execution.status not in {"passed", "failed", "inconclusive"}:
        _invalid("执行中断或尚未结束。")
    snapshot = execution.input_snapshot_json
    if snapshot not in run.manifest_json["cases"] or (
        snapshot.get("case_revision_id") != execution.case_revision_id
    ):
        _invalid("执行用例与运行清单不一致。")
    bundle = load_evidence(session, run, execution, lock_events=False)
    if bundle.integrity_errors or bundle.issues:
        _invalid("执行证据缺失或校验失败。")
    events = [e for e in bundle.events if e["attempt"] == execution.attempt_no]
    ends = [e["payload"] for e in events if e["type"] == "execution.completed"]
    if len(ends) != 1 or ends[0].get("output") != output:
        _invalid("最终回复与执行结束记录不一致。")
    dialogue = _dialogue(adapter, execution, output, bundle.events, reply)
    evidence = []
    if not hosted and not external:
        after = ends[0].get("after")
        if not isinstance(after, list) or after != bundle.after:
            _invalid("无法核对业务快照。")
        fields = {
            "room_code",
            "room_id",
            "start_at",
            "end_at",
            "attendees",
            "status",
            "order_id",
            "amount_fen",
        }
        rows = [{k: v for k, v in item.items() if k in fields} for item in after]
        evidence.append({"id": "sql-after", "kind": "execution_after_snapshot", "content": rows})
    scope = (
        "已记录对话，末轮回答单独展示。仅据对话判断，不证明业务操作已完成。"
        if hosted or (external and "external_evidence" in output)
        else "按时间顺序列出本次执行记录的用户输入，仅提供最终回答。"
    )
    payload = clean(
        {"dialogue": dialogue, "dialogue_scope": scope, "reply": reply, "evidence": evidence},
        settings,
    )
    request = {
        "messages": messages_to_dict(messages(protocol, payload)),
        "tools": [],
        "response_format": {"type": "json_object"},
    }
    if len(json.dumps(request, ensure_ascii=False, default=str).encode()) > 32_768:
        _invalid("对话超过单条评价输入限制，未截断原文。")
    source = clean(
        {
            "kind": "recorded_execution",
            "actual_agent_execution": True,
            "run_id": run.run_uuid,
            "execution_id": execution.execution_uuid,
            "target": info["target"],
            "version": info["version"],
            "agent_type": "自建 Agent" if hosted else "外部 Agent" if external else "平台 Agent",
            "case_key": snapshot["content"]["case_key"],
            "repeat_no": execution.repeat_no,
            "attempt": execution.attempt_no,
            "manifest_hash": run.manifest_hash,
        },
        settings,
    )
    return {
        "family_key": canonical_hash(snapshot["content"]),
        "payload": payload,
        "sample_hash": canonical_hash(payload),
        "provenance": source,
        "rule_observation": None,
    }


def preview_run(session, settings, owner, identifier, cursor):
    run, info = _source(session, owner, identifier)
    protocol = manifest(settings)
    executions = session.scalars(
        select(TestExecution)
        .where(TestExecution.run_id == run.id, TestExecution.id > cursor)
        .order_by(TestExecution.id)
        .limit(13)
    ).all()
    items = []
    for execution in executions[:12]:
        row = {
            "execution_id": execution.execution_uuid,
            "repeat_no": execution.repeat_no,
            "case_key": execution.input_snapshot_json["content"]["case_key"],
        }
        try:
            sample = _sample(session, settings, protocol, run, info, execution)
        except AgentError as exc:
            if exc.code != "judge_sample_unavailable":
                raise
            row["reason"] = exc.message
        else:
            row.update(source_hash=canonical_hash(sample), sample=sample)
        items.append(row)
    return {"items": items, "next_cursor": executions[11].id if len(executions) > 12 else None}


def run_dataset(session, settings, owner, body: RunBatchRequest):
    sources = {}
    protocol = manifest(settings)
    samples = []
    for selected in body.selections:
        if selected.run_id not in sources:
            sources[selected.run_id] = _source(session, owner, selected.run_id)
        run, info = sources[selected.run_id]
        execution = session.scalar(
            select(TestExecution).where(
                TestExecution.run_id == run.id,
                TestExecution.execution_uuid == str(selected.execution_id),
            )
        )
        if execution is None:
            raise AgentError("judge_sample_not_found", "找不到所选执行。", 404)
        item = _sample(session, settings, protocol, run, info, execution)
        if canonical_hash(item) != selected.source_hash:
            raise AgentError("judge_sample_changed", "所选证据已变化，请重新预览。", 409)
        samples.append({**item, "id": f"S{len(samples) + 1:03}"})
    dataset = {
        "schema_version": "T17B-run-calibration-1",
        "families": len({s["family_key"] for s in samples}),
        "view": "mixed_evidence",
        "boundary": "来自开发集运行，每条评价一次执行的最终回复。人工选样，不代表全部运行表现。",
        "samples": samples,
    }
    return {**dataset, "dataset_hash": canonical_hash(dataset)}
