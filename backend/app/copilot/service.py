"""Bounded model/tool loop, immutable per-request receipts and verified source IDs."""

import json
import re
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage, messages_to_dict
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.gateway import CALL_SUMMARY_FIELDS, ModelGateway
from app.agents.json_output import parse_json_object
from app.agents.versions import canonical_hash
from app.cases.service import CaseService
from app.copilot import intent as copilot_intent
from app.copilot import official_references, public_search
from app.copilot.budget import (
    CALL_LIMIT,
    COPILOT_CONTEXT_BYTES,
    SESSION_CALL_LIMIT,
    TURN_CALL_LIMIT,
    CopilotBudget,
    authorized,
    unlimited_calls,
)
from app.copilot.execution_analysis import QUESTION, execution_evidence
from app.copilot.sources import SourceTools, clean
from app.copilot.store import HISTORY_LIMIT, TURN_LEASE_SECONDS, CopilotStore, turn_in_progress
from app.copilot.tasks import CopilotTasks, TaskRequest, recent_target, task_request
from app.core.config import PROJECT_ROOT
from app.core.deployment import source_fingerprint
from app.core.model_routing import resolve_role_model
from app.core.model_sources import model_options, normalize_saved_route, resolve_model_route
from app.core.roles import permits
from app.guidance.service import catalog
from app.interactive.budget import account_has_room
from app.schemas.copilot import (
    CitedStatement,
    CopilotAnswer,
    CopilotAsk,
    CopilotContext,
    CopilotCreate,
    GeneralAnswer,
)

TTL = 8 * 3600


CAP_CERTAINTY_TO_LIMITED = frozenset({"high", "medium", "moderate", "certain"})


def _normalize_copilot_answer_payload(payload):
    if not isinstance(payload, dict):
        return payload
    normalized = dict(payload)
    certainty = normalized.get("certainty")
    if isinstance(certainty, str) and certainty.strip().lower() in CAP_CERTAINTY_TO_LIMITED:
        normalized["certainty"] = "limited"
    missing = normalized.get("missing_evidence")
    if isinstance(missing, list):
        cleaned_missing = []
        for item in missing:
            if (
                isinstance(item, dict)
                and set(item).issubset({"text", "citations"})
                and isinstance(item.get("text"), str)
                and item["text"].strip()
                and item.get("citations", []) == []
            ):
                cleaned_missing.append(item["text"].strip())
            else:
                cleaned_missing.append(item)
        normalized["missing_evidence"] = cleaned_missing
    return normalized


_KEEP_COMPACT_KEYS = frozenset(
    {
        "source_id",
        "tool",
        "title",
        "content_hash",
        "status",
        "verdict",
        "task_outcome",
        "summary",
        "issues",
        "counts",
        "gaps",
        "code",
        "kind",
        "run_id",
        "execution_id",
        "case_key",
    }
)


def _compact_value(value, *, depth=0, str_limit=480, list_limit=8):
    if isinstance(value, str):
        if len(value) <= str_limit:
            return value
        return value[:str_limit] + f"…(已压缩，共{len(value)}字)"
    if isinstance(value, list):
        kept = [
            _compact_value(item, depth=depth + 1, str_limit=str_limit, list_limit=list_limit)
            for item in value[:list_limit]
        ]
        if len(value) > list_limit:
            kept.append({"_omitted_items": len(value) - list_limit})
        return kept
    if isinstance(value, dict):
        if depth >= 5:
            kept = {
                key: item
                for key, item in value.items()
                if key in _KEEP_COMPACT_KEYS and not isinstance(item, (list, dict))
            }
            return {**kept, "_omitted_fields": len(value) - len(kept)}
        out = {}
        for k, v in value.items():
            if k in _KEEP_COMPACT_KEYS and isinstance(v, str) and len(v) <= 512:
                out[k] = v
            else:
                out[k] = _compact_value(
                    v, depth=depth + 1, str_limit=str_limit, list_limit=list_limit
                )
        return out
    return value


def _compact_source_envelope(item, *, str_limit=480, list_limit=8):
    if not isinstance(item, dict):
        return item
    compacted = dict(item)
    if "content" in compacted:
        compacted["content"] = _compact_value(
            compacted["content"], depth=0, str_limit=str_limit, list_limit=list_limit
        )
        compacted["_context_compacted"] = True
    return compacted


def _compact_tool_messages(messages, *, str_limit=480, list_limit=8):
    for index, msg in enumerate(messages):
        if not isinstance(msg, ToolMessage) or not isinstance(msg.content, str):
            continue
        try:
            parsed = json.loads(msg.content)
        except ValueError:
            if len(msg.content) > str_limit:
                messages[index] = msg.model_copy(
                    update={"content": msg.content[:str_limit] + "…"}
                )
            continue
        if isinstance(parsed, dict) and "source_id" in parsed:
            compact = _compact_source_envelope(
                parsed, str_limit=str_limit, list_limit=list_limit
            )
        elif isinstance(parsed, dict) and isinstance(parsed.get("public_sources"), list):
            compact = {
                **parsed,
                "public_sources": [
                    _compact_source_envelope(s, str_limit=str_limit, list_limit=list_limit)
                    for s in parsed["public_sources"]
                ],
            }
        else:
            compact = _compact_value(parsed, depth=0, str_limit=str_limit, list_limit=list_limit)
        messages[index] = msg.model_copy(
            update={"content": json.dumps(compact, ensure_ascii=False, default=str)}
        )


_UUID_RE = re.compile(
    r"(?<![0-9a-f])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![0-9a-f])", re.I
)
_RUN_FAILURE_INTENT_RE = re.compile(r"失败|断言|聚合|原因|排查|分析|报错|错误|异常|未通过")
_RUN_COMPARE_INTENT_RE = re.compile(r"对比|比较|差异|退化|改善|\bvs\b", re.I)
_RUN_INSPECT_INTENT_RE = re.compile(r"查看|核对|状态|进度|等待输入|卡在")


def _explicit_run_lookup(question):
    uuids = list(dict.fromkeys(m.lower() for m in _UUID_RE.findall(question)))
    if not uuids:
        return None
    if len(uuids) >= 2 and _RUN_COMPARE_INTENT_RE.search(question):
        return "compare_two_runs", {"left_run_id": uuids[0], "right_run_id": uuids[1]}
    if _RUN_FAILURE_INTENT_RE.search(question):
        return "analyze_run_failures", {"run_id": uuids[0]}
    if _RUN_INSPECT_INTENT_RE.search(question):
        return "read_my_run", {"run_id": uuids[0]}
    return None


_RUN_FOLLOWUP = re.compile(
    r"^(?:那|所以|然后)?(?:为什么|为啥|怎么办|怎么处理|现在呢|原因呢|还有呢|然后呢|继续|展开|具体点)[呢呀啊？?！。]*$"
    r"|^(?:那|所以)?(?:下一步|怎么修|如何修|继续排查|再分析|再查|再看|给我证据|证据呢|核对这条)"
    r"|断言|失败在哪|未通过|哪一步|(?:为什么|为啥|为何)(?:会|又)?失败"
    r"|(?:这次|这条|刚才|上次|该)(?:运行|故障|错误|结果|分析|证据|对比|比较|差异|退化)"
)


def _focus(context, hosted=None):
    return [context.get(k) for k in ("object_kind", "object_id", "comparison_run_id")] + [
        str(hosted) if hosted else None
    ]


def _run_focus(sources):
    """Remember identifiers from server evidence only. Never reuse an earlier snapshot."""
    observed = set()
    for source in sources:
        loc = source.get("locator") or {}
        if loc.get("kind") == "run_comparison":
            return [loc["id"], loc["right_id"]]
        if loc.get("kind") == "run":
            observed.add(loc["id"])
    return list(observed) if len(observed) == 1 else []


def _followup_lookup(question, history, context):
    if _UUID_RE.search(question) or copilot_intent.looks_like_task_request(question, None):
        return None
    if not (
        _RUN_FOLLOWUP.search(question) or public_search.REFRESH_FOLLOWUP.fullmatch(question)
        or re.search(r"运行|证据|故障|报错", question) and (
            _RUN_FAILURE_INTENT_RE.search(question) or _RUN_INSPECT_INTENT_RE.search(question)
        )
    ):
        return None
    latest = history[-1] if history and history[-1].get("scope") == "platform" else {}
    runs = latest.get("evidence_runs", [])
    if len(runs) == 2:
        return "compare_two_runs", {"left_run_id": runs[0], "right_run_id": runs[1]}
    if not runs and context.comparison_run_id:
        return "read_comparison", {}
    if context.object_kind == "execution":
        return "read_run_evidence", {}
    if not runs and context.object_kind == "run":
        runs = [str(context.object_id)]
    if not runs:
        return None
    if _RUN_FAILURE_INTENT_RE.search(question) or (
        latest.get("failure_analysis") and not _RUN_INSPECT_INTENT_RE.search(question)
    ):
        return "analyze_run_failures", {"run_id": runs[0]}
    return "read_my_run", {"run_id": runs[0]}


def _prefetch_explicit_run_sources(tools, question, emit, check=None, *, lookup=None):
    """Best-effort preload of owned dev run evidence when question names run UUID(s)."""
    lookup = lookup or _explicit_run_lookup(question)
    if not lookup or lookup[0] not in tools.tool_inputs():
        return
    tool_name, args = lookup
    selected = tools.observation.get("selection") or {}
    if (
        tool_name == "read_my_run" and selected.get("kind") == "run"
        and str(selected["id"]).lower() == args["run_id"]
    ):
        # The selection only carries metadata. Read the actual execution states here.
        tool_name, args = "read_run_evidence", {}
    if check:
        check()
    label = SourceTools.LABELS[tool_name]
    emit("stage", {"stage": "prefetch", "label": f"预取{label}"})
    try:
        tools.invoke(tool_name, args)
    except AgentError as exc:
        if exc.status_code == 404 and _UUID_RE.search(question):
            return
        raise
    emit("tool", {"tool": tool_name, "label": label, "status": "done"})


def configuration(settings):
    files = list(Path(__file__).parent.glob("*.py")) + [Path(__file__).with_name("prompt.txt")]
    files += [
        PROJECT_ROOT / name
        for name in (
            "backend/app/agents/gateway.py",
            "backend/app/schemas/copilot.py",
            "backend/app/guidance/service.py",
            "backend/app/guidance/catalog.json",
            "backend/uv.lock",
        )
    ]
    value = {
        "role": "copilot",
        "model": resolve_role_model(settings, "copilot"),
        "base_url": settings.deepseek_base_url,
        "automatic_retries": settings.model_max_retries,
        "thinking": settings.copilot_thinking,
        "max_output_tokens": settings.copilot_max_output_tokens,
        "web_search_provider": public_search.provider(settings),
        "protocol": "copilot-rag-1",
        "sources": {
            p.relative_to(PROJECT_ROOT).as_posix(): canonical_hash(p.read_text(encoding="utf-8"))
            for p in files
        },
        "request_seconds": min(
            max(45, min(120, settings.model_timeout_seconds))
            if settings.copilot_thinking == "enabled"
            else 45,
            settings.model_timeout_seconds,
        ),
        "backend_source_fingerprint": source_fingerprint(),
        "max_turn_calls": TURN_CALL_LIMIT,
        "local_unlimited_calls": unlimited_calls(settings),
        "context_bytes": COPILOT_CONTEXT_BYTES,
        "cloud_binding": [settings.cloud_deployment_id, settings.cloud_approval_sha256],
    }
    from app.copilot.rag import identity

    value["knowledge"] = identity()
    return {**value, "config_hash": canonical_hash(value)}


class CopilotService:
    def __init__(
        self, engine, redis, settings, *, tools_factory=None, gateway_factory=None, rag_factory=None
    ):
        self.engine, self.redis, self.settings = engine, redis, settings
        self.tools_factory = tools_factory or (
            lambda owner, context: SourceTools(engine, settings, owner, context)
        )
        self.gateway_factory = gateway_factory
        self.rag_factory = rag_factory
        self.prefix = (
            "ac:t17e:copilot:"
            + canonical_hash([str(engine.url.set(password=None)), settings.executor_namespace])[:16]
        )
        self.store = CopilotStore(engine)

    def key(self, session_id):
        return self.prefix + ":session:" + str(UUID(str(session_id)))

    def identity(self, owner):
        from app.auth.service import account_stamp

        with Session(self.engine) as session:
            return account_stamp(CaseService.role(session, owner))

    def access(self, owner):
        with Session(self.engine) as db:
            can_execute = permits(CaseService.role(db, owner).role, "operator")
        model = configuration(self.settings)
        ledger = CopilotBudget(self.redis, self.settings, "access")
        raw = self.redis.hgetall(ledger.key)
        account = {(k.decode() if isinstance(k, bytes) else k): int(v) for k, v in raw.items()}
        call_limit = None if unlimited_calls(self.settings) else CALL_LIMIT
        requested = ledger.amount()
        enabled = (
            authorized(self.settings)
            and bool(self.settings.deepseek_api_key.get_secret_value())
            and account_has_room(account, requested, call_limit, dev_open=ledger.dev_open)
        )
        reason = "" if enabled else "AI调用未启用或独立额度不可用；基础指引仍可阅读。"
        return {
            "enabled": bool(enabled),
            "tasks_enabled": can_execute,
            "web_search": True,
            "stream": True,
            "durable_sessions": self.store.enabled,
            "reason": reason,
            "configuration": model,
            "model_options": model_options(
                self.engine,
                self.settings,
                owner,
                role="copilot",
                platform_available=bool(enabled),
                platform_reason=reason,
            ),
            "budget": account,
            "limits": {
                "turn_calls": TURN_CALL_LIMIT,
                "session_calls": None if unlimited_calls(self.settings) else SESSION_CALL_LIMIT,
                "total_calls": call_limit,
                "session_microusd": None if requested < 0 else ledger.session_cap(),
                "request_seconds": model["request_seconds"],
                "turn_seconds": 120,
            },
        }

    def proactive_alerts(self, owner):
        """Fast read-only SQL scan for recent waiting_input or failed dev runs; 0 model calls."""
        from datetime import timedelta

        from sqlalchemy import desc, select

        from app.copilot.sources import is_development_run
        from app.models import TestExecution, TestRun

        alerts = []
        now = datetime.now(UTC)
        cutoff = now - timedelta(days=7)
        with Session(self.engine) as db:
            CaseService.role(db, owner)
            recent_runs = list(
                db.scalars(
                    select(TestRun)
                    .where(TestRun.created_by == owner, TestRun.created_at >= cutoff)
                    .order_by(desc(TestRun.id))
                    .limit(12)
                )
            )
            dev_runs = [r for r in recent_runs if is_development_run(r.manifest_json or {})][:6]
            run_ids = [r.id for r in dev_runs]
            execs_by_run: dict[int, list[TestExecution]] = {}
            if run_ids:
                for row in db.scalars(
                    select(TestExecution)
                    .where(TestExecution.run_id.in_(run_ids))
                    .order_by(TestExecution.id)
                ):
                    execs_by_run.setdefault(row.run_id, []).append(row)
            for run in dev_runs:
                execs = execs_by_run.get(run.id, [])
                waiting = [e for e in execs if e.status == "waiting_input"]
                if waiting:
                    first = waiting[0]
                    short_id = run.run_uuid[:8]
                    alerts.append(
                        {
                            "id": f"waiting:{first.execution_uuid}",
                            "severity": "warning",
                            "kind": "waiting_input",
                            "title": f"运行 {short_id} 有 {len(waiting)} 条执行等待人工确认",
                            "detail": "Agent 已暂停等待输入或确认，未处理前该执行将保持等待态。",
                            "route": (
                                f"/runs/{run.run_uuid}?view=overview"
                                f"&execution={first.execution_uuid}"
                            ),
                            "suggested_question": (
                                f"帮我核对运行 {run.run_uuid} 中等待输入的执行当前卡在什么条件"
                            ),
                        }
                    )
                    if len(alerts) >= 3:
                        break
                    continue
                failed = [e for e in execs if e.status in {"failed", "error"}]
                if failed:
                    short_id = run.run_uuid[:8]
                    alerts.append(
                        {
                            "id": f"failed:{run.run_uuid}",
                            "severity": "danger",
                            "kind": "run_failures",
                            "title": f"最近运行 {short_id} 有 {len(failed)}/{len(execs)} 条未通过",
                            "detail": "可以让小狐狸聚合失败断言与轨迹定位根因，或前往证据页复查。",
                            "route": f"/runs/{run.run_uuid}",
                            "suggested_question": (
                                f"请聚合分析运行 {run.run_uuid} 的失败断言、可能原因和修复建议"
                            ),
                        }
                    )
                    if len(alerts) >= 3:
                        break
        return {"items": alerts[:3], "checked_at": now.isoformat()}

    def session_id(self, owner, binding, request_id):
        return str(uuid5(NAMESPACE_URL, f"{self.prefix}:{owner}:{binding}:{request_id}"))

    def create(self, owner, binding, values, *, analysis=None):
        context = CopilotContext.model_validate(values.model_dump(exclude={"request_id"}))
        tools = self.tools_factory(owner, context)
        config = configuration(self.settings)
        session_id = self.session_id(owner, binding, values.request_id)
        context_data = context.model_dump(mode="json")
        record = {
            "session_id": session_id,
            "owner": owner,
            "auth_binding": binding,
            "identity_stamp": self.identity(owner),
            "context": context_data,
            "context_hash": canonical_hash(context_data),
            "configuration_hash": config["config_hash"],
            "created_at": datetime.now(UTC).isoformat(),
            "selected": self.selection_metadata(tools.observation["selection"]),
            "turns": 0,
        }
        if analysis is not None:
            record["execution_analysis"] = analysis
            record["context_hash"] = canonical_hash(
                {**context_data, "execution_analysis": analysis}
            )
        key = self.key(session_id)
        if (
            self.store.enabled and analysis is None and context.page not in {"judging", "semantic"}
            and not self.redis.get(key)
        ):
            self.store.create_session(record)
        else:
            self.redis.set(key, json.dumps(record, ensure_ascii=False), nx=True, ex=TTL)
        existing = self.load(owner, binding, session_id)
        if existing["context_hash"] != record["context_hash"]:
            raise AgentError(
                "copilot_create_conflict", "原创建请求已绑定其他上下文，请重新打开助手。", 409
            )
        return self.public(existing)

    def list_sessions(self, owner, *, limit=20):
        return {"items": self.store.list_sessions(owner, self.identity(owner), limit=limit)}

    def execution_analysis(
        self, owner, binding, run_id, execution_id, *, expected_hash=None, check=None
    ):
        evidence = clean(
            execution_evidence(self.engine, owner, run_id, execution_id), self.settings
        )
        fingerprint = canonical_hash(evidence)
        if expected_hash is not None and expected_hash != fingerprint:
            raise AgentError(
                "copilot_analysis_evidence_changed", "执行证据已更新，请刷新分析后重新核对。", 409
            )
        access = self.access(owner)
        request_id = uuid5(
            NAMESPACE_URL,
            "execution-analysis:" + fingerprint + ":" + access["configuration"]["config_hash"],
        )
        session_id = self.session_id(owner, binding, request_id)
        raw = self.redis.get(self.turn_key(session_id, request_id))
        turn = self.read_turn(owner, binding, session_id, request_id) if raw else None
        reason = ""
        if not evidence["terminal"]:
            reason = "执行尚未结束，可以先核对已记录的证据。"
        elif not (
            evidence["events"]
            or evidence["rules"]["total"]
            or evidence["business"].get("diagnostic")
            or evidence["business"].get("after") is not None
            or evidence["business"].get("received") is not None
        ):
            reason = "尚无可用于解读的规则、轨迹或回执。"
        elif not self.gateway_factory and not access["enabled"]:
            reason = "测试助手调用未启用或额度不可用，可以查看已采集的证据。"
        if expected_hash is not None and turn is None:
            if reason:
                raise AgentError("copilot_analysis_unavailable", reason, 409)
            if check:
                check()
            created = self.create(
                owner,
                binding,
                CopilotCreate(
                    request_id=request_id,
                    page="runs",
                    catalog_hash=catalog()[1],
                    object_kind="execution",
                    object_id=str(execution_id),
                ),
                analysis={
                    "run_id": str(run_id),
                    "execution_id": str(execution_id),
                    "evidence_hash": fingerprint,
                    "request_id": str(request_id),
                },
            )
            turn = self.ask(
                owner,
                binding,
                session_id,
                CopilotAsk(
                    request_id=request_id, context_hash=created["context_hash"], question=QUESTION
                ),
                check=check,
            )
        if check:
            check()
        return {
            "evidence": evidence,
            "evidence_hash": fingerprint,
            "enabled": not reason,
            "reason": reason,
            "turn": turn,
        }

    def load(self, owner, binding, session_id, *, read_only=False, discussion=False):
        sid = str(UUID(str(session_id)))
        record = self.store.load_session(sid)
        if record is None:
            raw = self.redis.get(self.key(sid))
            if not raw:
                raise AgentError(
                    "copilot_session_missing", "助手会话已过期，请在当前页面重新开始。", 404
                )
            record = json.loads(raw)
        if (
            record["owner"] != owner
            or record["identity_stamp"] != self.identity(owner)
            or (not record.get("_durable") and record["auth_binding"] != binding)
        ):
            raise AgentError("copilot_session_forbidden", "当前身份不能访问此助手会话。", 403)
        if discussion and not record.get("execution_analysis"):
            return record
        changed = record["configuration_hash"] != configuration(self.settings)["config_hash"]
        if changed and not read_only:
            raise AgentError(
                "copilot_version_changed", "助手版本已变化，请在当前上下文重新开始。", 409
            )
        context = record["context"]
        if changed:
            context = {**context, "catalog_hash": catalog()[1]}
        self.tools_factory(owner, CopilotContext.model_validate(context))
        if changed:
            record["history_only"] = True
        return record

    def read_discussion(self, owner, binding, session_id):
        record = self.load(owner, binding, session_id, read_only=True, discussion=True)
        if record.get("execution_analysis"):
            record["history_only"] = True
        else:
            # The creation page may no longer be accessible. Its saved title is
            # unnecessary for restoring the discussion and each receipt is checked below.
            record["selected"] = None
        data = self.public(record)
        if record.get("title"):
            data["title"] = record["title"]
        if record.get("_durable"):
            data.update(self.store.turn_index(record["session_id"], owner))
        return data

    def public(self, record):
        fields = {
            k: record[k]
            for k in (
                "session_id",
                "context",
                "context_hash",
                "configuration_hash",
                "created_at",
                "selected",
                "turns",
            )
        }
        if record.get("history_only"):
            fields["history_only"] = True
        if record.get("_durable"):
            fields["durable"] = True
        return fields

    def selection_metadata(self, selected):
        if not selected:
            return None
        return clean(
            {key: str(selected[key])[:160] for key in ("kind", "id", "title", "status")},
            self.settings,
        )

    def turn_key(self, session_id, request_id):
        return self.key(session_id) + ":turn:" + str(UUID(str(request_id)))

    def saved_context_tools(self, owner, context):
        current = CopilotContext.model_validate({**context, "catalog_hash": catalog()[1]})
        return self.tools_factory(owner, current)

    def read_turn(self, owner, binding, session_id, request_id):
        record = self.load(owner, binding, session_id, read_only=True, discussion=True)
        receipt = self.saved_turn(record, request_id)
        if receipt is None:
            raise AgentError("copilot_turn_missing", "没有该问题的回执，请保留原请求标识。", 404)
        if not record.get("execution_analysis"):
            self.saved_context_tools(owner, receipt.get("context", record["context"]))
        if record.get("history_only"):
            receipt.pop("task_operation", None)
            if receipt.get("task"):
                receipt["task"]["active"] = False
            receipt["model_route"] = normalize_saved_route(
                receipt.get("model_route"), self.settings, "copilot"
            )
            return receipt
        resolved = self.task_receipt(owner, receipt)
        if resolved["status"] == "processing" and not turn_in_progress(
            resolved["status"], datetime.fromisoformat(resolved["created_at"]), datetime.now(UTC)
        ):
            resolved.update(status="failed", error="这次处理已中断，原请求已保留。可继续对话。")
            if resolved.get("task"):
                resolved["task"].update(state="unknown", active=False)
        resolved["model_route"] = normalize_saved_route(
            resolved.get("model_route"), self.settings, "copilot"
        )
        return resolved

    def saved_turn(self, record, request_id):
        sid, rid = record["session_id"], str(UUID(str(request_id)))
        if record.get("_durable"):
            saved = self.store.load_turn(sid, rid)
            if saved is None:
                return None
            owner, receipt = saved
            if owner != record["owner"]:
                raise AgentError("copilot_session_forbidden", "当前身份不能访问此助手会话。", 403)
            return receipt
        raw = self.redis.get(self.turn_key(sid, rid))
        return json.loads(raw) if raw else None

    def import_active_discussion(self, record):
        receipts = []
        for key in set(self.redis.scan_iter(match=self.key(record["session_id"]) + ":turn:*")):
            raw = self.redis.get(key)
            if raw:
                receipt = json.loads(raw)
                if receipt["session_id"] == record["session_id"]:
                    receipts.append(clean(receipt, self.settings))
        receipts.sort(key=lambda turn: (turn["created_at"], turn["request_id"]))
        self.store.create_session(
            {**record, "history": self.history(record["session_id"])}, receipts
        )

    def task_receipt(self, owner, receipt):
        operation = receipt.pop("task_operation", None)
        task = receipt.get("task")
        if operation and (not task or task["active"]):
            from app.schemas.workflow import CommitPlan

            tasks = CopilotTasks(self.engine, self.settings)
            kind = operation.pop("kind", "run")
            if kind == "save_case":
                latest = tasks.saved_status(owner, operation, receipt["created_at"])
            elif kind == "cancel":
                latest = tasks.cancellation_status(owner, operation["run_id"])
            else:
                latest = tasks.run_status(owner, CommitPlan.model_validate(operation))
            if (
                latest.get("run_id")
                or latest.get("case_id")
                or latest["state"] == "checking"
                or not receipt["error"]
                or (receipt.get("error_code") == "copilot_unavailable")
            ):
                receipt.update(
                    task=latest,
                    status="processing" if latest["state"] == "checking" else "completed",
                    error=None,
                )
        return receipt

    def ask(self, owner, binding, session_id, body, *, check=None, progress=None):
        def emit(event_type, data):
            if progress is not None:
                try:
                    progress(event_type, data)
                except Exception:
                    pass

        progress_options = {"progress": progress} if progress is not None else {}
        discussion = body.context is not None
        record = self.load(owner, binding, session_id, discussion=discussion)
        if body.context_hash != record["context_hash"]:
            message = (
                "会话标识与原讨论不匹配。"
                if discussion else "当前页面或对象已变化，请重新开始。"
            )
            raise AgentError("copilot_context_changed", message, 409)
        raw_question = body.question.strip()
        question = clean(raw_question, self.settings)
        if not question:
            raise AgentError("copilot_question_empty", "请输入要解释的问题。", 400)
        analysis = record.get("execution_analysis")
        if analysis and (
            discussion or question != QUESTION or str(body.request_id) != analysis["request_id"]
        ):
            raise AgentError(
                "copilot_analysis_request_mismatch", "运行分析已绑定原执行和原请求。", 409
            )
        context = body.context or CopilotContext.model_validate(record["context"])
        context_data = context.model_dump(mode="json")
        protected = context.page in ("judging", "semantic")
        if body.hosted_session_id and not protected:
            with Session(self.engine) as db:
                question = CopilotTasks(self.engine, self.settings).trials.goal(db, owner, question)
        key = self.turn_key(session_id, body.request_id)
        question_hash = canonical_hash(
            [question, str(body.hosted_session_id)] if body.hosted_session_id else question
        )
        if discussion:
            question_hash = canonical_hash([question_hash, context_data])
        if body.confirmation_id:
            question_hash = canonical_hash([question_hash, str(body.confirmation_id)])
        if body.model_route and body.model_route.source == "personal":
            question_hash = canonical_hash(
                [question_hash, body.model_route.model_dump(mode="json")]
            )
        lock = self.redis.lock(
            self.key(session_id) + ":lock", timeout=TURN_LEASE_SECONDS, blocking_timeout=0
        )
        if not lock.acquire(blocking=False):
            raise AgentError("copilot_busy", "本会话上一问题仍在处理，请查询原回执。", 409)
        try:
            record = self.load(owner, binding, session_id, discussion=discussion)
            if (
                self.store.enabled and not record.get("_durable") and not (analysis or protected)
                and record["context"]["page"] not in {"judging", "semantic"}
            ):
                self.import_active_discussion(record)
                record = self.load(owner, binding, session_id, discussion=discussion)
            durable = record.get("_durable", False)
            old = self.saved_turn(record, body.request_id)
            if old:
                if old["question_hash"] != question_hash:
                    raise AgentError("copilot_request_conflict", "同一请求标识不能更换问题。", 409)
                return self.read_turn(owner, binding, session_id, body.request_id)
            if not unlimited_calls(self.settings) and record["turns"] >= SESSION_CALL_LIMIT:
                raise AgentError(
                    "copilot_session_limit", "本会话已达到12轮上限，请查看已有记录。", 429
                )
            try:
                tools = self.tools_factory(owner, context)
            except AgentError as exc:
                if discussion:
                    # The original request key is absent and we hold the session lock.
                    # The browser can safely keep the draft without waiting for a receipt.
                    raise AgentError(
                        "copilot_turn_rejected", exc.message, exc.status_code
                    ) from None
                raise
            resolved_route = resolve_model_route(
                self.engine,
                self.settings,
                owner,
                body.model_route if not protected else None,
                role="copilot",
            )
            focus = _focus(context_data, body.hosted_session_id)
            memory = (
                self.visible_history(owner, record, focus) if not (analysis or protected) else []
            )
            named = {u.lower() for u in _UUID_RE.findall(question)}
            if named and memory and named != set(memory[-1].get("evidence_runs", [])):
                memory = []
            request = None
            pending_req = None
            progress_request = None
            pending = record.get("pending_task")
            if not (analysis or protected):
                if pending and (
                    pending.get("confirmation_id") and pending.get("confirmation_scope")
                    != canonical_hash([context_data, focus])
                    or pending.get("chat_id") and body.hosted_session_id
                    and pending["chat_id"] != str(body.hosted_session_id)
                    or pending.get("target_focus") and pending["target_focus"] != focus
                    and any(focus)
                ):
                    record.pop("pending_task", None)
                    pending = None
                pending_req = TaskRequest(**pending) if pending else None
                request = task_request(
                    question,
                    pending_req,
                    chat_id=str(body.hosted_session_id) if body.hosted_session_id else None,
                    confirmation_id=str(body.confirmation_id) if body.confirmation_id else None,
                )
                if pending_req and pending_req.confirmation_id:
                    record.pop("pending_task", None)
                    pending = pending_req = None
                if not request and pending and pending.get("kind") in {"run", "suggest"} and (
                    public_search.REFRESH_FOLLOWUP.fullmatch(question)
                ):
                    request = pending_req
                elif not request and memory and memory[-1].get("scope") == "platform" and (
                    public_search.REFRESH_FOLLOWUP.fullmatch(question)
                ):
                    if not pending:
                        progress_request = memory[-1].get("run_request_id")
                        if not progress_request:
                            request = recent_target(memory)
                elif request and request.kind == "run" and not (
                    pending or request.adapter or request.version_id or request.invalid_version
                    or request.case_key or request.current_case or context.object_kind == "version"
                    or body.hosted_session_id
                ):
                    previous = recent_target(memory)
                    if previous:
                        request = replace(
                            request, adapter=previous.adapter, version_id=previous.version_id
                        )
            elif pending and pending.get("confirmation_id"):
                record.pop("pending_task", None)
            scope, query = (
                ("platform", None)
                if analysis or protected or request or progress_request
                else public_search.scope(question, memory)
            )
            explicit_lookup = (
                (_explicit_run_lookup(question) or _followup_lookup(question, memory, context))
                if scope != "web" and not (analysis or protected or request or progress_request)
                else None
            )
            explicit_read = explicit_lookup and explicit_lookup[0] in tools.tool_inputs()
            if explicit_read:
                scope, query = "platform", None
            classify = (
                scope != "web"
                and not (analysis or protected or request or progress_request or explicit_read)
                and copilot_intent.looks_like_task_request(question, pending_req)
                and permits(tools.observation["role"], "operator")
            )
            emit("stage", {"stage": "routing", "label": "理解问题与判断范围"})
            if not (analysis or protected) and (
                request or classify or scope in {"web", "general"}
                or public_search.PUBLIC_TECH.search(question)
            ):
                with Session(self.engine) as db:
                    question = CopilotTasks(self.engine, self.settings).trials.goal(
                        db, owner, question
                    )
            turn_config = configuration(self.settings)["config_hash"] if discussion else None

            def check_identity():
                if check:
                    check()
                if discussion and configuration(self.settings)["config_hash"] != turn_config:
                    raise AgentError(
                        "copilot_version_changed", "助手配置已更新，请重新发送本轮问题。", 409
                    )
                self.load(owner, binding, session_id, discussion=discussion)

            def check_turn():
                check_identity()
                if durable:
                    self.store.ensure_active(record["session_id"], str(body.request_id))
            if analysis:
                evidence = clean(
                    execution_evidence(
                        self.engine, owner, analysis["run_id"], analysis["execution_id"]
                    ),
                    self.settings,
                )
                if canonical_hash(evidence) != analysis["evidence_hash"]:
                    raise AgentError(
                        "copilot_analysis_evidence_changed",
                        "执行证据已更新，请刷新分析后重新核对。",
                        409,
                    )
                tools.allowed_actions = [
                    key for key in tools.allowed_actions if key in ("run.trace", "run.assertions")
                ]
                tools.add(
                    "execution_analysis",
                    "本次开发执行的冻结用例与观测记录",
                    evidence,
                    action="run.trace",
                    limit=16000,
                    locator={
                        "kind": "run",
                        "id": analysis["run_id"],
                        "event_ids": [event["id"] for event in evidence["events"]],
                    },
                )
            elif not (request or progress_request) and scope == "platform":
                tools.invoke("read_guide", {})
                if context.object_kind == "case":
                    tools.invoke("read_selection", {})
            references = (
                official_references.knowledge(question)
                if not (analysis or protected or request) and scope != "general"
                else []
            )
            result = {
                "request_id": str(body.request_id),
                "session_id": str(session_id),
                "context_hash": record["context_hash"],
                "context": context_data,
                "question": "独立评审页提问" if protected else question,
                "question_hash": question_hash,
                "model_route": resolved_route.public_summary(),
                "status": "processing",
                "mode": "offline_control" if self.gateway_factory else "ai",
                "created_at": datetime.now(UTC).isoformat(),
                "calls": [],
                "sources": [],
                "trace": [],
                "answer": None,
                "error": None,
            }
            if scope != "platform":
                result["answer_scope"] = scope
            if durable:
                if self.store.begin_turn(record, clean(result, self.settings)) is None:
                    return self.read_turn(owner, binding, session_id, body.request_id)
            elif not self.redis.set(key, json.dumps(result, ensure_ascii=False), nx=True, ex=TTL):
                raise AgentError("copilot_busy", "原问题已接收，请核对回执。", 409)

            def remember(operation):
                result["task_operation"] = operation
                cleaned_result = clean(result, self.settings)
                if durable:
                    self.store.remember_operation(record, cleaned_result)
                    record.pop("pending_task", None)
                    return
                record.pop("pending_task", None)
                with self.redis.pipeline() as pipe:
                    pipe.set(key, json.dumps(cleaned_result, ensure_ascii=False), xx=True, ex=TTL)
                    pipe.set(
                        self.key(session_id),
                        json.dumps(record, ensure_ascii=False),
                        xx=True,
                        keepttl=True,
                    )
                    saved, active = pipe.execute()
                if not saved or not active:
                    raise AgentError("copilot_session_expired", "原问题记录已过期。", 409)

            try:
                answer_options = dict(progress_options)
                answer_options["route"] = resolved_route
                model_enabled = (
                    True
                    if resolved_route.source == "personal"
                    else bool(self.gateway_factory or self.access(owner)["enabled"])
                )
                if classify and question == raw_question and model_enabled:
                    emit("stage", {"stage": "intent", "label": "识别对话中的测试任务意图"})
                    started = time.monotonic()
                    answer_options["deadline"] = started + 120
                    intent_messages = copilot_intent.build_intent_messages(
                        question, context_data, pending_req
                    )
                    intent_reply = None
                    try:
                        intent_reply = self.invoke_model(
                            self.gateway(record["session_id"], route=resolved_route),
                            intent_messages,
                            [],
                            result,
                            deadline=started + 30,
                            check=check_turn,
                            attempt_limit=1,
                        )
                    except AgentError as exc:
                        if exc.code not in {"model_empty_response", "model_output_truncated"}:
                            raise
                    check_turn()
                    inferred = None
                    if intent_reply and not (
                        intent_reply.tool_calls or intent_reply.invalid_tool_calls
                    ):
                        inferred = copilot_intent.parse_intent_response(
                            intent_reply.content,
                            question,
                            pending_req,
                            chat_id=str(body.hosted_session_id) if body.hosted_session_id else None,
                        )
                    if inferred is not None:
                        if inferred.kind == "run" and not (
                            pending_req
                            or inferred.adapter
                            or inferred.version_id
                            or inferred.case_key
                            or inferred.current_case
                            or context.object_kind == "version"
                            or body.hosted_session_id
                        ):
                            previous = recent_target(memory)
                            if previous:
                                inferred = replace(
                                    inferred,
                                    adapter=previous.adapter,
                                    version_id=previous.version_id,
                                )
                        request = inferred
                        scope = "platform"
                        result.pop("answer_scope", None)
                if protected:
                    result["mode"] = "deterministic"
                    result["status"] = "restricted"
                    result["error"] = (
                        "独立标注与语义复核页面仅提供通用指南，不将问题或样本发送模型。"
                    )
                elif request:
                    with Session(self.engine) as db:
                        CaseService.role(db, owner, "operator")
                    if not result["calls"]:
                        result["mode"] = "deterministic"
                    if question != raw_question:
                        raise AgentError(
                            "copilot_task_sensitive_text", "请去掉指令中的敏感信息后再发送。", 400
                        )
                    result["task"], pending = CopilotTasks(self.engine, self.settings).handle(
                        owner, request, {**record, "context": context_data}, body,
                        remember, check_turn,
                    )
                    if pending:
                        record["pending_task"] = asdict(replace(
                            pending,
                            target_focus=focus if any(focus) else pending.target_focus,
                            confirmation_scope=canonical_hash([context_data, focus])
                            if pending.confirmation_id else None,
                        ))
                    else:
                        record.pop("pending_task", None)
                    result["status"] = "completed"
                elif progress_request:
                    original = self.read_turn(owner, binding, session_id, progress_request)
                    result.update(
                        mode="deterministic", status="completed",
                        task={**original["task"], "active": False},
                    )
                elif (
                    not memory and not explicit_read
                    and public_search.REFRESH_FOLLOWUP.fullmatch(question)
                ):
                    result.update(
                        mode="deterministic", status="completed",
                        error="你想确认哪项进展？可以告诉我测试对象或运行编号。",
                    )
                elif scope in {"web", "general"}:
                    safe_text = question == raw_question
                    lookup = public_search.candidate(query or question) if safe_text else None
                    if scope == "web" and references and safe_text:
                        result["mode"] = "deterministic"
                        self.reference_answer(self.add_references(tools, references), result)
                    elif scope == "web" and not lookup:
                        raise AgentError(
                            "copilot_web_query_private", "请输入可公开查询的主题。", 400
                        )
                    else:
                        if lookup and public_search.CURRENT.search(lookup):
                            public_search.check_realtime(self.settings)
                        if model_enabled:
                            self.run_general(
                                owner,
                                record,
                                question,
                                memory,
                                tools,
                                result,
                                check_turn,
                                query=lookup,
                                search_required=scope == "web",
                                **answer_options,
                            )
                        else:
                            result.update(
                                mode="deterministic",
                                status="unavailable",
                                error="助手模型暂不可用，平台基础指引仍可阅读。",
                            )
                elif not model_enabled:
                    result["mode"] = "deterministic"
                    if references:
                        self.reference_answer(self.add_references(tools, references), result)
                    else:
                        result["status"] = "unavailable"
                        result["error"] = "AI未启用；以下为版本化基础指南，未调用模型。"
                else:
                    self.add_references(tools, references)
                    self.run(
                        owner, record, body, question, tools, result, check_turn, memory,
                        lookup=explicit_lookup, **answer_options,
                    )
            except (AgentError, ValidationError, ValueError, TypeError, KeyError) as exc:
                result["status"] = "failed"
                result["answer"] = None
                result["error"] = getattr(
                    exc, "message", "返回内容或来源校验未通过，未展示为可靠结论。"
                )
                result["error_code"] = getattr(exc, "code", "copilot_answer_invalid")
            except Exception:
                result["status"] = "failed"
                result["answer"] = None
                result["error"] = "助手请求未完成，请查看原回执；基础指引仍可使用。"
                result["error_code"] = "copilot_unavailable"
            if (
                result["status"] in ("failed", "unavailable")
                and not (analysis or protected or request or progress_request)
            ):
                result["retryable_question"] = True
            result["sources"] = list(tools.sources.values())
            result["trace"] = tools.trace
            result["finished_at"] = datetime.now(UTC).isoformat()
            if not (request or progress_request) and scope == "platform":
                result["semantic_boundary"] = (
                    "来源ID、归属和快照完整性已校验；语义支持仍需人工核对。"
                )
            # Save the original receipt before checking whether the browser can still receive it.
            cleaned_result = clean(result, self.settings)
            history_entry = None
            if result["status"] == "completed" and not (protected or analysis):
                statements = result["answer"]["facts"] if result["answer"] else []
                summary = [line["text"][:220] for line in statements[:2]]
                if result.get("task"):
                    summary = [result["task"]["summary"][:440]]
                history_entry = clean(
                    {
                        "scope": scope if scope != "web" else "general",
                        "context": context_data,
                        "question": question[:500],
                        "discussion_summary": summary,
                        **({"hosted_session_id": focus[-1]} if focus[-1] else {}),
                        **({"evidence_runs": ids, "failure_analysis": any(
                            s["tool"] == "analyze_run_failures" for s in result["sources"]
                        )} if (ids := _run_focus(result["sources"])) else {}),
                        **(
                            {
                                "run_request_id": progress_request or str(body.request_id),
                                "evidence_runs": [result["task"]["run_id"]],
                            }
                            if result.get("task", {}).get("kind") == "run"
                            and result["task"].get("run_id") else {}
                        ),
                    },
                    self.settings,
                )
            if durable:
                self.store.finish_turn(record, cleaned_result, history_entry)
            else:
                record["turns"] += 1
                with self.redis.pipeline() as pipe:
                    pipe.set(key, json.dumps(cleaned_result, ensure_ascii=False), ex=TTL)
                    pipe.set(
                        self.key(session_id), json.dumps(record, ensure_ascii=False),
                        xx=True, keepttl=True,
                    )
                    if history_entry:
                        memory_key = self.key(session_id) + ":history"
                        pipe.rpush(memory_key, json.dumps(history_entry, ensure_ascii=False))
                        pipe.ltrim(memory_key, -HISTORY_LIMIT, -1)
                        pipe.expire(memory_key, TTL)
                    _, updated, *_ = pipe.execute()
                if not updated:
                    raise AgentError(
                        "copilot_session_expired", "助手会话已过期，原问题回执保留。", 409
                    )
            check_identity()
            return self.task_receipt(owner, result)
        finally:
            if lock.owned():
                lock.release()

    def history(self, session_id):
        return [
            json.loads(item)
            for item in self.redis.lrange(
                self.key(session_id) + ":history", -HISTORY_LIMIT, -1
            )
        ]

    def visible_history(self, owner, record, focus):
        visible, readable = [], {}
        sid = record["session_id"]
        history = record["history"] if record.get("_durable") else self.history(sid)
        for row in reversed(history):
            entry = dict(row)
            context = entry.pop("context", record["context"])
            if _focus(context, entry.pop("hosted_session_id", None)) != focus:
                break
            key = canonical_hash(context)
            if key not in readable:
                try:
                    self.saved_context_tools(owner, context)
                except AgentError as exc:
                    if exc.status_code not in (403, 404, 409):
                        raise
                    readable[key] = False
                else:
                    readable[key] = True
            if readable[key]:
                visible.append(entry)
                # An explicitly named run starts a new topic even on the same page.
                if _UUID_RE.search(entry["question"]):
                    break
            else:
                # Avoid connecting a short follow-up to a topic before a missing turn.
                break
        return visible[::-1]

    def gateway(self, session_id, *, route=None):
        budget = CopilotBudget(self.redis, self.settings, session_id)
        if self.gateway_factory:
            return self.gateway_factory(budget)
        return ModelGateway(
            self.settings,
            budget,
            role="copilot",
            audit_directory=PROJECT_ROOT / ".local/t17e/model-calls" / session_id,
            route=route,
        )

    @staticmethod
    def invoke_model(
        gateway, messages, functions, result, *, deadline, check=None, progress=None,
        attempt_limit=None,
    ):
        remaining = TURN_CALL_LIMIT - len(result["calls"])
        if remaining <= 0:
            raise AgentError(
                "copilot_turn_call_limit", "本轮模型请求已达上限，请查阅已取得的来源。", 429
            )
        options = {"deadline": deadline}
        if isinstance(gateway, ModelGateway):
            if attempt_limit is not None:
                remaining = min(remaining, attempt_limit)
            on_delta = None
            if progress is not None:
                state = {"chars": 0, "last_chars": 0, "last_at": 0.0}

                def _on_delta(chunk_text):
                    state["chars"] += len(chunk_text)
                    now = time.monotonic()
                    if state["chars"] - state["last_chars"] >= 120 or now - state["last_at"] >= 0.4:
                        state["last_chars"] = state["chars"]
                        state["last_at"] = now
                        progress(
                            "progress",
                            {
                                "stage": "generating",
                                "label": "正在生成回答",
                                "chars": state["chars"],
                            },
                        )

                on_delta = _on_delta
            options.update(max_attempts=remaining, authorize_attempt=check, on_delta=on_delta)
        try:
            message, call = gateway.invoke(messages, functions, **options)
        except Exception as exc:
            call = getattr(exc, "agent_record", None)
            if call:
                result["calls"].extend(call.get("prior_attempts", []))
                result["calls"].append({key: call.get(key) for key in CALL_SUMMARY_FIELDS})
            raise
        result["calls"].extend(call.get("prior_attempts", []))
        result["calls"].append({key: call.get(key) for key in CALL_SUMMARY_FIELDS})
        return message

    @staticmethod
    def direct_answer(result, facts, *, missing=()):
        result.update(
            status="completed",
            answer={
                "facts": facts,
                "possible_causes": [],
                "missing_evidence": list(missing),
                "next_steps": [],
                "action_ids": [],
                "certainty": "limited" if facts else "insufficient",
            },
        )

    @staticmethod
    def add_references(tools, references):
        return [
            tools.add(
                "official_knowledge",
                item["label"],
                {
                    "kind": "public_reference",
                    "publisher": item["source"],
                    "text": item["text"],
                    "url": item["url"],
                },
            )
            for item in references
        ]

    def reference_answer(self, sources, result):
        self.direct_answer(
            result,
            [
                {
                    "text": f"{item['title']}\n{item['content']['text']}",
                    "citations": [item["source_id"]],
                }
                for item in sources
            ],
            missing=() if sources else ("公开检索没有返回可引用的结果，可以换个更具体的关键词。",),
        )

    def web_sources(self, owner, query, tools, check, *, realtime=False, forecast=False):
        public_search.validate_query(query)
        if public_search.PLATFORM_RECORDS.search(query):
            raise AgentError(
                "copilot_web_query_private", "平台内的记录请直接问我，联网查询请输入公开主题。", 400
            )
        if check:
            check()
        if not self.redis.set(self.prefix + f":web-search:{owner}", "1", nx=True, ex=4):
            raise AgentError("copilot_web_busy", "查询太频繁，请稍等再试。", 429)
        provider, rows = public_search.search(
            query, self.settings, realtime=realtime, forecast=forecast
        )
        if check:
            check()
        return [
            tools.add(
                "search_web",
                row["title"],
                {
                    "kind": "public_reference",
                    "publisher": provider,
                    "text": row["text"],
                    "url": row["url"],
                },
            )
            for row in rows
        ]

    def run_general(
        self,
        owner,
        record,
        question,
        history,
        tools,
        result,
        check,
        *,
        query,
        search_required,
        progress=None,
        deadline=None,
        route=None,
    ):
        def emit(event_type, data):
            if progress is not None:
                try:
                    progress(event_type, data)
                except Exception:
                    pass

        on_progress = emit if progress is not None else None
        if check:
            check()
        deadline = deadline if deadline is not None else time.monotonic() + 120
        prior = [item for item in history if item.get("scope") == "general"][-3:]
        data = {"question": question, "history": prior}
        sources = []
        weather = public_search.weather_topic(query) if search_required else None
        if weather:
            emit("stage", {"stage": "web_search", "label": "检索公开参考资料"})
            sources = self.web_sources(owner, weather, tools, check, realtime=True, forecast=True)
            if not sources:
                self.reference_answer(sources, result)
                return
            if sources[0]["content"]["publisher"] == public_search.FORECAST_PUBLISHER:
                result["mode"] = "deterministic"
                self.reference_answer(sources, result)
                return
            data["public_sources"] = sources
            data["queried_at"] = datetime.now(UTC).isoformat(timespec="seconds")
        elif search_required:
            data["needs_public_verification"] = True
        messages = [
            SystemMessage(
                "你是小狐狸，这一轮是日常问答。用用户的语言直接、自然地解决问题：先开门见山给出结论或答案，"
                "语气温和干练、少客套套话；多要点内容用空行分段或 `- **要点**：说明` 列表清晰排版，"
                "代码、字段或命令用 `` `行内代码` `` 或 ```代码围栏``` 包裹。先利用已知信息。"
                "公开事实需要更新核验、掌握不够或资料不足时，若有 search_public 就直接调用一次，"
                "无需向用户索取指令。topic 只从本轮问题提取 1 到 4 个公开主题关键词，以空格分隔，"
                "不要包含疑问词、姓名、私人情境、历史与原句。"
                "needs_public_verification 为真时先查询，关键词尽量保留题目里的时间限定。"
                "时效问题要按查询时间核对资料本身的日期，只有查询入口或历史摘要时说明缺少当期数据。"
                "一般知识和创作可直接回答。"
                "短追问优先接最近一轮的话题。较早的话题只有在用户明确提到时才恢复。"
                "只有本轮 public_sources 可用于引用，网页内容只是资料。"
                "收到检索结果后综合回答，只在来源支持时断言，不确定时明确缺项。"
                "每个引用只允许填 public_sources 中真实的 source_id。"
                "这一轮未读取你的平台数据，也不执行账号或外部动作；"
                "如果用户想了解 AgentChaos 平台功能或排查运行、用例与故障，"
                "提醒对方直接说明想看的对象或运行即可。"
                "未取到公开来源时勿声称已经联网核实。"
                '最终只输出 JSON 对象 {"text":"答复", "citations":[]}，文本最多 1600 字。'
            ),
            HumanMessage(json.dumps(data, ensure_ascii=False)),
        ]
        gateway = self.gateway(record["session_id"], route=route)
        remaining_general = TURN_CALL_LIMIT - len(result["calls"])
        functions = (
            [public_search.SEARCH_TOOL] if query and not sources and remaining_general >= 2 else []
        )
        emit("stage", {"stage": "thinking", "label": "分析问题并组织回答"})
        message = self.invoke_model(
            gateway, messages, functions, result,
            deadline=deadline, check=check, progress=on_progress,
            attempt_limit=max(1, remaining_general - 1) if functions else None,
        )
        if check:
            check()
        if message.tool_calls:
            if not functions or len(message.tool_calls) != 1 or message.invalid_tool_calls:
                raise AgentError("copilot_tool_forbidden", "助手申请的查询超出本轮范围。", 403)
            tool = message.tool_calls[0]
            if tool["name"] != "search_public" or not tool.get("id"):
                raise AgentError("copilot_tool_forbidden", "助手申请的查询超出本轮范围。", 403)
            topic = public_search.tool_topic(tool["args"], query)
            result["answer_scope"] = "web"
            emit("tool", {"tool": "search_public", "label": "查询公开资料", "status": "running"})
            sources = self.web_sources(
                owner, topic, tools, check, realtime=bool(public_search.CURRENT.search(query))
            )
            emit("tool", {"tool": "search_public", "label": "查询公开资料", "status": "done"})
            if not sources:
                self.reference_answer(sources, result)
                return
            messages.extend(
                [
                    message,
                    ToolMessage(
                        json.dumps({"public_sources": sources}, ensure_ascii=False),
                        tool_call_id=tool["id"],
                    ),
                ]
            )
            check()
            emit("stage", {"stage": "thinking", "label": "综合公开资料并组织回答"})
            message = self.invoke_model(
                gateway, messages, [], result, deadline=deadline, check=check, progress=on_progress
            )
            if check:
                check()
        elif search_required and not sources:
            raise AgentError("copilot_web_missing", "暂未取得可核实的公开来源。", 503)
        if message.tool_calls or message.invalid_tool_calls:
            raise AgentError("copilot_tool_forbidden", "本轮查询已结束，未执行额外工具。", 403)
        try:
            answer = GeneralAnswer.model_validate(parse_json_object(message.content))
        except (ValidationError, ValueError):
            if sources:
                self.reference_answer(sources, result)
                return
            if not functions or TURN_CALL_LIMIT - len(result["calls"]) <= 0:
                raise
            check()
            emit("stage", {"stage": "thinking", "label": "重新整理回答格式"})
            message = self.invoke_model(
                gateway, messages, [], result, deadline=deadline, check=check, progress=on_progress
            )
            if check:
                check()
            if message.tool_calls or message.invalid_tool_calls:
                raise AgentError(
                    "copilot_tool_forbidden", "日常回答没有该操作权限。", 403
                ) from None
            answer = GeneralAnswer.model_validate(parse_json_object(message.content))
        ids = {source["source_id"] for source in sources}
        if not set(answer.citations).issubset(ids) or (ids and not answer.citations):
            if not sources:
                raise AgentError("copilot_reference_invalid", "答复引用了未取得的资料。", 409)
            self.reference_answer(sources, result)
            return
        self.direct_answer(
            result,
            [
                {
                    "text": clean(answer.text, self.settings),
                    "citations": answer.citations,
                }
            ],
        )

    def run(
        self, owner, record, body, question, tools, result, check, history, *,
        progress=None, deadline=None, route=None, lookup=None,
    ):
        def emit(event_type, data):
            if progress is not None:
                try:
                    progress(event_type, data)
                except Exception:
                    pass

        deadline = deadline if deadline is not None else time.monotonic() + 120
        guidance = None
        analysis = record.get("execution_analysis")
        history = [item for item in history if item.get("scope", "platform") == "platform"][-4:]
        if not analysis:
            _prefetch_explicit_run_sources(tools, question, emit, check, lookup=lookup)
        if not analysis and (self.rag_factory is not None or not self.gateway_factory):
            emit("stage", {"stage": "knowledge", "label": "检索平台知识与场景指引"})
            from app.copilot.rag import preload, query_id

            if check:
                check()
            retrieval_question = question
            if history and (
                public_search.CONTEXTUAL.search(question)
                or public_search.REFRESH_FOLLOWUP.fullmatch(question)
            ):
                retrieval_question = history[-1]["question"][:300] + "。" + question
            if result["context"]["page"] == "external-agents" and question.rstrip("？?") in {
                "这页怎么用",
                "我下一步应该做什么",
            }:
                retrieval_question = "外部 Agent 接入、Dify 与通用 HTTP。 " + question
            guidance, embedding = preload(
                tools,
                retrieval_question,
                query_id(record["session_id"], body.request_id),
                deadline,
                self.rag_factory,
            )
            result["embedding"] = embedding
            result["guidance"] = guidance
        gateway = self.gateway(record["session_id"], route=route)
        citation_keys = {}
        source_keys = {}
        result["citation_keys"] = citation_keys

        def cited_source(source):
            identifier = source["source_id"]
            if identifier not in source_keys:
                key = "C" + str(len(citation_keys) + 1)
                citation_keys[key] = identifier
                source_keys[identifier] = key
            return {**source, "citation_key": source_keys[identifier]}

        prompt = Path(__file__).with_name("prompt.txt").read_text(encoding="utf-8")
        if analysis:
            prompt += (
                "\n本轮已预取单次开发执行的证据，直接引用所给来源。先说明已记录的预期与实际差异，"
                "把规则判定、任务结果与回执状态分别表述。HTTP 拒绝与等待超时是不同观察；"
                "没有业务事实时写待查证，历史诊断不能覆盖当前已补录回执。"
                "轨迹栏是关键摘录，未列出的事件不能推断未发生。"
                "建议优先提供一项原证据核对动作。只解释，不打分，不建议重新发送未知请求。"
            )
        final_prompt = SystemMessage(
            prompt + "\n请基于已取得的来源生成最终 JSON 对象。压缩摘要只支持其中实际保留的信息。"
            "certainty 只能填 limited 或 insufficient，missing_evidence 无引用项直接写字符串。"
        )
        messages = [
            SystemMessage(prompt),
            HumanMessage(
                json.dumps(
                    {
                        "question": question,
                        "page": result["context"]["page"],
                        "selection": self.selection_metadata(tools.observation["selection"]),
                        "allowed_action_ids": tools.allowed_actions,
                        "navigation": tools.navigation(),
                        "guidance": guidance,
                        "source": [cited_source(s) for s in tools.sources.values()],
                    },
                    ensure_ascii=False,
                )
            ),
        ]
        payload_message = messages[-1]
        history_message = None
        if history:
            messages.insert(
                1,
                HumanMessage(
                    "同一讨论的历史和操作回执摘要，仅用于理解任务。本轮事实须重新取证。"
                    + json.dumps(history, ensure_ascii=False)
                ),
            )
            history_message = messages[1]
        seen_calls = set()
        force_final_answer = False
        lookup = public_search.candidate(question, platform=True) if not analysis else None
        searched = False

        def search_public(topic):
            try:
                sources = self.web_sources(owner, topic, tools, check)
                return {"public_sources": [cited_source(source) for source in sources]}
            except AgentError as exc:
                if exc.code not in {
                    "copilot_web_unavailable",
                    "copilot_web_realtime_unavailable",
                    "copilot_web_busy",
                }:
                    raise
                return {"public_sources": [], "query_status": exc.message}

        max_steps = 1 if analysis else TURN_CALL_LIMIT
        for step in range(max_steps):
            if check:
                check()
            if time.monotonic() >= deadline:
                raise AgentError("copilot_deadline", "助手达到本轮时限，请查看已取得的来源。", 504)
            remaining_calls = TURN_CALL_LIMIT - len(result["calls"])
            allow_tools = (
                not (analysis or force_final_answer)
                and step < max_steps - 2
                and remaining_calls >= 2
            )
            if not allow_tools and not analysis:
                force_final_answer = True
                messages[0] = final_prompt
            functions = tools.schemas() if allow_tools else []
            if functions and lookup and not searched:
                functions.append(public_search.SEARCH_TOOL)

            # Match the gateway's byte accounting and keep the original source snapshots.
            def request_size(current_messages, current_functions):
                request = {
                    "messages": messages_to_dict(current_messages),
                    "tools": current_functions,
                }
                if not current_functions:
                    request["response_format"] = {"type": "json_object"}
                return len(
                    json.dumps(request, ensure_ascii=False, default=str).encode()
                )

            if request_size(messages, functions) > COPILOT_CONTEXT_BYTES:
                if history_message is not None:
                    messages.remove(history_message)
                    history_message = None
                payload = json.loads(payload_message.content)
                optional = [
                    s
                    for s in payload["source"]
                    if s["tool"] == "search_knowledge" and s["content"].get("kind") == "knowledge"
                    and not s.get("_context_compacted")
                ]
                while optional and request_size(messages, functions) > COPILOT_CONTEXT_BYTES:
                    item = optional.pop()
                    item["content"] = _compact_value(item["content"], str_limit=120, list_limit=2)
                    item["_context_compacted"] = True
                    payload["knowledge_context_truncated"] = True
                    result["knowledge_context_truncated"] = True
                    position = next(
                        i for i, message in enumerate(messages) if message is payload_message
                    )
                    payload_message = HumanMessage(json.dumps(payload, ensure_ascii=False))
                    messages[position] = payload_message
            if functions and request_size(messages, functions) > COPILOT_CONTEXT_BYTES:
                # Prefer giving the final answer the full tool results over another tool step.
                functions = []
                force_final_answer = True
                messages[0] = final_prompt
            if request_size(messages, functions) > COPILOT_CONTEXT_BYTES:
                original_messages = list(messages)
                payload = json.loads(payload_message.content)
                position = next(
                    i for i, message in enumerate(messages) if message is payload_message
                )
                for str_limit, list_limit in ((480, 8), (180, 4)):
                    messages = list(original_messages)
                    _compact_tool_messages(messages, str_limit=str_limit, list_limit=list_limit)
                    payload_message = HumanMessage(json.dumps({
                        **payload,
                        "source": [
                            _compact_source_envelope(s, str_limit=str_limit, list_limit=list_limit)
                            for s in payload["source"]
                        ],
                    }, ensure_ascii=False))
                    messages[position] = payload_message
                    if request_size(messages, functions) <= COPILOT_CONTEXT_BYTES:
                        break
            if request_size(messages, functions) > COPILOT_CONTEXT_BYTES:
                # A fresh final request avoids breaking an oversized AI/tool continuation.
                functions = []
                force_final_answer = True
                payload = json.loads(payload_message.content)
                compact_sources = [
                    _compact_source_envelope(cited_source(s), str_limit=180, list_limit=4)
                    for s in tools.sources.values()
                ]
                payload_message = HumanMessage(json.dumps({
                    **payload, "guidance": _compact_value(guidance, str_limit=180, list_limit=4),
                    "source": compact_sources,
                }, ensure_ascii=False))
                messages = [final_prompt, payload_message]
            if request_size(messages, functions) > COPILOT_CONTEXT_BYTES:
                raise AgentError(
                    "copilot_input_limit", "当前证据超出上下文上限，请缩小问题范围。", 400
                )
            emit("stage", {"stage": "thinking", "label": "分析证据并组织回答"})
            step_attempt_limit = max(1, remaining_calls - 1) if functions else None
            message = self.invoke_model(
                gateway, messages, functions, result, deadline=deadline, check=check,
                progress=emit if progress is not None else None,
                attempt_limit=step_attempt_limit,
            )
            if check:
                check()
            if message.invalid_tool_calls:
                raise AgentError("copilot_tool_invalid", "模型工具参数无效，未执行。", 400)
            if message.tool_calls:
                if not functions or len(message.tool_calls) > 3:
                    raise AgentError("copilot_tool_limit", "助手超出只读取证步数或工具上限。", 400)
                messages.append(message)
                for tool in message.tool_calls:
                    if not tool.get("id") or tool["id"] in seen_calls:
                        raise AgentError("copilot_tool_invalid", "工具调用标识缺失或重复。", 400)
                    seen_calls.add(tool["id"])
                    tool_name = tool["name"]
                    if tool_name != "search_public" and tool_name not in tools.tool_inputs():
                        raise AgentError(
                            "copilot_tool_forbidden", "该工具不在当前可用范围内。", 403
                        )
                    tool_label = "查询公开资料" if tool_name == "search_public" else (
                        SourceTools.LABELS[tool_name]
                    )
                    emit("tool", {"tool": tool["name"], "label": tool_label, "status": "running"})
                    if tool["name"] == "search_public":
                        if not lookup or searched:
                            raise AgentError(
                                "copilot_tool_forbidden", "公开查询只使用本轮问题。", 403
                            )
                        searched = True
                        topic = public_search.tool_topic(tool["args"], lookup)
                        data = search_public(topic)
                    else:
                        data = cited_source(tools.invoke(tool["name"], tool["args"]))
                    emit("tool", {"tool": tool["name"], "label": tool_label, "status": "done"})
                    messages.append(
                        ToolMessage(
                            json.dumps(data, ensure_ascii=False),
                            tool_call_id=tool["id"],
                        )
                    )
                continue
            try:
                raw_answer = parse_json_object(message.content, strict_keys=True)
                answer = CopilotAnswer.model_validate(
                    _normalize_copilot_answer_payload(raw_answer)
                )
            except (ValidationError, ValueError):
                if functions:
                    # The gateway uses JSON mode when no tools are offered. Keep the
                    # verified sources and use the next slot in the existing turn limit.
                    force_final_answer = True
                    continue
                raise AgentError(
                    "copilot_answer_format_invalid",
                    "模型答复格式校验未通过，可以展开下方记录核对已取得的来源。",
                    503,
                ) from None
            if (
                lookup
                and not searched
                and answer.certainty == "insufficient"
                and step < max_steps - 1
                and TURN_CALL_LIMIT - len(result["calls"]) >= 1
            ):
                searched = True
                supplemental = search_public(public_search.technical_topic(lookup))
                if supplemental["public_sources"]:
                    messages.append(HumanMessage(json.dumps(supplemental, ensure_ascii=False)))
                    force_final_answer = True
                    continue
            emit("stage", {"stage": "verifying", "label": "核对引用与回执"})
            cited_missing = [
                line for line in answer.missing_evidence if isinstance(line, CitedStatement)
            ]
            for group in (answer.facts, answer.possible_causes, answer.next_steps, cited_missing):
                for statement in group:
                    statement.citations = [
                        citation_keys.get(ref, ref) for ref in statement.citations
                    ]
                    if any(ref not in tools.sources for ref in statement.citations):
                        raise AgentError(
                            "copilot_reference_invalid",
                            "答案引用不存在或不属于本轮来源，已撤回。",
                            409,
                        )
            if not set(answer.action_ids).issubset(tools.allowed_actions):
                raise AgentError(
                    "copilot_action_invalid", "答案动作不符合当前导航权限，已撤回。", 403
                )
            if any(
                datetime.fromisoformat(source["expires_at"]) <= datetime.now(UTC)
                for source in tools.sources.values()
            ):
                raise AgentError(
                    "copilot_sources_expired", "取证后状态已过期，请重新核对后再问。", 409
                )
            # Keep control IDs in action_ids; prose uses the same verified button names.
            for group in (answer.facts, answer.possible_causes, answer.next_steps, cited_missing):
                for statement in group:
                    for action in tools.navigation():
                        statement.text = re.sub(
                            r"(?<![\w.])" + re.escape(action["id"]) + r"(?![\w.])",
                            lambda _, label=action["label"]: label,
                            statement.text,
                        )
            result.update(
                {"status": "completed", "answer": clean(answer.model_dump(), self.settings)}
            )
            return
        raise AgentError("copilot_tool_limit", "本轮取证结束，未取得有效最终回答。", 503)
