"""Persistent run plans and leases. Broker messages carry only an execution UUID."""

from copy import deepcopy
from datetime import datetime, timedelta
from socket import gethostname
from uuid import uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.agents.budget import PRICING
from app.agents.errors import AgentError
from app.agents.versions import build_manifest, canonical_hash
from app.core.member_targets import accessible_target_filter
from app.db.engine import read_session
from app.db.fixtures import ensure_rooms
from app.evaluation.engine import evaluator_manifest
from app.evidence.recorder import append_event
from app.executors.control import TERMINAL, advisory, database_now, locked_pair
from app.external.cases import personal_case
from app.external.registry import is_external, supported
from app.faults.service import frozen_profile
from app.hosted import FIXTURE as HOSTED_FIXTURE
from app.hosted import is_hosted
from app.hosted import personal_case as hosted_case
from app.hosted.schemas import MAX_TOKENS, MAX_TURNS
from app.metamorphic.catalog import frozen_relations
from app.models import Booking, Room, Target, TargetVersion, TestCase, TestExecution, TestRun, User
from app.schemas.contracts import TestCaseDraft


def case_content(row):
    return {
        "case_key": row.case_key,
        "revision": row.revision,
        "family_key": row.family_key,
        "category": row.category,
        "dataset_split": row.dataset_split,
        "source": row.source,
        "turns": row.turns_json,
        "fixture": row.fixture_json,
        "expected": row.expected_json,
    }


def role_configs(settings):
    return {
        role: {
            "provider": "DeepSeek",
            "base_url": settings.deepseek_base_url,
            "model": getattr(settings, model),
            "thinking": getattr(settings, thinking),
            "max_output_tokens": getattr(settings, output),
            "timeout_seconds": settings.model_timeout_seconds,
            "automatic_retries": 0,
        }
        for role, model, thinking, output in (
            ("agent", "agent_model", "agent_thinking", "agent_max_output_tokens"),
            ("case_generator", "casegen_model", "casegen_thinking", "casegen_max_output_tokens"),
            ("judge", "judge_model", "judge_thinking", "judge_max_output_tokens"),
        )
    }


def frozen_case(row):
    content = case_content(row)
    if row.content_hash != canonical_hash(content):
        raise AgentError("case_hash_mismatch", "用例修订的内容哈希不一致。", 409)
    if content["fixture"].get("fixture") == "external-dialogue-v1":
        from app.external.cases import freeze

        return freeze(row, content)
    if content["fixture"].get("fixture") == HOSTED_FIXTURE:
        from app.hosted.cases import freeze

        try:
            return freeze(row, content)
        except (ValueError, KeyError, TypeError):
            raise AgentError("hosted_case_invalid", "自建 Agent 用例不符合契约。", 409) from None
    if content["fixture"].get("fixture") == "refund-reference-v1":
        from app.adapters.refund_cases import freeze

        return freeze(row, content)
    try:
        draft = TestCaseDraft.model_validate(
            {
                "schema_version": content["expected"].get("schema_version", "1.0"),
                "task_goal": content["expected"].get("task_goal"),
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
                "review_status": row.review_status,
            }
        )
    except (ValueError, KeyError):
        raise AgentError("case_invalid", "已审核用例不满足当前DSL契约。", 409) from None
    if draft.fixture != "booking-default-v1":
        raise AgentError("fixture_not_supported", "当前执行器只支持已实现的预约基础夹具。", 400)
    return {
        "case_revision_id": row.id,
        "content_hash": row.content_hash,
        "content": content,
        "dsl": draft.model_dump(mode="json"),
        "reviewer_id": row.reviewer_id,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
    }


def booking_snapshot(session, scope):
    return [
        {
            "booking_id": row.booking_uuid,
            "request_key": row.idempotency_key,
            "room_id": row.room_id,
            "room_code": session.get(Room, row.room_id).room_code,
            "start_at": row.start_at.isoformat(),
            "end_at": row.end_at.isoformat(),
            "attendees": row.attendees,
            "status": row.status,
        }
        for row in session.scalars(
            select(Booking).where(Booking.scope_id == scope).with_for_update()
        )
    ]


def business_snapshot(session, run, scope, settings):
    if is_hosted(run.manifest_json.get("adapter_type")):
        return {"status": "not_applicable", "reason": "hosted_text_dialogue"}
    if is_external(run.manifest_json.get("adapter_type")):
        return {
            "status": "not_applicable",
            "origin": "platform_observed",
            "reason": "external_dialogue_has_no_business_fact_adapter",
        }
    if run.manifest_json.get("adapter_type") == "reference_refund":
        from app.adapters import adapter_for

        return adapter_for(session.get_bind(), settings, "reference_refund").snapshot(
            scope, run.created_by
        )
    return booking_snapshot(session, scope)


def refresh_run(session, run):
    session.flush()
    statuses = list(
        session.scalars(
            select(TestExecution.status).where(TestExecution.run_id == run.id).with_for_update()
        )
    )
    summary = dict(run.summary_json or {})
    summary["counts"] = {status: statuses.count(status) for status in sorted(set(statuses))}
    run.summary_json = summary
    if (
        run.status not in ("completed", "failed", "cancelled")
        and statuses
        and all(status in TERMINAL for status in statuses)
    ):
        run.status = "cancelled" if run.status == "cancelling" else "completed"
        run.finished_at = database_now(session)
        append_event(
            session,
            run,
            None,
            {"kind": "run.completed", "status": run.status, "counts": summary["counts"]},
        )


def stop_reason(run, status, output, error):
    if is_hosted(run.manifest_json.get("adapter_type")) and output.get("status") == "unknown":
        return "hosted_receipt_unknown"
    if not (run.manifest_json.get("workflow") or {}).get("trial"):
        return None
    transport = (output.get("external_evidence") or {}).get("transport", {})
    business = output.get("business_result")
    if (
        transport.get("status") == "unknown" or output.get("unknown_submission")
        or isinstance(business, dict) and business.get("commit_state") == "unknown"
        or error.get("code") in {"external_result_unknown", "external_pending_unknown"}
    ):
        return "trial_receipt_unknown"
    if status == "waiting_input":
        return "trial_requires_confirmation"
    if error.get("category") == "limit" or error.get("code") in {
        "model_budget_exhausted", "external_budget_exhausted",
        "hosted_token_limit", "hosted_turn_limit",
    }:
        return "trial_limit_reached"
    return None


class RunService:
    def __init__(self, engine, settings, *, document_ids=None, adapter_type="langgraph_booking"):
        self.engine, self.settings = engine, settings
        # Trusted configuration only; HTTP CreateRun cannot choose knowledge revisions.
        self.document_ids = document_ids
        self.adapter_type = adapter_type

    def current_manifest(self, *, owner=None):
        if is_external(self.adapter_type):
            from app.adapters import adapter_for

            return adapter_for(
                self.engine, self.settings, self.adapter_type, owner=owner
            ).manifest()
        if self.adapter_type == "reference_refund":
            from app.adapters import adapter_for

            return adapter_for(
                self.engine, self.settings, self.adapter_type, owner=owner
            ).manifest()
        from app.agents.registry import ToolRegistry
        from app.agents.retrieval import KnowledgeRetriever
        from app.services.booking import BookingService

        retriever = KnowledgeRetriever(self.engine, self.document_ids)
        return build_manifest(
            self.settings, retriever, ToolRegistry(BookingService(self.engine), retriever)
        )

    def configuration_matches(self, manifest, *, cache=None, owner=None):
        """Do not claim/mutate older work merely to discover it cannot run here.

        Explicit frozen knowledge variants remain supported: rebuild against
        those exact IDs, never substitute the default knowledge revision.
        """
        cache = {} if cache is None else cache
        try:
            identifiers = tuple(d["id"] for d in manifest["target"]["retrieval"]["documents"])
            adapter_type = manifest.get("adapter_type", "langgraph_booking")
            if is_hosted(adapter_type):
                from app.hosted.cases import evaluator_manifest as hosted_evaluator
                from app.hosted.service import owned_version, validate_version

                with Session(self.engine) as session:
                    current, _ = validate_version(*owned_version(
                        session, owner, manifest["target_version_id"]
                    ))
                return (
                    current == manifest["target"]
                    and manifest["evaluation"] == hosted_evaluator()
                )
            cache_key = (adapter_type, identifiers, owner if is_external(adapter_type) else None)
            if cache_key not in cache:
                cache[cache_key] = RunService(
                    self.engine,
                    self.settings,
                    document_ids=list(identifiers),
                    adapter_type=adapter_type,
                ).current_manifest(owner=owner)["config_hash"]
            return cache[cache_key] == manifest["target"]["config_hash"] and manifest[
                "roles"
            ] == role_configs(self.settings)
        except (AgentError, KeyError, TypeError, ValueError):
            return False

    def can_consume(self, execution_uuid):
        with Session(self.engine) as session:
            run = session.execute(
                select(TestRun.manifest_json, TestRun.created_by)
                .join(TestExecution)
                .where(TestExecution.execution_uuid == str(execution_uuid))
            ).one_or_none()
        return bool(run and self.configuration_matches(run.manifest_json, owner=run.created_by))

    def prepare_configuration(self, session, user_id, values, request_hash, *, private_case_ids=()):
        version = session.get(TargetVersion, values.target_version_id)
        target = session.get(Target, version.target_id) if version else None
        actor = session.get(User, user_id)
        member = bool(actor and actor.role == "user")
        accessible = actor and target and session.scalar(
            select(Target.id).where(Target.id == target.id, accessible_target_filter(actor))
        )
        hosted = bool(target and is_hosted(target.adapter_type))
        if (
            not accessible
            or not (hosted or supported(self.settings, target.adapter_type, owner=user_id))
            or target.archived_at is not None
        ):
            raise AgentError(
                "target_version_not_found", "当前身份下找不到可用的测试对象版本。", 404
            )
        shared = target.owner_id != user_id
        if hosted:
            from app.hosted.cases import evaluator_manifest as hosted_evaluator
            from app.hosted.service import actor as hosted_actor
            from app.hosted.service import checked_connection, validate_version

            hosted_actor(session, user_id)
            if shared:
                raise AgentError("target_version_not_found", "找不到当前账号的自建 Agent。", 404)
            current, _ = validate_version(version, target)
            credential, _ = checked_connection(
                session, self.settings, user_id, current["model_requested"],
                provider_id=current.get("provider", "deepseek"),
            )
            credential_generation = credential.generation
        else:
            current = RunService(
                self.engine,
                self.settings,
                document_ids=self.document_ids,
                adapter_type=target.adapter_type,
            ).current_manifest(owner=user_id)
        if version.config_hash != current["config_hash"]:
            raise AgentError(
                "target_version_unavailable", "当前Worker代码不能执行该历史版本。", 409
            )
        rows = list(
            session.scalars(
                select(TestCase)
                .where(TestCase.id.in_(values.case_revision_ids))
                .order_by(TestCase.id)
            )
        )
        if any(r.source == "reduction_trial:T17M" and r.id not in private_case_ids for r in rows):
            raise AgentError("reduction_trial_private", "缩减验证用例只能由原提炼计划执行。", 403)
        if len(rows) != len(values.case_revision_ids) or any(
            r.review_status != "approved"
            and not personal_case(r, user_id)
            and not hosted_case(r, user_id)
            and not (
                r.source == "reduction_trial:T17M"
                and r.id in private_case_ids
                and r.review_status == "draft"
            )
            for r in rows
        ):
            raise AgentError("case_not_approved", "请选择可运行的开发用例。", 409)
        if member and any(
            not personal_case(row, user_id)
            and not hosted_case(row, user_id)
            and (row.dataset_split != "dev"
            or row.review_status != "approved"
            or row.source.startswith(("external_import:", "reduction_trial:")))
            for row in rows
        ):
            raise AgentError("workflow_development_only", "请选择公开的已审核开发用例。", 403)
        if any(
            row.fixture_json.get("fixture") == "external-dialogue-v1"
            and row.source != f"external_import:{target.adapter_type}:owner:{user_id}"
            for row in rows
        ):
            raise AgentError("case_not_found", "当前账号下找不到所选外部用例。", 404)
        if any(row.fixture_json.get("fixture") == HOSTED_FIXTURE and not hosted_case(row, user_id)
               for row in rows):
            raise AgentError("case_not_found", "当前账号下找不到所选个人用例。", 404)
        cases = [frozen_case(row) for row in rows]
        if any(
            c["dsl"].get("adapter_type", "langgraph_booking") != target.adapter_type for c in cases
        ):
            raise AgentError("case_adapter_mismatch", "用例领域与对象适配器不一致。", 409)
        if (is_external(target.adapter_type) or hosted) and values.fault_profile_id:
            raise AgentError("fault_adapter_mismatch", "外部对话接口未提供内部故障注入能力。", 409)
        capabilities = current.get("capabilities", {})
        if values.external_fault and not (
            is_external(target.adapter_type) and capabilities.get("http_faults")
            and (values.external_fault != "tool_error" or capabilities.get("tool_faults"))
        ):
            raise AgentError("fault_adapter_mismatch", "当前对象未启用所选外部故障。", 409)
        if is_external(target.adapter_type) and capabilities.get("http_faults"):
            from app.external.registry import entry_for

            profile = entry_for(self.settings, target.adapter_type, owner=user_id).http
            if not (profile.session_field or profile.history_field) and any(
                len(case["dsl"]["turns"]) > 1 for case in cases
            ):
                raise AgentError(
                    "external_session_required", "多轮用例需要配置会话标识或对话历史字段。", 409
                )
        if target.adapter_type == "reference_refund" and values.fault_profile_id:
            profile = frozen_profile(session, values.fault_profile_id)["config"]
            if profile["target_tool"] not in {
                "query_order",
                "check_refund",
                "lookup_refund_by_request",
                "confirm_refund",
            }:
                raise AgentError("fault_adapter_mismatch", "故障工具不属于退款对象。", 409)
        elif target.adapter_type == "langgraph_booking" and values.fault_profile_id:
            if frozen_profile(session, values.fault_profile_id)["config"]["target_tool"].endswith(
                "refund"
            ) or frozen_profile(session, values.fault_profile_id)["config"]["target_tool"] in {
                "query_order",
                "check_refund",
                "lookup_refund_by_request",
            }:
                raise AgentError("fault_adapter_mismatch", "故障工具不属于预约对象。", 409)
        s = self.settings
        if (
            not hosted
            and not s.executor_agent_budget_unlimited
            and values.budgets.agent_microusd > int(s.executor_agent_budget_usd * 1_000_000)
        ):
            raise AgentError("run_budget_not_authorized", "运行预算超出本地已批准上限。", 403)
        limits = values.limits.model_dump()
        limits["concurrency"] = min(limits["concurrency"], s.run_concurrency)
        if hosted:
            sizes = [len(c["dsl"]["turns"]) for c in cases]
            if (
                values.budgets.agent_microusd or limits["concurrency"] != 1
                or sum(sizes) * values.repetitions > 48
                or max(sizes) > min(limits["max_model_calls"], limits["max_steps"], MAX_TURNS)
            ):
                raise AgentError(
                    "hosted_run_limits",
                    "自建 Agent 使用个人账户，单路执行且每次最多 48 次模型调用。",
                    409,
                )
            limits["max_model_calls"] = min(limits["max_model_calls"], MAX_TURNS)
            limits["max_tokens"] = min(limits["max_tokens"], MAX_TOKENS)
        manifest = {
            "schema": "run-v1",
            "executor": "T05-v1",
            "trace_schema": "1.3",
            "request_hash": request_hash,
            "target_version_id": version.id,
            "target": version.model_config_json,
            **({"shared_reference_target": True} if shared else {}),
            "cases": cases,
            "limits": limits,
            "repetitions": values.repetitions,
            "seed": values.seed,
            "fault_profile": frozen_profile(session, values.fault_profile_id)
            if values.fault_profile_id
            else None,
            "roles": {"agent": {"provider": current.get("provider", "deepseek"),
                                "model": current["model_requested"],
                                "automatic_retries": 0, "billing": "owner"}}
            if hosted else role_configs(s),
            "pricing": {**PRICING, "verified_on": "2026-10-26"},
            "evaluation": hosted_evaluator() if hosted else current.get("evaluator")
            or evaluator_manifest(),
        }
        if target.adapter_type != "langgraph_booking":
            manifest["adapter_type"] = target.adapter_type
        if is_external(target.adapter_type):
            if capabilities.get("http_faults"):
                manifest["external_fault"] = values.external_fault
            manifest["pricing"] = {
                "mode": "external_account",
                "basis": "conservative_declared_upper",
                "provider_usage_verified": False,
            }
        if hosted:
            manifest["credential_generation"] = credential_generation
            manifest["pricing"] = {"mode": "personal_provider_account", "currency": None}
        relations = frozen_relations(cases)
        if relations:
            manifest["metamorphic"] = relations
            from app.metamorphic.engine import comparator_manifest

            manifest["relation_comparator"] = comparator_manifest()
        budget = {
            "currency": "USD",
            "unit": "microUSD",
            "authorization_id": "personal_provider"
            if hosted else s.executor_budget_authorization_id,
            "authorization_unlimited": False if hosted else s.executor_agent_budget_unlimited,
            **values.budgets.model_dump(),
        }
        return version, manifest, budget, cases

    def create(
        self, user_id, values, *, workflow=None, expected_configuration_hash=None, approval=None
    ):
        request = values.model_dump(mode="json")
        if request.get("fault_profile_id") is None:
            request.pop("fault_profile_id", None)  # Preserve old control-run idempotency hashes.
        if request.get("external_fault") is None:
            request.pop("external_fault", None)
        if workflow:
            request["workflow"] = workflow
        request_hash = canonical_hash(request)
        with advisory(self.engine, "create:" + str(values.request_id)) as connection:
            with Session(connection) as session, session.begin():
                existing = session.scalar(
                    select(TestRun).where(TestRun.run_uuid == str(values.request_id))
                )
                if existing:
                    if existing.created_by != user_id:
                        raise AgentError("run_not_found", "找不到运行。", 404)
                    if existing.manifest_json["request_hash"] != request_hash:
                        raise AgentError(
                            "run_request_conflict", "相同请求标识的运行配置不同。", 409
                        )
                    return existing.run_uuid
                if approval:
                    approval()
                version, manifest, budget, cases = self.prepare_configuration(
                    session,
                    user_id,
                    values,
                    request_hash,
                    private_case_ids=(workflow or {}).get("reduction_case_ids", ()),
                )
                if (
                    is_hosted(manifest.get("adapter_type")) and expected_configuration_hash
                    and canonical_hash({**manifest, "request_hash": "preview"})
                    != expected_configuration_hash
                ):
                    raise AgentError(
                        "run_configuration_changed", "个人运行条件已变化，请重新预检。", 409
                    )
                if workflow:
                    manifest["workflow"] = workflow
                run = TestRun(
                    run_uuid=str(values.request_id),
                    created_by=user_id,
                    target_version_id=version.id,
                    manifest_json=manifest,
                    manifest_hash=canonical_hash(manifest),
                    budget_json=budget,
                    summary_json={"ledger": {}, "evaluation": "awaiting_execution"},
                )
                session.add(run)
                session.flush()
                for case in cases:
                    for repeat in range(1, values.repetitions + 1):
                        identifier = str(uuid4())
                        session.add(
                            TestExecution(
                                execution_uuid=identifier,
                                run_id=run.id,
                                case_revision_id=case["case_revision_id"],
                                repeat_no=repeat,
                                seed=values.seed + repeat - 1,
                                scope_id="test:" + identifier,
                                session_id=str(uuid4()),
                                input_snapshot_json=deepcopy(case),
                                timing_json={
                                    "cursor": 0,
                                    "steps": 0,
                                    "revision": 0,
                                    "dispatch_count": 0,
                                    **(
                                        {"queue_deadline": workflow["queue_deadline"]}
                                        if workflow and "queue_deadline" in workflow
                                        else {}
                                    ),
                                },
                                usage_json={"tickets": {}, "roles": {}},
                                attempt_history_json=[],
                            )
                        )
                append_event(
                    session,
                    run,
                    None,
                    {"kind": "run.created", "status": "queued"},
                    settings=self.settings,
                )
                return run.run_uuid

    @staticmethod
    def owned_run(session, user_id, run_uuid, *, lock=False, administrator=False):
        query = select(TestRun).where(TestRun.run_uuid == str(run_uuid))
        if administrator:
            actor = session.get(User, user_id, with_for_update=lock)
            if not actor or not actor.enabled or actor.role != "admin":
                raise AgentError("admin_required", "此操作仅限平台管理员。", 403)
        else:
            query = query.where(TestRun.created_by == user_id)
        run = session.scalar(query.with_for_update() if lock else query)
        if run is None:
            raise AgentError("run_not_found", "当前身份下找不到运行。", 404)
        return run

    def read(self, user_id, run_uuid, *, administrator=False):
        with read_session(self.engine) as session:
            run = self.owned_run(session, user_id, run_uuid, administrator=administrator)
            executions = list(
                session.scalars(
                    select(TestExecution)
                    .where(TestExecution.run_id == run.id)
                    .order_by(TestExecution.id)
                )
            )
            return {
                "run_id": run.run_uuid,
                "status": run.status,
                "manifest_hash": run.manifest_hash,
                "manifest": run.manifest_json,
                "budget": run.budget_json,
                "summary": run.summary_json,
                "executions": [self.execution_view(e) for e in executions],
            }

    @staticmethod
    def execution_view(e):
        return {
            "execution_id": e.execution_uuid,
            "case_key": e.input_snapshot_json.get("content", {}).get("case_key"),
            "status": e.status,
            "attempt": e.attempt_no,
            "case_revision_id": e.case_revision_id,
            "repeat_no": e.repeat_no,
            "scope_id": e.scope_id,
            "session_id": e.session_id,
            "attempt_history": e.attempt_history_json,
            "timing": e.timing_json,
            "usage": e.usage_json,
            "error": e.error_json,
            "output": e.final_output_json,
            "before": e.before_state_json,
            "after": e.after_state_json,
            "task_outcome": e.task_outcome,
        }

    def cancel(self, user_id, run_uuid, *, administrator=False):
        with Session(self.engine) as session, session.begin():
            run = self.owned_run(session, user_id, run_uuid, lock=True, administrator=administrator)
            owner = run.created_by
            if run.status in ("completed", "failed", "cancelled"):
                return owner
            run.status = "cancelling"
            append_event(
                session,
                run,
                None,
                {"kind": "run.cancel_requested", "status": "cancelling"},
                settings=self.settings,
            )
            rows = list(
                session.scalars(
                    select(TestExecution).where(TestExecution.run_id == run.id).with_for_update()
                )
            )
            for row in rows:
                # Invalidate tokens immediately, including in-flight model/checkpoint work.
                if row.status not in TERMINAL:
                    row.status, row.lease_token, row.lease_until = "cancelled", None, None
                    row.error_json = {"category": "control", "code": "execution_cancelled"}
                    row.after_state_json = business_snapshot(
                        session, run, row.scope_id, self.settings
                    )
                    append_event(
                        session,
                        run,
                        row,
                        {
                            "kind": "execution.cancelled",
                            "status": "cancelled",
                            "reason": "execution_cancelled",
                            "after": row.after_state_json,
                            "usage": row.usage_json,
                        },
                        settings=self.settings,
                    )
            refresh_run(session, run)
            return owner

    def supply_input(self, user_id, run_uuid, execution_uuid, values):
        body = values.model_dump(mode="json")
        with Session(self.engine) as session, session.begin():
            run = self.owned_run(session, user_id, run_uuid, lock=True)
            e = session.scalar(
                select(TestExecution)
                .where(
                    TestExecution.run_id == run.id,
                    TestExecution.execution_uuid == str(execution_uuid),
                )
                .with_for_update()
            )
            if e is None:
                raise AgentError("execution_not_found", "找不到执行。", 404)
            timing = dict(e.timing_json or {})
            receipts = dict(timing.get("input_receipts", {}))
            identifier, digest = body["request_id"], canonical_hash(body)
            if identifier in receipts:
                if receipts[identifier] != digest:
                    raise AgentError("input_request_conflict", "同一输入标识内容不一致。", 409)
                return
            if (
                run.status != "running"
                or e.status != "waiting_input"
                or timing["revision"] != values.expected_revision
            ):
                raise AgentError("execution_not_waiting", "执行未等待此版本的合法输入。", 409)
            receipts[identifier] = digest
            timing.update(
                input_receipts=receipts, pending_input=body, revision=timing["revision"] + 1
            )
            e.timing_json, e.status = timing, "queued"

    def candidates(self):
        with Session(self.engine) as session:
            now = database_now(session)
            return list(
                session.scalars(
                    select(TestExecution.execution_uuid)
                    .where(
                        or_(
                            TestExecution.status == "queued",
                            (TestExecution.status == "running") & (TestExecution.lease_until < now),
                        )
                    )
                    .order_by(TestExecution.id)
                    .limit(500)
                )
            )

    def expire_deadlines(self, *, compatible_only=False):
        """Waiting for input releases capacity, but does not suspend wall-clock limits."""
        with Session(self.engine) as session:
            ids = list(
                session.scalars(
                    select(TestExecution.id)
                    .join(TestRun)
                    .where(
                        TestRun.status.in_(("queued", "running")),
                        TestExecution.status.in_(("queued", "running", "waiting_input")),
                    )
                    .order_by(TestExecution.id)
                )
            )
        expired, compatibility = 0, {}
        for identifier in ids:
            with Session(self.engine) as session, session.begin():
                run, e = locked_pair(session, identifier)
                if compatible_only and not self.configuration_matches(
                    run.manifest_json, cache=compatibility, owner=run.created_by
                ):
                    continue
                deadline = (e.timing_json or {}).get("deadline") or (e.timing_json or {}).get(
                    "queue_deadline"
                )
                now = database_now(session)
                if (
                    run.status not in ("queued", "running")
                    or e.status in TERMINAL
                    or not deadline
                    or now < datetime.fromisoformat(deadline)
                ):
                    continue
                e.status, e.lease_token, e.lease_until = "error", None, None
                e.error_json = {"category": "limit", "code": "execution_timeout"}
                e.timing_json = {**e.timing_json, "finished_at": now.isoformat()}
                e.after_state_json = business_snapshot(session, run, e.scope_id, self.settings)
                append_event(
                    session,
                    run,
                    e,
                    {
                        "kind": "execution.error",
                        "status": "error",
                        "reason": "execution_timeout",
                        "after": e.after_state_json,
                        "usage": e.usage_json,
                    },
                    settings=self.settings,
                )
                refresh_run(session, run)
                expired += 1
        return expired

    def recover(self, user_id, run_uuid, execution_uuid, values):
        """Explicitly retry a persisted graph node, never recreate a scope/session."""
        with Session(self.engine) as session, session.begin():
            run = self.owned_run(session, user_id, run_uuid, lock=True)
            e = session.scalar(
                select(TestExecution)
                .where(
                    TestExecution.run_id == run.id,
                    TestExecution.execution_uuid == str(execution_uuid),
                )
                .with_for_update()
            )
            if e is None:
                raise AgentError("execution_not_found", "找不到执行。", 404)
            if is_hosted(run.manifest_json.get("adapter_type")):
                raise AgentError("hosted_receipt_blocked", "请读取本次个人模型回执。", 409)
            if is_external(run.manifest_json.get("adapter_type")):
                raise AgentError(
                    "external_recovery_requires_lookup",
                    "外部调用只允许先查证原回执，不重发原输入。",
                    409,
                )
            timing = dict(e.timing_json)
            receipt = {"id": str(values.request_id), "revision": values.expected_revision}
            if receipt in timing.get("recovery_receipts", []):
                return
            if (
                e.status != "error"
                or e.attempt_no >= 3
                or timing["revision"] != values.expected_revision
                or run.status in ("cancelled", "cancelling")
            ):
                raise AgentError(
                    "recovery_not_allowed", "此状态/版本不允许恢复，或已达三次attempt上限。", 409
                )
            if timing.get("deadline") and database_now(session) >= datetime.fromisoformat(
                timing["deadline"]
            ):
                raise AgentError("execution_timeout", "原执行已超时，恢复不能重置期限。", 409)
            original = timing.pop("inflight", None)
            if not original:
                raise AgentError("recovery_uncertain", "没有可核对的原始在途输入。", 409)
            timing.update(
                manual_recovery=True,
                recovery_source=original["source"],
                revision=timing["revision"] + 1,
                dispatch_at=None,
                recovery_receipts=timing.get("recovery_receipts", []) + [receipt],
            )
            e.attempt_history_json = e.attempt_history_json + [
                {
                    "attempt": e.attempt_no,
                    "reason": "explicit_node_recovery",
                    "error": e.error_json,
                    "at": database_now(session).isoformat(),
                }
            ]
            e.attempt_no += 1
            e.status, e.error_json, e.timing_json = "queued", None, timing
            run.status, run.finished_at = "running", None
            append_event(
                session,
                run,
                None,
                {"kind": "run.resumed", "status": "running", "reason": "explicit_node_recovery"},
                settings=self.settings,
            )

    def claim(self, execution_uuid):
        # Serializes capacity decisions across runs; no distributed semaphore leak on crash.
        with advisory(self.engine, "claim") as connection:
            with Session(connection) as session, session.begin():
                identifier = session.scalar(
                    select(TestExecution.id).where(
                        TestExecution.execution_uuid == str(execution_uuid)
                    )
                )
                if identifier is None:
                    return None
                run, e = locked_pair(session, identifier)
                now = database_now(session)
                if run.status not in ("queued", "running") or e.status not in ("queued", "running"):
                    return None
                if e.status == "running" and e.lease_until and e.lease_until > now:
                    return None
                valid = [TestExecution.status == "running", TestExecution.lease_until > now]
                total = session.scalar(
                    select(func.count()).select_from(TestExecution).where(*valid)
                )
                count = session.scalar(
                    select(func.count())
                    .select_from(TestExecution)
                    .where(*valid, TestExecution.run_id == run.id)
                )
                if (
                    total >= self.settings.run_concurrency
                    or count >= run.manifest_json["limits"]["concurrency"]
                ):
                    # The message is acknowledged without a lease when capacity
                    # is full. Let the durable scanner retry once a slot opens,
                    # instead of retaining the last publish's 15-second cooldown.
                    e.timing_json = {
                        **e.timing_json,
                        "dispatch_at": None,
                        "capacity_deferred_at": now.isoformat(),
                    }
                    return None
                timing = dict(e.timing_json or {})
                deadline = timing.get("deadline") or timing.get("queue_deadline")
                if deadline and now >= datetime.fromisoformat(deadline):
                    e.status, e.error_json = (
                        "error",
                        {"category": "limit", "code": "execution_timeout"},
                    )
                    e.lease_token, e.lease_until = None, None
                    e.after_state_json = business_snapshot(session, run, e.scope_id, self.settings)
                    append_event(
                        session,
                        run,
                        e,
                        {
                            "kind": "execution.error",
                            "status": "error",
                            "reason": "execution_timeout",
                            "after": e.after_state_json,
                            "usage": e.usage_json,
                        },
                        settings=self.settings,
                    )
                    refresh_run(session, run)
                    return None
                history = list(e.attempt_history_json)
                recovery = bool(e.lease_token)
                previous_token = e.lease_token
                if recovery:
                    history.append(
                        {
                            "attempt": e.attempt_no,
                            "reason": "lease_expired",
                            "at": now.isoformat(),
                            "cursor": timing.get("cursor", 0),
                        }
                    )
                    e.attempt_no += 1
                token = str(uuid4())
                e.status, e.lease_token = "running", token
                e.lease_until = now + timedelta(seconds=self.settings.executor_lease_seconds)
                timing.setdefault(
                    "deadline",
                    (
                        now + timedelta(seconds=run.manifest_json["limits"]["timeout_seconds"])
                    ).isoformat(),
                )
                timing.update(
                    claimed_at=now.isoformat(),
                    worker_attempt=e.attempt_no,
                    worker_host=gethostname(),
                )
                e.timing_json, e.attempt_history_json = timing, history
                first_start = run.started_at is None
                run.status, run.started_at = "running", run.started_at or now
                if first_start:
                    append_event(
                        session,
                        run,
                        None,
                        {"kind": "run.started", "status": "running"},
                        settings=self.settings,
                    )
                if (is_external(run.manifest_json.get("adapter_type"))
                        or is_hosted(run.manifest_json.get("adapter_type"))):
                    pass  # Remote preparation runs after claim, under the leased external port.
                elif run.manifest_json.get("adapter_type") == "reference_refund":
                    if e.before_state_json is None:
                        from app.adapters import adapter_for

                        adapter_for(self.engine, self.settings, "reference_refund").prepare(
                            e.scope_id, run.created_by
                        )
                else:
                    ensure_rooms(session, e.scope_id)
                if e.before_state_json is None:
                    e.before_state_json = business_snapshot(session, run, e.scope_id, self.settings)
                append_event(
                    session,
                    run,
                    e,
                    {
                        "kind": "execution.started",
                        "status": "running",
                        "attempt": e.attempt_no,
                        "before": e.before_state_json,
                        "reason": "lease_recovery" if recovery else "claimed",
                    },
                    settings=self.settings,
                )
                session.flush()
                return {
                    "id": e.id,
                    "token": token,
                    "previous_token": previous_token,
                    "recovery": recovery,
                    "owner_id": run.created_by,
                    "session_id": e.session_id,
                    "scope_id": e.scope_id,
                    "case": deepcopy(e.input_snapshot_json),
                    "manifest": deepcopy(run.manifest_json),
                    "run_uuid": run.run_uuid,
                    "attempt": e.attempt_no,
                }

    def heartbeat(self, execution_id, token):
        from app.executors.control import fence

        with Session(self.engine) as session, session.begin():
            _, e = fence(session, execution_id, token)
            now = database_now(session)
            e.lease_until = now + timedelta(seconds=self.settings.executor_lease_seconds)
            e.timing_json = {**e.timing_json, "heartbeat_at": now.isoformat()}

    def finish(self, execution_id, token, status, output=None, error=None):
        with Session(self.engine) as session, session.begin():
            run, e = locked_pair(session, execution_id)
            # Finalization cannot replace a newer lease, even if an old task returns late.
            if e.lease_token != token or e.status != "running":
                return False
            if not e.lease_until or e.lease_until <= database_now(session):
                return False
            e.status, e.final_output_json, e.error_json = status, output, error
            e.task_outcome = "unknown" if status != "waiting_input" else None
            e.after_state_json = business_snapshot(session, run, e.scope_id, self.settings)
            evidence = (output or {}).get("external_evidence")
            if evidence:
                e.before_state_json = evidence["business"]["before"]
                e.after_state_json = evidence["business"]["after"]
            if status == "inconclusive" and isinstance(run.manifest_json.get("evaluation"), dict):
                from app.evaluation.service import persist_evaluation

                evaluation = persist_evaluation(
                    session, run, e, self.settings, closing=True, automatic=True
                )
                e.status, e.task_outcome = evaluation["verdict"], evaluation["task_outcome"]
                e.error_json = (
                    {"category": "evaluation", "code": "evaluation_" + e.status}
                    if e.status in ("error", "inconclusive")
                    else None
                )
                if is_hosted(run.manifest_json.get("adapter_type")) and error:
                    e.error_json = error
                e.timing_json = {**e.timing_json, "evaluation": evaluation}
                status, error = e.status, e.error_json
            e.timing_json = {**e.timing_json, "finished_at": database_now(session).isoformat()}
            e.lease_token, e.lease_until = None, None
            kind = (
                "execution.waiting_input"
                if status == "waiting_input"
                else ("execution.error" if status == "error" else "execution.completed")
            )
            append_event(
                session,
                run,
                e,
                {
                    "kind": kind,
                    "status": status,
                    "reason": (error or {}).get("code"),
                    "after": e.after_state_json,
                    "usage": e.usage_json,
                    "output": output,
                },
                settings=self.settings,
            )
            if (error or {}).get("code") in ("model_budget_exhausted", "execution_step_limit"):
                append_event(
                    session,
                    run,
                    e,
                    {"kind": "budget.exceeded", "code": error["code"], "usage": e.usage_json},
                    settings=self.settings,
                )
            reason = stop_reason(run, status, output or {}, error or {})
            if reason:
                remaining = session.scalars(select(TestExecution).where(
                    TestExecution.run_id == run.id, TestExecution.status == "queued"
                ).with_for_update())
                for queued in remaining:
                    queued.status = "skipped"
                    queued.error_json = {"category": "control", "code": reason}
                    append_event(
                        session, run, queued,
                        {"kind": "execution.cancelled", "status": "skipped", "reason": reason},
                        settings=self.settings,
                    )
            refresh_run(session, run)
            return status
