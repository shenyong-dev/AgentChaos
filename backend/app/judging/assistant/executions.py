"""Daily development-run evaluation and append-only auxiliary results."""

import json
import time
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5

from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.gateway import ModelGateway
from app.agents.versions import canonical_hash
from app.copilot.sources import clean, is_development_run
from app.core.roles import permits
from app.evaluation.service import EvaluationService, latest_rule_assertions, load_evidence
from app.executors.control import TERMINAL, advisory
from app.executors.service import RunService
from app.judging import evidence
from app.judging.assistant import (
    ASSISTANT_PROTOCOL_VERSION,
    assistant_authorization,
    assistant_manifest,
    assistant_messages,
    assistant_observed_payload,
    eligible_average,
    interpret_assistant,
)
from app.judging.budget import JudgeBudget
from app.judging.engine import THRESHOLD
from app.judging.protocol import parse_response
from app.judging.service import JudgeService
from app.models import Artifact, AssertionResult, TestExecution, TestRun
from app.schemas.judging import ExecutionJudgeRequest, RubricDimension

BATCH_TTL_SECONDS = 86_400
BATCH_STALE_SECONDS = 300
BATCH_WORK_SECONDS = 210
BATCH_ACTIVE = {"queued", "running"}
BATCH_SKIP_EVIDENCE = {
    "judge_evidence_incomplete", "judge_evidence_integrity",
    "judge_knowledge_unavailable", "judge_input_limit",
}


def require_development_run(run):
    if not is_development_run(run.manifest_json):
        raise AgentError("judge_protected_dataset", "日常评判仅适用于开发集运行。", 403)


def _request_generation(session, run_id, request_meta):
    rows = session.scalars(
        select(Artifact)
        .where(
            Artifact.run_id == run_id,
            Artifact.kind == "judge_request",
            Artifact.metadata_json["phase"].as_string().in_(
                ("execution_request", "execution_reuse")
            ),
            Artifact.metadata_json["judge_mode"].as_string() == "assistant",
            Artifact.metadata_json["request_id"].as_string() == request_meta["request_id"],
        )
        .order_by(Artifact.id)
    )
    for row in rows:
        saved = row.metadata_json
        if "execution_id" not in saved:
            original = evidence.read(row)
            saved = {
                "execution_id": original["execution_id"],
                "rubric_hash": original["protocol"]["rubric_hash"],
                "source_mode": original["mode"],
            }
        if saved["execution_id"] != request_meta["execution_id"]:
            continue
        if any(saved[key] != request_meta[key] for key in ("rubric_hash", "source_mode")):
            raise AgentError(
                "judge_execution_request_conflict", "相同请求标识的评判参数不一致。", 409
            )
        return row.metadata_json["generation_id"]


def _execution_receipt(session, run_id, generation):
    rows = list(
        session.scalars(
            select(Artifact)
            .where(
                Artifact.run_id == run_id,
                Artifact.metadata_json["generation_id"].as_string() == generation,
            )
            .order_by(Artifact.id)
        )
    )
    for row in rows:
        if row.metadata_json.get("phase") == "execution_result":
            return evidence.read(row)
    if rows:
        raise AgentError(
            "judge_execution_incomplete", "已有调用尝试，保留证据，不自动再次付费。", 409
        )


def dimension_summary(latest_by_exec):
    scores = {}
    quality = {}
    for exec_id, item in latest_by_exec.items():
        if item["status"] == "error":
            continue
        for dim in item["assessment"]["dimensions"]:
            key = dim["key"]
            row = quality.setdefault(key, {
                "key": key, "name": dim["name"], "insufficient": [], "low_confidence": [],
            })
            if dim["label"] == "insufficient":
                row["insufficient"].append(exec_id)
            elif dim["confidence"] < THRESHOLD:
                row["low_confidence"].append(exec_id)
            else:
                scores.setdefault(key, []).append(dim["score"])
    averages = [
        {
            "key": key, "name": quality[key]["name"],
            "average_score": round(sum(values) / len(values), 2), "count": len(values),
        }
        for key, values in scores.items()
    ]
    return averages, list(quality.values())


class AssistantExecutionService:
    def __init__(self, engine, redis, settings, *, gateway_factory=None):
        self.engine, self.redis, self.settings = engine, redis, settings
        self.gateway_factory = gateway_factory
        self.source_mode = "offline_double" if gateway_factory else "real_provider"

    def evaluate(self, owner, identifier, request):
        protocol = assistant_manifest(self.settings, request.rubric)
        request_meta = {
            "judge_mode": "assistant",
            "judge_protocol": ASSISTANT_PROTOCOL_VERSION,
            "request_id": str(request.request_id),
            "execution_id": str(identifier),
            "rubric_hash": protocol["rubric_hash"],
            "source_mode": self.source_mode,
        }
        with advisory(self.engine, "judge-execution:" + str(identifier)):
            with Session(self.engine) as session, session.begin():
                JudgeService.role(session, owner, "operator")
                run, execution = EvaluationService.owned(session, owner, identifier, lock=True)
                require_development_run(run)
                if execution.status not in TERMINAL:
                    raise AgentError(
                        "judge_evidence_incomplete",
                        "执行尚未结束，请等待终态后再发起 AI 辅助评价。",
                        409,
                    )
                run_id = run.id
                generation = _request_generation(session, run_id, request_meta)
                if generation is not None:
                    return _execution_receipt(session, run_id, generation)

                bundle = load_evidence(session, run, execution)
                payload = assistant_observed_payload(
                    session, bundle, execution, run, self.settings
                )
                if not payload.get("reply") and not payload.get("evidence"):
                    raise AgentError(
                        "judge_evidence_incomplete",
                        "当前执行尚无可供辅助评价的回复或轨迹证据。",
                        409,
                    )
                run_uuid = run.run_uuid
                execution_id = execution.id
                digest = canonical_hash(
                    {"payload": payload, "protocol": protocol, "source_mode": self.source_mode}
                )
                batch = str(uuid5(UUID(str(identifier)), digest))
                existing = _execution_receipt(session, run_id, batch)
                if existing is not None:
                    evidence.append(
                        session, self.settings, None, batch, "judge_request",
                        {"execution_id": str(identifier), "input_hash": digest},
                        {**request_meta, "phase": "execution_reuse"},
                        run_id=run_id,
                    )
                    return existing
                frozen = {
                    "role": "judge",
                    "judge_mode": "assistant",
                    "execution_id": str(identifier),
                    "payload": payload,
                    "protocol": protocol,
                    "input_hash": digest,
                    "mode": self.source_mode,
                }

            messages = assistant_messages(protocol, payload)
            admitted = False

            def record(stage, value):
                nonlocal admitted
                with Session(self.engine) as s, s.begin():
                    if stage in {"reserved", "offline_request"}:
                        evidence.append(
                            s, self.settings, None, batch, "judge_request", frozen,
                            {**request_meta, "phase": "execution_request"},
                            run_id=run_id,
                        )
                    if stage != "offline_request":
                        evidence.append(
                            s, self.settings, None, batch, "judge_call", value,
                            {"phase": stage, "judge_mode": "assistant",
                             "judge_protocol": ASSISTANT_PROTOCOL_VERSION},
                            run_id=run_id,
                        )
                if stage in {"reserved", "offline_request"}:
                    admitted = True

            budget = JudgeBudget(self.redis, self.settings, "execution:" + str(identifier), record)

            def check_actor():
                with Session(self.engine) as s:
                    JudgeService.role(s, owner, "operator")

            if self.gateway_factory:
                gateway = self.gateway_factory(batch)
                record("offline_request", None)
            else:
                assistant_authorization(self.settings)
                budget.check_ready()
                gateway = ModelGateway(
                    self.settings,
                    budget,
                    role="judge",
                    audit_directory=evidence.ROOT / "provider" / batch,
                )
            try:
                message, raw = gateway.invoke(
                    messages,
                    [],
                    deadline=time.monotonic() + 60,
                    **(
                        {} if self.gateway_factory
                        else {"max_attempts": 1, "authorize_attempt": check_actor}
                    ),
                )
                record("provider", raw)
                try:
                    result = interpret_assistant(
                        parse_response(message.content), payload, protocol["rubric"]
                    )
                except (ValueError, TypeError):
                    result = {
                        "status": "error",
                        "reason": "judge_invalid_json",
                        "needs_review": True,
                    }
                result["usage"] = raw.get("usage")
                result["call_id"] = raw.get("call_id")
            except AgentError as exc:
                if not admitted:
                    raise
                if getattr(exc, "agent_record", None):
                    record("provider_error", exc.agent_record)
                result = {"status": "error", "reason": exc.code, "needs_review": True}
            result.update(
                {
                    "execution_id": str(identifier),
                    "run_id": run_uuid,
                    "input_hash": digest,
                    "protocol": protocol,
                    "judge_mode": "assistant",
                    "calibration_batch_id": None,
                    "mode": frozen["mode"],
                    "source": "ai_assistance_only",
                    "created_at": datetime.now(UTC).isoformat(),
                }
            )
            result = clean(result, self.settings)
            result["result_hash"] = canonical_hash(result)
            ref_map = {
                "business_snapshot": (
                    f"snapshot:{identifier}:output"
                    if payload["adapter_type"].startswith(("hosted_dialogue:", "external_"))
                    else f"snapshot:{identifier}:after"
                ),
                "reply": f"snapshot:{identifier}:output",
                "dialogue": f"execution:{identifier}:input",
                "trace_events": f"execution:{identifier}:events",
                "manual_inputs": f"execution:{identifier}:events",
                "rule_assertions": f"execution:{identifier}:assertions",
                "public_rules": f"manifest:{run_uuid}:target:retrieval",
            }
            assessment = result.get("assessment")
            dimensions = assessment["dimensions"] if assessment else []
            with Session(self.engine) as s, s.begin():
                s.add(AssertionResult(
                    execution_id=execution_id,
                    assertion_key="assistant.rubric",
                    metric_name="assistant_rubric",
                    evaluator_kind="ai",
                    evaluator_version="S04-" + digest[:40],
                    verdict=result["status"],
                    expected_json={"rubric_hash": protocol["rubric_hash"]},
                    actual_json={
                        "dimensions": dimensions,
                        "average_score": assessment["average_score"] if assessment else None,
                        "input_hash": digest,
                        "task_outcome": "not_evaluated",
                    },
                    evidence_refs_json=list(dict.fromkeys(
                        ref_map[ref] for dim in dimensions for ref in dim["evidence_refs"]
                    )),
                    reason=(
                        "日常辅助评判，逐项依据见评判记录。"
                        if assessment else result["reason"]
                    ),
                    judge_usage_json=result.get("usage"),
                ))
                evidence.append(
                    s,
                    self.settings,
                    None,
                    batch,
                    "judge_result",
                    result,
                    {"phase": "execution_result", "judge_mode": "assistant",
                     "judge_protocol": ASSISTANT_PROTOCOL_VERSION},
                    run_id=run_id,
                )
            return result

    def evaluate_run_assistant(self, owner, run_uuid, request):
        selected, total_eligible, cursor = self._select_batch_executions(owner, run_uuid, request)

        completed = 0
        visited = 0
        errors = []
        for exec_uuid in selected:
            sub_request = ExecutionJudgeRequest(
                request_id=uuid5(request.request_id, exec_uuid),
                mode="assistant",
                rubric=request.rubric,
            )
            try:
                result = self.evaluate(owner, UUID(exec_uuid), sub_request)
            except AgentError as exc:
                errors.append({"execution_id": exec_uuid, "code": exc.code, "message": exc.message})
                if exc.code in BATCH_SKIP_EVIDENCE:
                    cursor = exec_uuid
                    visited += 1
                    continue
                break
            cursor = exec_uuid
            visited += 1
            if result["status"] == "error":
                errors.append({
                    "execution_id": exec_uuid,
                    "code": result["reason"],
                    "message": "本条评判未完成，请核对原回执后继续。",
                })
                break
            completed += 1

        rubric_hash = assistant_manifest(self.settings, request.rubric)["rubric_hash"]
        summary = self.run_assistant_summary(owner, run_uuid, rubric_hash=rubric_hash)
        summary["batch_requested"] = len(selected)
        summary["batch_completed"] = completed
        summary["batch_errors"] = errors
        summary["batch_remaining"] = total_eligible - visited
        summary["next_after_execution_id"] = cursor if summary["batch_remaining"] else None
        return summary

    def run_assistant_summary(self, owner, run_uuid, *, rubric_hash=None, include_latest_job=False):
        if rubric_hash is None:
            rubric_hash = assistant_manifest(self.settings)["rubric_hash"]
        with Session(self.engine) as session:
            account = JudgeService.role(session, owner)
            if permits(account.role, "reviewer"):
                run = session.scalar(select(TestRun).where(TestRun.run_uuid == str(run_uuid)))
                if run is None:
                    raise AgentError("run_not_found", "找不到运行记录。", 404)
            else:
                run = RunService.owned_run(session, owner, str(run_uuid))
            require_development_run(run)
            can_read_job = run.created_by == owner and permits(account.role, "operator")
            executions = list(
                session.scalars(
                    select(TestExecution)
                    .where(TestExecution.run_id == run.id)
                    .order_by(TestExecution.id)
                )
            )
            case_by_exec = {
                item.execution_uuid: (item.input_snapshot_json or {}).get("case_key")
                or ((item.input_snapshot_json or {}).get("content") or {}).get("case_key")
                for item in executions
            }
            rows = list(
                session.scalars(
                    select(Artifact)
                    .where(
                        Artifact.run_id == run.id, Artifact.kind == "judge_result",
                        Artifact.metadata_json["judge_mode"].as_string() == "assistant",
                        Artifact.metadata_json["phase"].as_string() == "execution_result",
                    )
                    .order_by(Artifact.id)
                )
            )
        latest_by_exec: dict[str, dict] = {}
        for row in rows:
            item = evidence.read(row)
            exec_id = item.get("execution_id")
            item_protocol = item.get("protocol") or {}
            if (
                exec_id in case_by_exec and item.get("judge_mode") == "assistant"
                and item.get("mode") == self.source_mode
                and item_protocol.get("rubric_hash") == rubric_hash
                and item_protocol.get("version") == ASSISTANT_PROTOCOL_VERSION
            ):
                latest_by_exec[exec_id] = item
        verdict_counts: dict[str, int] = {}
        causes: list[dict] = []
        ordered_items = []
        for exec_id, item in latest_by_exec.items():
            status = item.get("status", "error")
            verdict_counts[status] = verdict_counts.get(status, 0) + 1
            assessment = item.get("assessment") or {}
            if assessment.get("suspected_cause"):
                causes.append(
                    {
                        "execution_id": exec_id,
                        "case_key": case_by_exec.get(exec_id),
                        "suspected_cause": assessment["suspected_cause"],
                        "improvement_suggestion": assessment.get("improvement_suggestion"),
                    }
                )
            ordered_items.append(
                {
                    "execution_id": exec_id,
                    "case_key": case_by_exec.get(exec_id),
                    "judge_mode": "assistant",
                    "status": status,
                    "average_score": eligible_average(assessment.get("dimensions")),
                    "result_hash": item.get("result_hash"),
                    "created_at": item.get("created_at"),
                }
            )
        dimension_averages, quality = dimension_summary(latest_by_exec)
        summary = {
            "run_id": str(run_uuid),
            "rubric_hash": rubric_hash,
            "total_executions": len(executions),
            "judged_executions": sum(item["status"] != "error" for item in ordered_items),
            "verdict_counts": verdict_counts,
            "dimension_averages": dimension_averages,
            "dimension_quality": quality,
            "confidence_threshold": THRESHOLD,
            "mixed_protocols": len({
                canonical_hash(item["protocol"]) for item in latest_by_exec.values()
            }) > 1,
            "findings": causes,
            "items": ordered_items,
            "boundary": "AI 辅助评判汇总不替代客观规则结论与人工复核。",
        }
        if include_latest_job and can_read_job:
            try:
                job = self._latest_batch(owner, run_uuid)
                summary["latest_job"] = self._public_job(job) if job else None
            except RedisError:
                # Existing SQL summaries remain available while the queue is offline.
                summary["latest_job_unavailable"] = True
        return summary

    def _job_key(self, owner, run_uuid, job_id):
        return f"{self.settings.executor_namespace}:judge-batch:{owner}:{run_uuid}:{job_id}"

    def _job_req_key(self, owner, run_uuid, request_id):
        return f"{self.settings.executor_namespace}:judge-batch-req:{owner}:{run_uuid}:{request_id}"

    def _job_latest_key(self, owner, run_uuid):
        return f"{self.settings.executor_namespace}:judge-batch-latest:{owner}:{run_uuid}"

    def _read_batch(self, owner, run_uuid, job_id):
        raw = self.redis.get(self._job_key(owner, run_uuid, job_id))
        if raw:
            job = json.loads(raw)
            if job["owner_id"] == owner and job["run_id"] == str(run_uuid):
                return job

    def _latest_batch(self, owner, run_uuid):
        job_id = self.redis.get(self._job_latest_key(owner, run_uuid))
        if job_id:
            if isinstance(job_id, bytes):
                job_id = job_id.decode()
            return self._read_batch(owner, run_uuid, job_id)

    @staticmethod
    def _can_retry_batch(job, meta):
        if job["status"] not in BATCH_ACTIVE:
            return False
        published_at = meta.get("published_at")
        if job["status"] == "queued" and not published_at:
            return True
        last = max(job["updated_at"], published_at or job["updated_at"])
        quiet_seconds = (datetime.now(UTC) - datetime.fromisoformat(last)).total_seconds()
        return quiet_seconds >= BATCH_STALE_SECONDS

    def _public_job(self, job):
        public = {
            k: job.get(k)
            for k in (
                "job_id",
                "run_id",
                "request_id",
                "status",
                "only_failed",
                "after_execution_id",
                "max_executions",
                "rubric_hash",
                "total",
                "processed",
                "completed",
                "remaining",
                "errors",
                "next_after_execution_id",
                "created_at",
                "updated_at",
                "finished_at",
                "summary",
            )
        }
        public["uses_default_rubric"] = job["rubric"] is None
        public["can_retry"] = False
        if job["status"] in BATCH_ACTIVE and "protocol_hash" in job:
            req_key = self._job_req_key(job["owner_id"], job["run_id"], job["request_id"])
            raw = self.redis.get(req_key)
            if raw:
                public["can_retry"] = self._can_retry_batch(job, json.loads(raw))
        return public

    def _authorize_batch(self, owner, run_uuid):
        with Session(self.engine) as session:
            JudgeService.role(session, owner, "operator")
            require_development_run(RunService.owned_run(session, owner, run_uuid))

    def _select_batch_executions(self, owner, run_uuid, request):
        with Session(self.engine) as session:
            JudgeService.role(session, owner, "operator")
            run = RunService.owned_run(session, owner, str(run_uuid))
            require_development_run(run)
            executions = list(
                session.scalars(
                    select(TestExecution)
                    .where(TestExecution.run_id == run.id)
                    .order_by(TestExecution.id)
                )
            )
            cursor = str(request.after_execution_id) if request.after_execution_id else None
            start = 0
            if cursor is not None:
                start = next(
                    (item.id for item in executions if item.execution_uuid == cursor), None
                )
                if start is None:
                    raise AgentError("judge_batch_cursor_invalid", "续评位置不属于当前运行。", 400)
            terminal = [item for item in executions if item.id > start and item.status in TERMINAL]
            if request.only_failed and terminal:
                failed_ids = set(
                    session.scalars(
                        latest_rule_assertions([item.id for item in terminal])
                        .with_only_columns(AssertionResult.execution_id)
                        .where(AssertionResult.verdict == "failed")
                        .distinct()
                    )
                )
                terminal = [
                    item
                    for item in terminal
                    if item.status in {"failed", "error"} or item.id in failed_ids
                ]
            selected = [item.execution_uuid for item in terminal[: request.max_executions]]
            return selected, len(terminal), cursor

    def start_async_batch(self, owner, run_uuid, request, *, dispatch=None):
        run_uuid = str(run_uuid)
        self._authorize_batch(owner, run_uuid)
        req_hash = canonical_hash(request.model_dump(mode="json"))
        req_key = self._job_req_key(owner, run_uuid, str(request.request_id))
        with advisory(self.engine, f"judge-batch-submit:{owner}:{run_uuid}"):
            saved_req = self.redis.get(req_key)
            if saved_req:
                meta = json.loads(saved_req)
                if meta["request_hash"] != req_hash:
                    raise AgentError(
                        "judge_batch_request_conflict", "相同请求标识的批量评判参数不一致。", 409
                    )
                job = self._read_batch(owner, run_uuid, meta["job_id"])
                if job is None:
                    raise AgentError("judge_batch_job_not_found", "原批量评判回执已不可用。", 404)
                if "protocol_hash" in job and self._can_retry_batch(job, meta):
                    self._publish_batch(owner, run_uuid, job["job_id"], req_key, meta, dispatch)
                return self._public_job(job)

            latest = self._latest_batch(owner, run_uuid)
            if latest and latest["status"] in BATCH_ACTIVE:
                raise AgentError(
                    "judge_batch_in_progress", "本运行已有正在处理的批量评判。", 409
                )
            selected, total_eligible, cursor = self._select_batch_executions(
                owner, run_uuid, request
            )
            if selected and not self.gateway_factory:
                assistant_authorization(self.settings)
                if not self.settings.deepseek_api_key.get_secret_value():
                    raise AgentError("model_key_missing", "AI裁判的模型密钥尚未配置。", 503)
            job = self._new_batch(owner, run_uuid, request, selected, total_eligible, cursor)
            meta = {"job_id": job["job_id"], "request_hash": req_hash}
            job_key = self._job_key(owner, run_uuid, job["job_id"])
            with self.redis.pipeline() as pipe:
                pipe.set(job_key, json.dumps(job), ex=BATCH_TTL_SECONDS)
                pipe.set(req_key, json.dumps(meta), ex=BATCH_TTL_SECONDS)
                pipe.set(self._job_latest_key(owner, run_uuid), job["job_id"], ex=BATCH_TTL_SECONDS)
                pipe.execute()
            if selected:
                self._publish_batch(owner, run_uuid, job["job_id"], req_key, meta, dispatch)
            return self._public_job(job)

    def _new_batch(self, owner, run_uuid, request, selected, total_eligible, cursor):
        protocol = assistant_manifest(self.settings, request.rubric)
        now = datetime.now(UTC).isoformat()
        return {
            "job_id": str(uuid4()),
            "owner_id": owner,
            "run_id": run_uuid,
            "request_id": str(request.request_id),
            "status": "completed" if not selected else "queued",
            "only_failed": request.only_failed,
            "after_execution_id": cursor,
            "max_executions": request.max_executions,
            "rubric": [item.model_dump(mode="json") for item in request.rubric]
            if request.rubric
            else None,
            "rubric_hash": protocol["rubric_hash"],
            "protocol_hash": canonical_hash(protocol),
            "selected": selected,
            "total_eligible": total_eligible,
            "total": len(selected),
            "processed": 0,
            "completed": 0,
            "remaining": total_eligible,
            "errors": [],
            "cursor": cursor,
            "next_after_execution_id": None,
            "created_at": now,
            "updated_at": now,
            "finished_at": now if not selected else None,
            "summary": (
                self.run_assistant_summary(owner, run_uuid, rubric_hash=protocol["rubric_hash"])
                if not selected
                else None
            ),
        }

    def _publish_batch(self, owner, run_uuid, job_id, req_key, meta, dispatch):
        try:
            if dispatch is not None:
                dispatch(owner, run_uuid, job_id)
            else:
                from app.workers.celery_app import judge_run_assistant

                judge_run_assistant.apply_async(
                    args=(owner, run_uuid, job_id), queue=self.settings.executor_queue,
                )
        except Exception:
            # The broker might have accepted delivery before the connection dropped.
            raise AgentError(
                "judge_queue_unavailable", "未收到队列确认，可以重新提交原任务。", 503,
            ) from None
        meta["published_at"] = datetime.now(UTC).isoformat()
        self.redis.set(req_key, json.dumps(meta), xx=True, keepttl=True)

    def get_async_batch(self, owner, run_uuid, job_id):
        self._authorize_batch(owner, run_uuid)
        job = self._read_batch(owner, run_uuid, job_id)
        if job is None:
            raise AgentError("judge_batch_job_not_found", "找不到该异步批量评判任务。", 404)
        return self._public_job(job)

    def run_async_batch_job(self, owner, run_uuid, job_id):
        try:
            with advisory(self.engine, f"judge-batch-worker:{owner}:{run_uuid}:{job_id}"):
                job = self._read_batch(owner, run_uuid, job_id)
                if job and job["status"] in BATCH_ACTIVE:
                    self._run_async_batch_locked(owner, run_uuid, job)
                return self._public_job(job) if job else None
        except AgentError as exc:
            if exc.code != "executor_busy":
                raise
            # A duplicate delivery while another worker owns the job is harmless.
            return None

    def _run_async_batch_locked(self, owner, run_uuid, job):
        job_key = self._job_key(owner, run_uuid, job["job_id"])

        def save():
            job["updated_at"] = datetime.now(UTC).isoformat()
            return self.redis.set(job_key, json.dumps(job), xx=True, keepttl=True)

        rubric = (
            [RubricDimension.model_validate(item) for item in job["rubric"]]
            if job.get("rubric")
            else None
        )
        try:
            self._authorize_batch(owner, run_uuid)
            protocol_hash = canonical_hash(assistant_manifest(self.settings, rubric))
            if job.get("protocol_hash") != protocol_hash:
                raise AgentError(
                    "judge_batch_protocol_changed", "评判配置已变更，请重新发起任务。", 409,
                )
        except AgentError as exc:
            job["errors"].append({"execution_id": None, "code": exc.code, "message": exc.message})
            job["status"] = "failed"
            job["finished_at"] = datetime.now(UTC).isoformat()
            save()
            return

        job["status"] = "running"
        if not save():
            return
        req_uuid = UUID(job["request_id"])
        deadline = time.monotonic() + BATCH_WORK_SECONDS
        for exec_uuid in job["selected"][job["processed"]:]:
            if time.monotonic() >= deadline:
                break
            sub_request = ExecutionJudgeRequest(
                request_id=uuid5(req_uuid, exec_uuid),
                mode="assistant",
                rubric=rubric,
            )
            try:
                result = self.evaluate(owner, UUID(exec_uuid), sub_request)
            except AgentError as exc:
                job["errors"].append(
                    {"execution_id": exec_uuid, "code": exc.code, "message": exc.message}
                )
                if exc.code not in BATCH_SKIP_EVIDENCE | {"judge_execution_incomplete"}:
                    break
                pause = exc.code == "judge_execution_incomplete"
            else:
                pause = result["status"] == "error"
                if pause:
                    job["errors"].append(
                        {
                            "execution_id": exec_uuid,
                            "code": result["reason"],
                            "message": "本条评判未完成，请核对原回执后继续。",
                        }
                    )
                else:
                    job["completed"] += 1
            job["processed"] += 1
            job["remaining"] = job["total_eligible"] - job["processed"]
            job["cursor"] = exec_uuid
            if pause:
                break
            if not save():
                return

        job["next_after_execution_id"] = job["cursor"] if job["remaining"] else None
        job["status"] = "partial" if job["remaining"] or job["errors"] else "completed"
        job["finished_at"] = datetime.now(UTC).isoformat()
        if not save():
            return
        job["summary"] = self.run_assistant_summary(
            owner, UUID(str(run_uuid)), rubric_hash=job["rubric_hash"]
        )
        save()
