"""Readiness is rechecked on commit; only the original run service writes runs."""

import asyncio
import json
import secrets
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.core.deployment import database_binding, execution_fingerprint, source_fingerprint
from app.core.model_access import require_model_call
from app.executors.control import advisory
from app.executors.service import RunService, frozen_case
from app.external.registry import entry_for, is_external
from app.hosted import MODE as HOSTED_MODE
from app.hosted import is_hosted
from app.models import TargetVersion, TestCase, TestRun
from app.schemas.runs import CreateRun
from app.schemas.workflow import RunPlan
from app.services.readiness import collect_readiness
from app.workbench.service import WorkbenchService


def normalized(values):
    result = values.model_dump(mode="json")
    result.pop("request_id", None)
    if result.get("fault_profile_id") is None:
        result.pop("fault_profile_id", None)
    if result.get("external_fault") is None:
        result.pop("external_fault", None)
    if result.get("external_fault_turn") is None:
        result.pop("external_fault_turn", None)
    return result


def differences(before, after, prefix=""):
    changes = []
    for key in sorted(set(before) | set(after)):
        a, b = before.get(key), after.get(key)
        field = prefix + key
        if isinstance(a, dict) and isinstance(b, dict):
            changes += differences(a, b, field + ".")
        elif a != b:
            changes.append({"field": field, "before": a, "after": b})
    return changes


def gateway_mode(adapter_type, default):
    if is_hosted(adapter_type):
        return HOSTED_MODE
    return "external_http" if is_external(adapter_type) else default


def normal_plan(plan):
    configuration = plan.configuration.model_copy(update={
        "request_id": plan.normal_request_id,
        "fault_profile_id": None,
        "external_fault": None,
        "external_fault_turn": None,
    })
    return plan.model_copy(update={"configuration": configuration, "normal_request_id": None})


def comparable_conditions(manifest):
    return {
        key: value for key, value in manifest.items()
        if key not in {"fault_profile", "external_fault", "external_fault_turn"}
    }


class WorkflowService:
    def __init__(self, engine, settings, *, readiness=collect_readiness, mode="real_provider"):
        self.engine, self.settings, self.readiness, self.mode = engine, settings, readiness, mode
        if mode != "real_provider" and not (
            mode == "offline_test_double"
            and settings.mysql_database.startswith("agentchaos_t17h_verify_")
            and not settings.deepseek_api_key.get_secret_value()
            and not any(
                (
                    settings.allow_paid_model_calls,
                    settings.executor_allow_paid_model_calls,
                    settings.casegen_allow_paid_model_calls,
                    settings.judge_allow_paid_model_calls,
                    settings.dev_open_model_access,
                    settings.external_agent_calls_enabled,
                )
            )
        ):
            raise AgentError(
                "workflow_control_not_allowed",
                "离线控制只允许无密钥、无付费的本项隔离验证库。",
                403,
            )

    def client(self):
        return Redis.from_url(self.settings.redis_url, socket_timeout=3, socket_connect_timeout=3)

    def key(self, owner, plan):
        return f"{self.settings.executor_namespace}:workflow:{owner}:{plan}"

    def environment(self):
        return canonical_hash(
            {
                "source": source_fingerprint(),
                "database": database_binding(self.settings),
                "execution": execution_fingerprint(self.settings),
                "mode": self.mode,
            }
        )

    def source(self, owner, identifier):
        workbench = WorkbenchService(self.engine, self.settings)
        with Session(self.engine) as session:
            workbench._identity(session, owner)
        value = RunService(self.engine, self.settings).read(owner, identifier)
        manifest = value["manifest"]
        with Session(self.engine) as session:
            target_id = session.get(TargetVersion, manifest["target_version_id"]).target_id
        cases = manifest.get("cases", [])
        if not cases or any(c.get("content", {}).get("dataset_split") != "dev" for c in cases):
            raise AgentError(
                "workflow_development_only", "正式保留/校准运行不能复制到开发流程。", 403
            )
        configuration = {
            "request_id": str(uuid4()),
            "target_version_id": manifest["target_version_id"],
            "case_revision_ids": sorted(c["case_revision_id"] for c in cases),
            "repetitions": manifest["repetitions"],
            "seed": manifest["seed"],
            "limits": manifest["limits"],
            "budgets": {
                k: value["budget"][k]
                for k in ("agent_microusd", "case_generator_microusd", "judge_microusd")
            },
            "fault_profile_id": (manifest.get("fault_profile") or {}).get("id"),
            **({"external_fault": manifest["external_fault"]} if manifest.get("external_fault")
               else {}),
            **({"external_fault_turn": manifest["external_fault_turn"]}
               if manifest.get("external_fault_turn") is not None else {}),
        }
        modes = sorted(
            {
                e.get("timing", {}).get("gateway_mode")
                for e in value["executions"]
                if e.get("timing", {}).get("gateway_mode")
            }
        )
        return {
            "source_run_id": value["run_id"],
            "adapter_type": manifest.get("adapter_type", "langgraph_booking"),
            "target_id": target_id,
            "source_manifest_hash": value["manifest_hash"],
            "configuration": configuration,
            **({"credential_generation": manifest["credential_generation"]}
               if "credential_generation" in manifest else {}),
            "cases": cases,
            "gateway_modes": modes,
            "boundary": "再次运行创建新记录，保留可取得的原条件，不保证模型逐字相同；"
            "历史回放只读取原记录。",
        }

    def validate(self, owner, plan):
        workbench = WorkbenchService(self.engine, self.settings)
        source = self.source(owner, plan.source_run_id) if plan.source_run_id else None
        delta = (
            differences(
                normalized(CreateRun.model_validate(source["configuration"])),
                normalized(plan.configuration),
            )
            if source
            else []
        )
        if source and plan.action == "rerun":
            expected_mode = gateway_mode(source.get("adapter_type"), self.mode)
            if delta or source["gateway_modes"] and source["gateway_modes"] != [expected_mode]:
                raise AgentError(
                    "rerun_conditions_changed",
                    "原配置或模型来源不同；请选择复制并修改并核对差异，不能冒充原条件复现。",
                    409,
                )
        with Session(self.engine) as session:
            workbench._identity(session, owner)
            version = session.get(TargetVersion, plan.configuration.target_version_id)
            hosted = bool(version and is_hosted(version.model_config_json.get("adapter_type")))
            if (
                not hosted and self.mode == "real_provider"
                and plan.configuration.budgets.agent_microusd <= 0
            ):
                raise AgentError(
                    "run_budget_required",
                    "本次运行预算必须大于0；0表示禁止模型调用。原配置为0时，请复制并修改预算后再创建。",
                    400,
                )
            visible = set(
                session.scalars(
                    workbench.visible_cases(session, owner).with_only_columns(TestCase.id)
                )
            )
            requested = set(plan.configuration.case_revision_ids)
            if plan.action != "rerun" and not requested.issubset(visible):
                raise AgentError(
                    "workflow_case_not_visible", "请选择当前可见的已审核开发修订。", 409
                )
            for identifier in requested:
                row = session.get(TestCase, identifier)
                if row is None or row.dataset_split != "dev":
                    raise AgentError(
                        "workflow_development_only", "此入口仅接受已审核开发修订。", 403
                    )
                snapshot = frozen_case(row)
                if (
                    snapshot["content"]["fixture"]
                    .get("dataset", {})
                    .get("knowledge_profile", "base")
                    != "base"
                ):
                    raise AgentError(
                        "workflow_knowledge_mismatch", "当前创建入口只匹配基础知识条件。", 409
                    )
                if (
                    source
                    and plan.action == "rerun"
                    and not any(
                        c["case_revision_id"] == identifier
                        and c["content_hash"] == snapshot["content_hash"]
                        for c in source["cases"]
                    )
                ):
                    raise AgentError("rerun_case_changed", "原用例内容无法按封存修订核对。", 409)
            _, manifest, _, _ = RunService(self.engine, self.settings).prepare_configuration(
                session, owner, plan.configuration, "preview"
            )
            if hosted and source and plan.action == "rerun" and (
                manifest.get("credential_generation") != source.get("credential_generation")
            ):
                raise AgentError(
                    "rerun_conditions_changed",
                    "个人模型凭据已经变更。请使用复制并修改，按当前连接重新预检。", 409,
                )
            if self.mode == "real_provider" and not (
                is_external(manifest.get("adapter_type")) or hosted
            ):
                require_model_call(session, owner)
            if self.mode == "offline_test_double" and (
                is_external(manifest.get("adapter_type")) or hosted
            ):
                raise AgentError(
                    "external_offline_not_allowed", "离线模型执行器不会连接外部服务。", 409
                )
        return source, delta, manifest

    async def observe(self, plan, manifest=None, *, owner=None):
        report = await self.readiness(self.settings)
        batch = next(x for x in report.operations if x.id == "batch")
        required = (
            batch.required_checks
            if plan.dispatch == "ready"
            else ["api", "mysql", "schema", "redis", "checkpoints", "version"]
        )
        external = bool(manifest and is_external(manifest.get("adapter_type")))
        hosted = bool(manifest and is_hosted(manifest.get("adapter_type")))
        if hosted or external:
            # The chosen target is validated separately; no dependency on booking checkpoints,
            # DeepSeek credentials or its separate authorization ledger is implied.
            required = [
                c
                for c in required
                if c not in {"version", "checkpoints", "credential", "executor_budget"}
            ]
            if external and plan.dispatch == "ready":
                from app.external.http_port import HttpPort
                from app.external.runner import request
                from app.external.schema import HttpEntry
                from app.external.transport import Client
                from app.services.readiness import observation

                entry = entry_for(self.settings, manifest["adapter_type"], owner=owner)
                binding = {
                    "tenant": canonical_hash(["preflight", entry.id]),
                    "scope": "test:probe:" + uuid4().hex,
                    "session_id": str(uuid4()),
                }
                try:
                    if isinstance(entry, HttpEntry):
                        await asyncio.to_thread(HttpPort(entry, self.settings, owner).verify)
                        ready = self.settings.external_agent_calls_enabled
                    else:
                        actual = await asyncio.to_thread(
                            Client(entry, self.settings, owner=owner).call,
                            request(entry, binding, "capabilities", uuid4(), {}),
                        )
                        ready = canonical_hash(actual) == canonical_hash(entry.card.model_dump())
                except AgentError:
                    ready = False
                report.checks.append(
                    observation(
                        "external_target",
                        "外部服务",
                        "ready" if ready else "blocked",
                        "external_ready" if ready else "external_unavailable",
                        (
                            "已核对接口配置，试跑时检查回复字段。"
                            if isinstance(entry, HttpEntry) else "外部能力与登记一致。"
                        ) if ready else "外部开关、凭据、连接或版本未就绪。",
                        "先到外部 Agent 接入页检查连接，再核对服务版本。",
                    )
                )
                required = [*required, "external_target"]
        if hosted:
            from app.services.readiness import observation

            report.checks.append(observation(
                "hosted_model", "个人模型连接", "ready", "hosted_model_configured",
                "个人凭据、版本及调用权限已核对。模型商在实际调用时返回结果。",
                "核对个人账户的模型、用量及上限。",
            ))
            required = [*required, "hosted_model"]
        if self.mode == "offline_test_double" and plan.dispatch == "ready":
            required = [x for x in required if x not in ("credential", "executor_budget")]
        by_id = {c.id: c for c in report.checks}
        now = datetime.now(UTC)
        blocked = [
            name
            for name in required
            if name not in by_id or by_id[name].status != "ready" or by_id[name].expires_at <= now
        ]
        worker = by_id.get("worker")
        if plan.dispatch == "ready" and worker and worker.facts.get("observed_mode") != self.mode:
            blocked.append("worker")
        return report, list(dict.fromkeys(blocked))

    async def preview(self, owner, plan, *, trial=None):
        if trial and plan.normal_request_id:
            raise AgentError("run_pair_trial", "请在测试工作台核对并创建故障对照。", 409)
        source, delta, manifest = self.validate(owner, plan)
        _, normal_delta, baseline = (
            self.validate(owner, normal_plan(plan)) if plan.normal_request_id else (None, [], None)
        )
        if baseline and comparable_conditions(baseline) != comparable_conditions(manifest):
            raise AgentError("run_configuration_changed", "两组运行条件发生变化，请重新检查。", 409)
        report, blockers = await self.observe(plan, manifest, owner=owner)
        identifier = secrets.token_hex(32)
        now = datetime.now(UTC)
        context = {
            "plan_id": identifier,
            "action": plan.action,
            "source_run_id": str(plan.source_run_id) if source else None,
            "source_manifest_hash": source["source_manifest_hash"] if source else None,
            "differences": delta,
            "dispatch": plan.dispatch,
            "declared_gateway_mode": gateway_mode(manifest.get("adapter_type"), self.mode),
            "queue_deadline": (
                now + timedelta(seconds=plan.configuration.limits.timeout_seconds)
            ).isoformat(),
            "source_modes": source["gateway_modes"] if source else [],
            **({"trial": trial} if trial else {}),
        }
        record = {
            "owner": owner,
            "request": plan.model_dump(mode="json"),
            "environment": self.environment(),
            "workflow": context,
            "created_at": now.isoformat(),
            "expires_at": (now + timedelta(seconds=60)).isoformat(),
            "configuration_hash": canonical_hash(manifest),
            **({
                "normal_configuration_hash": canonical_hash(baseline),
                "normal_differences": normal_delta,
            } if baseline else {}),
        }
        if not blockers:
            with self.client() as client:
                client.set(self.key(owner, identifier), json.dumps(record), ex=90)
        return {
            "plan_id": identifier if not blockers else None,
            "request_id": str(plan.configuration.request_id),
            **({"normal_request_id": str(plan.normal_request_id)} if baseline else {}),
            "expires_at": record["expires_at"],
            "queue_deadline": context["queue_deadline"],
            "ready": not blockers,
            "blockers": blockers,
            "checks": [c.model_dump(mode="json") for c in report.checks],
            "configuration": plan.configuration.model_dump(mode="json"),
            "effective_limits": manifest["limits"],
            "workflow": context,
            "mode_label": "个人模型账户"
            if is_hosted(manifest.get("adapter_type")) else "外部 HTTP 对话服务"
            if is_external(manifest.get("adapter_type"))
            else "明确离线受控模型"
            if self.mode == "offline_test_double"
            else "真实模型执行器",
            "boundary": "仅排队不表示已执行；Worker、模型开关和预算仍在实际执行时检查。"
            if plan.dispatch == "queue_only"
            else "预检不执行模型或工具；创建时重新检查，实际执行仍受租约、确认与预算保护。",
        }

    async def commit(self, owner, body, *, trial_approved=False, authorize=None):
        with Session(self.engine) as session:
            WorkbenchService(self.engine, self.settings)._identity(session, owner)
            existing = session.scalar(
                select(TestRun).where(TestRun.run_uuid == str(body.request_id))
            )
            if existing:
                if existing.created_by != owner:
                    raise AgentError("run_not_found", "当前身份下找不到运行。", 404)
                if (existing.manifest_json.get("workflow") or {}).get("plan_id") != body.plan_id:
                    raise AgentError(
                        "run_request_conflict",
                        "请求标识已用于另一份配置，请先查证原创建回执。",
                        409,
                    )
                self.check_approval(existing.manifest_json["workflow"], trial_approved)
                if authorize:
                    authorize()
                result = {"run_id": existing.run_uuid, "receipt_reused": True}
                pair = existing.manifest_json["workflow"].get("fault_pair")
                if pair and pair.get("role") == "fault":
                    peer = RunService.owned_run(session, owner, pair["peer_run_id"])
                    if (peer.manifest_json.get("workflow") or {}).get("fault_pair") != {
                        "role": "normal", "peer_run_id": existing.run_uuid,
                    }:
                        raise AgentError("run_pair_incomplete", "无法核对故障对照的正常组。", 409)
                    result["normal_run_id"] = peer.run_uuid
                elif pair:
                    raise AgentError("run_plan_mismatch", "请通过原故障对照请求查证。", 409)
                return result
        with self.client() as client:
            raw = client.get(self.key(owner, body.plan_id))
        if not raw:
            raise AgentError("run_plan_expired", "预检不存在或已过期，请重新核对配置。", 409)
        record = json.loads(raw)
        self.check_approval(record["workflow"], trial_approved)
        if record["owner"] != owner or record["request"]["configuration"]["request_id"] != str(
            body.request_id
        ):
            raise AgentError("run_plan_mismatch", "预检身份或请求标识不一致。", 409)
        if (
            datetime.fromisoformat(record["expires_at"]) <= datetime.now(UTC)
            or record["environment"] != self.environment()
        ):
            raise AgentError("run_plan_expired", "环境、源码或预检期限已变化，请重新检查。", 409)
        plan = RunPlan.model_validate(record["request"])
        _, _, manifest = self.validate(owner, plan)
        if canonical_hash(manifest) != record["configuration_hash"]:
            raise AgentError("run_configuration_changed", "用例或执行条件已变化，请重新检查。", 409)
        _, blocked = await self.observe(plan, manifest, owner=owner)
        if blocked:
            raise AgentError(
                "run_preflight_blocked", "当前执行条件未就绪：" + "、".join(blocked), 409
            )
        if datetime.fromisoformat(record["workflow"]["queue_deadline"]) <= datetime.now(UTC):
            raise AgentError("run_queue_expired", "本次排队有效期已过，请重新核对。", 409)
        workflow = record["workflow"]
        if trial_approved:
            workflow["trial"] = {**workflow["trial"], "approved_by": owner}

        def verify_approval():
            self.require_live_trial_plan(owner, body)
            if authorize:
                authorize()

        runs = RunService(self.engine, self.settings)
        if plan.normal_request_id:
            baseline = normal_plan(plan)
            normal_hash = record["normal_configuration_hash"]
            if canonical_hash(self.validate(owner, baseline)[2]) != normal_hash:
                raise AgentError(
                    "run_configuration_changed", "正常组运行条件已变化，请重新检查。", 409,
                )
            pair = runs.create_fault_pair(
                owner, baseline.configuration, plan.configuration, workflow=workflow,
                normal_differences=record["normal_differences"],
                configuration_hashes={
                    "normal": normal_hash, "fault": record["configuration_hash"],
                },
            )
            return {**pair, "receipt_reused": False}
        identifier = runs.create(
            owner, plan.configuration, workflow=workflow,
            expected_configuration_hash=record["configuration_hash"],
            approval=verify_approval if trial_approved else None,
        )
        return {"run_id": identifier, "receipt_reused": False}

    @staticmethod
    def check_approval(workflow, trial_approved):
        if bool(workflow.get("trial")) != trial_approved:
            raise AgentError(
                "trial_approval_required", "该运行由原助手指令创建，请查阅原回执。", 409
            )

    def require_live_trial_plan(self, owner, body):
        with self.client() as client:
            raw = client.get(self.key(owner, body.plan_id))
        if raw:
            active = json.loads(raw)
            if (
                active["owner"] == owner and active["workflow"].get("trial")
                and active["request"]["configuration"]["request_id"] == str(body.request_id)
                and datetime.fromisoformat(active["expires_at"]) > datetime.now(UTC)
            ):
                return
        raise AgentError("trial_plan_expired", "原运行预检已过期。", 409)

    def resolve_trial(self, owner, body):
        # A lost HTTP response can race a commit. Serialize the absence check with creation.
        with advisory(self.engine, "create:" + str(body.request_id)) as connection:
            with Session(connection) as session:
                WorkbenchService(self.engine, self.settings)._identity(session, owner)
                existing = session.scalar(
                    select(TestRun).where(TestRun.run_uuid == str(body.request_id))
                )
                if existing:
                    context = existing.manifest_json.get("workflow") or {}
                    if (existing.created_by != owner or not context.get("trial")
                            or context.get("plan_id") != body.plan_id):
                        raise AgentError("trial_not_found", "找不到这次操作的运行回执。", 404)
                    return {"state": "created", "run_id": existing.run_uuid}
            try:
                self.require_live_trial_plan(owner, body)
            except AgentError:
                return {"state": "expired", "run_id": None}
            return {"state": "pending", "run_id": None}
