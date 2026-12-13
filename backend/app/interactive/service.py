"""User-owned, version-bound sessions over the existing runtime and booking tools."""

import json
from collections import OrderedDict
from contextlib import nullcontext
from datetime import UTC, datetime
from threading import RLock
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.gateway import ModelGateway
from app.agents.runtime import AgentRuntime
from app.agents.versions import canonical_hash
from app.core.config import PROJECT_ROOT
from app.core.deployment import source_fingerprint
from app.core.model_access import denied_call, guard_model_call
from app.core.model_routing import dev_ledger_key
from app.core.model_sources import (
    model_options,
    normalize_saved_route,
    resolve_model_route,
    route_request_from_saved,
    verify_continuation_route,
)
from app.db.fixtures import initialize_fixture
from app.interactive.budget import (
    AUTHORIZATION,
    LOCAL_AUTHORIZATION,
    InteractionBudget,
    limits,
)
from app.models import Booking, BookingDraft, TargetVersion
from app.services.booking import utc_now

PREFIX = "ac:t17d:session"


def _local_budget_history(session_id):
    return [
        f"ac:t17d:budget:{AUTHORIZATION}:agent:session:{session_id}",
        f"ac:local:interactive:budget:{LOCAL_AUTHORIZATION}:agent:session:{session_id}",
        f"{dev_ledger_key('agent')}:session:{session_id}",
    ]


class InteractionService:
    def __init__(self, engine, redis, settings, *, gateway_factory=None, clock=utc_now):
        self.engine, self.redis, self.settings = engine, redis, settings
        self.gateway_factory, self.clock = gateway_factory, clock
        with engine.connect() as connection:
            server, database = connection.execute(text("SELECT @@server_uuid, DATABASE()")).one()
        self.binding = canonical_hash([server, database, "interactive-booking-v1"])
        self.prefix = PREFIX + ":" + self.binding[:24]
        self._runtimes = OrderedDict()
        self._source = source_fingerprint()
        self._runtime_lock = RLock()

    def runtime(self, session_id):
        # Reuse compiled graphs, but never carry them across changed source/Prompt/lock bytes.
        with self._runtime_lock:
            current = source_fingerprint()
            if current != self._source:
                self._runtimes.clear()
                self._source = current
            key = str(session_id)
            if key not in self._runtimes:
                maximum = 4 if self.settings.cloud_deployment_id else 64
                while len(self._runtimes) >= maximum:
                    self._runtimes.popitem(last=False)
                self._runtimes[key] = self._runtime(key)
            runtime = self._runtimes[key]
            self._runtimes.move_to_end(key)
            if runtime.version_id is None:
                with Session(self.engine) as session:
                    runtime.version_id = session.scalar(
                        select(TargetVersion.id)
                        .where(TargetVersion.config_hash == runtime.manifest["config_hash"])
                        .order_by(TargetVersion.id.desc())
                    )
            return runtime

    def _runtime(self, session_id):
        budget = InteractionBudget(self.redis, self.settings, session_id)
        gateway = (
            self.gateway_factory(str(session_id))
            if self.gateway_factory
            else ModelGateway(
                self.settings,
                budget,
                audit_directory=PROJECT_ROOT / ".local/t17d/model-calls" / str(session_id),
                authorize_call=lambda: self.authorize_session_call(session_id),
            )
        )
        return AgentRuntime(
            self.engine,
            self.redis,
            self.settings,
            prefix=self.prefix,
            gateway=gateway,
            budget=budget,
            clock=self.clock,
        )

    def authorize_session_call(self, session_id):
        raw = self.redis.get(f"{self.prefix}:{session_id}")
        if not raw:
            raise AgentError("session_not_found", "当前身份下找不到该会话。", 404)
        guard_model_call(self.engine, json.loads(raw)["owner_id"])

    def access(self, user_id=None):
        runtime = self.runtime("access")
        denied = None
        if user_id is not None and self.gateway_factory is None:
            with Session(self.engine) as db:
                denied = denied_call(db, user_id)
        budget = InteractionBudget(self.redis, self.settings, "access")
        available = not denied and budget.available()
        budget_limits = limits(self.settings)
        reason = (
            denied[1]
            if denied
            else "当前源码尚未登记，不可创建会话。"
            if runtime.version_id is None
            else "真实调用需匹配交互授权、密钥和持久账本；读历史不调用模型。"
            if not available and not self.gateway_factory
            else "按需调用，无累计次数与金额上限；单次限制与逐次记账保留。"
            if budget_limits["local_unlimited"]
            else "请求仍按会话/总预算逐次预留。"
        )
        platform_available = bool(runtime.version_id and (available or self.gateway_factory))
        return {
            "version_id": runtime.version_id,
            "environment_id": self.binding[:12],
            "config_hash": runtime.manifest["config_hash"],
            "model_actions_available": bool(available or self.gateway_factory),
            "mode": "offline_control" if self.gateway_factory else "real_provider",
            "reason": reason,
            "limits": budget_limits,
            "model_options": model_options(
                self.engine,
                self.settings,
                user_id,
                role="agent",
                platform_available=platform_available,
                platform_reason="" if platform_available else reason,
            ),
        }

    def create(self, user_id, body):
        session_id = str(
            uuid5(
                NAMESPACE_URL,
                f"agentchaos:interactive:{self.binding}:{user_id}:{body['request_id']}",
            )
        )
        runtime = self.runtime(session_id)
        if runtime.version_id != body["version_id"]:
            raise AgentError(
                "interactive_version_mismatch", "所选版本与当前源码不匹配，请重新读取环境。", 409
            )
        creation_body = {
            k: v
            for k, v in body.items()
            if k != "request_id"
            and not (
                k == "model_route"
                and (v is None or (isinstance(v, dict) and v.get("source") == "platform"))
            )
        }
        creation_hash = canonical_hash(creation_body)
        scope = "test:interactive:" + UUID(session_id).hex
        lock = self.redis.lock(f"{self.prefix}:create:{session_id}", timeout=30, blocking_timeout=0)
        if not lock.acquire(blocking=False):
            raise AgentError("session_busy", "原创建请求正在处理，请按相同标识重试。", 409)
        try:
            key = runtime._key(session_id)
            if existing_raw := self.redis.get(key):
                existing = json.loads(existing_raw)
                if existing.get("creation_hash") and existing["creation_hash"] != creation_hash:
                    raise AgentError("session_request_conflict", "原创建标识内容不一致。", 409)
                return self.view(user_id, session_id)
            resolved_route = resolve_model_route(
                self.engine, self.settings, user_id, body.get("model_route"), role="agent"
            )
            with Session(self.engine) as session, session.begin():
                initialize_fixture(session, scope)
            runtime.create(user_id, scope_id=scope, session_id=session_id)
            meta = runtime._metadata(user_id, session_id)
            meta["creation_hash"] = creation_hash
            meta["model_route"] = resolved_route.continuation_record()
            self.redis.set(key, json.dumps(meta, ensure_ascii=False), xx=True, keepttl=True)
            return self.view(user_id, session_id)
        finally:
            if lock.owned():
                lock.release()

    def capture_clock(self, user_id, session_id):
        runtime = self.runtime(session_id)
        return runtime._metadata(user_id, session_id, read_previous_version=True)["reference_clock"]

    def view(self, user_id, session_id):
        runtime = self.runtime(session_id)
        metadata, state, snapshot = runtime.snapshot(
            user_id, session_id, read_previous_version=True
        )
        result = runtime.view_from_snapshot(metadata, state, snapshot)
        # Detect a concurrent turn without deserializing the entire conversation a second time.
        current = runtime._metadata(user_id, session_id, read_previous_version=True)
        result.update(
            {
                "kind": "booking_agent",
                "read_only": metadata["config_hash"] != runtime.manifest["config_hash"],
                "created_at": metadata["created_at"],
                "environment_id": self.binding[:12],
                "scope_id": metadata["scope_id"],
                "observed_at": datetime.now(UTC).isoformat(),
                "processing": bool(self.redis.exists(runtime._key(session_id) + ":lock"))
                or bool(self.redis.exists(runtime._key(session_id) + ":operation"))
                or result["revision"] != current["revision"],
                "mode": "offline_control" if self.gateway_factory else "real_provider",
                "model_route": normalize_saved_route(
                    metadata.get("model_route"), self.settings, "agent"
                ),
                "tool_chain_route": (
                    normalize_saved_route(metadata["tool_chain_route"], self.settings, "agent")
                    if metadata.get("tool_chain_route")
                    else None
                ),
                "personal_calls": sum(
                    1
                    for item in state.get("audit", [])
                    if item.get("type") == "model" and item.get("model_source") == "personal"
                ),
                "usage": InteractionBudget(self.redis, self.settings, session_id).snapshot(),
                "pending_request": (
                    self.redis.get(runtime._key(session_id) + ":pending") or b""
                ).decode()
                or None,
            }
        )
        result["usage_available"] = True
        if result["read_only"]:
            # Source changes do not migrate a session to today's authorized ledger.
            rows = [self.redis.hgetall(key) for key in _local_budget_history(session_id)]
            if self.settings.cloud_deployment_id:
                rows.append(
                    self.redis.hgetall(
                        InteractionBudget(self.redis, self.settings, session_id).session_key
                    )
                )
            result["usage"] = {}
            result["usage_available"] = any(rows)
            for row in rows:
                for key, value in row.items():
                    name = key.decode() if isinstance(key, bytes) else key
                    result["usage"][name] = result["usage"].get(name, 0) + int(value)
        # A fresh scoped SQL observation is distinct from checkpoint/model statements.
        try:
            with Session(self.engine) as session:
                bookings = list(
                    session.scalars(
                        select(Booking)
                        .where(
                            Booking.scope_id == metadata["scope_id"],
                            Booking.actor_key == metadata["actor_key"],
                        )
                        .order_by(Booking.id)
                    )
                )
                drafts = list(
                    session.scalars(
                        select(BookingDraft)
                        .where(
                            BookingDraft.scope_id == metadata["scope_id"],
                            BookingDraft.actor_key == metadata["actor_key"],
                            BookingDraft.session_id == str(session_id),
                        )
                        .order_by(BookingDraft.id)
                    )
                )
                result["sql_observation"] = {
                    "available": True,
                    "observed_at": datetime.now(UTC).isoformat(),
                    "booking_count": sum(b.status == "confirmed" for b in bookings),
                    "booking_record_count": len(bookings),
                    "bookings": [
                        {
                            "booking_id": b.booking_uuid,
                            "request_key": b.idempotency_key,
                            "status": b.status,
                            "attendees": b.attendees,
                            "start_at": b.start_at.isoformat(),
                            "end_at": b.end_at.isoformat(),
                        }
                        for b in bookings
                    ],
                    "drafts": [
                        {
                            "draft_id": d.draft_uuid,
                            "status": d.status,
                            "attendees": d.attendees,
                            "expires_at": d.expires_at.isoformat(),
                        }
                        for d in drafts
                    ],
                }
        except Exception:
            result["sql_observation"] = {
                "available": False,
                "booking_count": None,
                "observed_at": datetime.now(UTC).isoformat(),
            }
        unknown = state.get("unknown_submission")
        if unknown and unknown.get("request_key"):
            try:
                result["request_lookup"] = runtime.booking.lookup_booking_by_request(
                    runtime.registry.context(state), UUID(unknown["request_key"])
                ).model_dump(mode="json")
            except Exception:
                result["request_lookup"] = {"status": "unknown", "commit_state": "unknown"}
        return result

    def upgrade(self, user_id, session_id, body):
        """Explicit compatibility adoption keeps old checkpoints and owned bookings."""
        runtime = self.runtime(session_id)
        key = runtime._key(session_id)
        lock = self.redis.lock(key + ":operation", timeout=60, blocking_timeout=0)
        if not lock.acquire(blocking=False):
            raise AgentError("session_busy", "当前会话有请求在处理，请先查回执。")
        try:
            metadata, state, snapshot = runtime.snapshot(
                user_id, session_id, read_previous_version=True
            )
            if metadata["config_hash"] == runtime.manifest["config_hash"]:
                return self.view(user_id, session_id)
            if runtime.version_id is None:
                raise AgentError("agent_version_not_registered", "当前源码版本尚未登记。", 503)
            if metadata["revision"] != body["expected_revision"]:
                raise AgentError("session_revision_conflict", "会话已变化，请重新读取。")
            current_budget = InteractionBudget(self.redis, self.settings, session_id)
            if any(
                key != current_budget.session_key and self.redis.exists(key)
                for key in _local_budget_history(session_id)
            ):
                raise AgentError(
                    "session_budget_binding_changed",
                    "原会话使用不同预算授权，升级不能转移额度。请保留原记录并新建会话。",
                    409,
                )
            if (
                self.redis.exists(key + ":lock")
                or self.redis.exists(key + ":pending")
                or state.get("unknown_submission")
                or (snapshot.next and not snapshot.interrupts)
            ):
                raise AgentError("session_busy", "原请求或失败节点尚未查清，不能升级会话。")
            # Ownership is checked above. Scope, actor, clock, history and usage are
            # retained; previous metadata/checkpoint remain available for auditing.
            original = {"metadata": metadata, "checkpoint": snapshot.config}
            self.redis.set(key + ":upgrade:" + body["request_id"], json.dumps(original), nx=True)
            runtime.booking.revoke_pending_drafts(runtime.registry.context(state))
            updates = {
                "version_id": runtime.version_id,
                "pending_draft": None,
                "grant": None,
                "confirmation_state": "idle",
                "confirmation_revision": state.get("confirmation_revision", 0) + 1,
                "candidate_rooms": [],
                "last_error": None,
            }
            if snapshot.values:
                runtime.graph.update_state(
                    runtime._config(session_id), {**state, **updates}, as_node="model"
                )
            updated = {
                **metadata,
                "config_hash": runtime.manifest["config_hash"],
                "version_id": runtime.version_id,
                "revision": metadata["revision"] + 1,
                "last_error": None,
            }
            self.redis.set(key, json.dumps(updated, ensure_ascii=False))
        finally:
            if lock.owned():
                lock.release()
        return self.view(user_id, session_id)

    def records(self, user_id, query="", cursor=0):
        """Incremental discovery of existing metadata, confined to this database and owner.

        SCAN is deliberately incremental: next_cursor means the search is not complete.
        Neither browsing nor a source upgrade rewrites checkpoints or sends a model request.
        """
        items = []
        pattern = self.prefix + ":????????-????-????-????-????????????"
        query = query.strip().casefold()
        for _ in range(4):
            cursor, keys = self.redis.scan(cursor=cursor, match=pattern, count=5000)
            for key in keys:
                raw = self.redis.get(key)
                if not raw:
                    continue
                metadata = json.loads(raw)
                if metadata.get("owner_id") != user_id or metadata.get("deleted_at"):
                    continue
                session_id = str(UUID(metadata["session_id"]))
                if key.decode() != f"{self.prefix}:{session_id}":
                    continue
                runtime = self.runtime(session_id)
                try:
                    _, state, _ = runtime.snapshot(user_id, session_id, read_previous_version=True)
                    title = state.get("last_user_text") or "未发送消息的会话"
                    fields = state.get("fields", {})
                    searchable = json.dumps(
                        [session_id, metadata["created_at"], title, fields], ensure_ascii=False
                    ).casefold()
                    if query and query not in searchable:
                        continue
                    observation = self.view(user_id, session_id)
                except AgentError as exc:
                    if exc.status_code != 404:
                        raise
                    continue
                items.append(
                    {
                        "session_id": session_id,
                        "title": title[:160],
                        "created_at": metadata["created_at"],
                        "version_id": metadata["version_id"],
                        "revision": metadata["revision"],
                        "status": observation["status"],
                        "processing": observation["processing"],
                        "read_only": observation["read_only"],
                        "booking_count": observation["sql_observation"]["booking_count"],
                        "sql_available": observation["sql_observation"]["available"],
                        "fields": {k: v.get("value") for k, v in fields.items()},
                    }
                )
            if not cursor:
                break
        return {
            "items": sorted(items, key=lambda item: item["created_at"], reverse=True),
            "next_cursor": str(cursor) if cursor else None,
            "observed_at": datetime.now(UTC).isoformat(),
        }

    def delete(self, user_id, session_id):
        runtime = self.runtime(session_id)
        key = runtime._key(session_id)
        # Same lock used by messages and upgrades. A lost DELETE receipt can be retried.
        busy = AgentError("session_busy", "请先查清当前操作的回执，再删除会话。", 409)
        runtime._metadata(user_id, session_id, read_previous_version=True, include_deleted=True)
        lock = self.redis.lock(key + ":operation", timeout=30, blocking_timeout=0)
        if not lock.acquire(blocking=False):
            raise busy
        try:
            meta = runtime._metadata(
                user_id, session_id, read_previous_version=True, include_deleted=True
            )
            if not meta.get("deleted_at"):
                if self.redis.exists(key + ":lock", key + ":pending"):
                    raise busy
                meta["deleted_at"] = datetime.now(UTC).isoformat()
                self.redis.set(key, json.dumps(meta, ensure_ascii=False), xx=True, keepttl=True)
            return {"deleted": True, "session_id": session_id}
        finally:
            if lock.owned():
                lock.release()

    def act(self, user_id, session_id, body, kind):
        runtime = self.runtime(session_id)
        runtime._metadata(
            user_id, session_id
        )  # Deny other owners before checking paid capabilities.
        key = runtime._key(session_id)
        request_id = str(body["request_id"])
        receipt_key = key + ":receipt:" + request_id
        fingerprint_body = {
            k: v
            for k, v in body.items()
            if not (
                k == "model_route"
                and (v is None or (isinstance(v, dict) and v.get("source") == "platform"))
            )
        }
        fingerprint = canonical_hash({"kind": kind, **fingerprint_body})
        lock = self.redis.lock(key + ":operation", timeout=300, blocking_timeout=0)
        if not lock.acquire(blocking=False):
            raise AgentError("session_busy", "该会话仍有请求在处理，请先读取原回执。", 409)
        try:
            metadata = runtime._metadata(user_id, session_id)
            old = self.redis.get(receipt_key)
            old = json.loads(old) if old else None
            if old and old["payload_hash"] != fingerprint:
                raise AgentError("action_id_conflict", "原请求标识不能绑定不同输入。", 409)
            if old:
                receipt = self.receipt(user_id, session_id, request_id)
                if receipt["status"] == "completed":
                    lock.release()
                    return self.view(user_id, session_id)
                if receipt["status"] == "failed":
                    error = receipt["error"]
                    raise AgentError(error["code"], error["message"], error["status_code"])
                raise AgentError(
                    "interactive_receipt_unknown", "原请求尚未有确定回执，不重新调用模型。", 409
                )
            pending = self.redis.get(key + ":pending")
            if pending:
                pending = pending.decode() if isinstance(pending, bytes) else pending
                previous = self.receipt(user_id, session_id, pending)
                if previous["status"] not in ("completed", "failed"):
                    raise AgentError(
                        "interactive_receipt_unknown",
                        "存在未决请求，请先查证原回执，不插入新输入。",
                        409,
                    )
            requested_route = body.get("model_route")
            _, _, action_snapshot = runtime.snapshot(user_id, session_id)
            if kind in ("resume", "retry") or action_snapshot.interrupts:
                expected_req, expected_gen, expected_base = verify_continuation_route(
                    metadata.get("tool_chain_route") or metadata.get("model_route"),
                    requested_route,
                )
                resolved_route = resolve_model_route(
                    self.engine,
                    self.settings,
                    user_id,
                    expected_req,
                    role="agent",
                    expected_generation=expected_gen,
                    expected_base_url=expected_base,
                )
            else:
                if requested_route is None:
                    inherited_req, _, _ = route_request_from_saved(metadata.get("model_route"))
                    resolved_route = resolve_model_route(
                        self.engine, self.settings, user_id, inherited_req, role="agent"
                    )
                else:
                    resolved_route = resolve_model_route(
                        self.engine, self.settings, user_id, requested_route, role="agent"
                    )
            if not self.gateway_factory:
                guard_model_call(self.engine, user_id)
                if resolved_route.source == "platform" and not self.access(user_id)[
                    "model_actions_available"
                ]:
                    raise AgentError(
                        "interactive_not_authorized",
                        "当前交互调用条件不具备，原会话仍可读取。",
                        403,
                    )
            receipt = {
                "request_id": request_id,
                "kind": kind,
                "payload_hash": fingerprint,
                "expected_revision": body["expected_revision"],
                "model_route": resolved_route.public_summary(),
                "status": "processing",
                "accepted_at": datetime.now(UTC).isoformat(),
            }
            with self.redis.pipeline() as pipe:
                pipe.set(receipt_key, json.dumps(receipt))
                pipe.set(key + ":pending", request_id)
                pipe.execute()
            route_ctx = (
                runtime.gateway.use_route(resolved_route)
                if hasattr(runtime.gateway, "use_route")
                else nullcontext()
            )
            try:
                with route_ctx:
                    runtime.act(
                        user_id, session_id, body, kind=kind,
                        bound_model_route=resolved_route.continuation_record(),
                    )
                receipt["status"] = "completed"
            except AgentError as exc:
                receipt.update(
                    status="failed",
                    error={
                        "code": exc.code,
                        "message": exc.message,
                        "status_code": exc.status_code,
                    },
                )
                raise
            finally:
                self.redis.set(receipt_key, json.dumps(receipt))
                if receipt["status"] in ("completed", "failed"):
                    self.clear_pending(key, request_id)
        finally:
            if lock.owned():
                lock.release()
        return self.view(user_id, session_id)

    def history(self, user_id, session_id, cursor, limit):
        return self.runtime(session_id).history(
            user_id, session_id, cursor, limit, read_previous_version=True
        )

    def clear_pending(self, key, request_id):
        self.redis.eval(
            "if redis.call('GET',KEYS[1])==ARGV[1] then "
            "return redis.call('DEL',KEYS[1]) end return 0",
            1,
            key + ":pending",
            request_id,
        )

    def receipt(self, user_id, session_id, request_id):
        runtime = self.runtime(session_id)
        runtime._metadata(user_id, session_id, read_previous_version=True)
        key = runtime._key(session_id)
        raw = self.redis.get(key + ":receipt:" + str(request_id))
        receipt = (
            json.loads(raw) if raw else {"request_id": str(request_id), "status": "not_registered"}
        )
        cached = self.redis.get(key + ":action:" + str(request_id))
        if cached:
            cached = json.loads(cached)
            receipt["status"] = "failed" if cached.get("error") else "completed"
            if cached.get("error"):
                receipt["error"] = cached["error"]
        receipt["model_route"] = normalize_saved_route(
            receipt.get("model_route"), self.settings, "agent"
        )
        receipt["observed_at"] = datetime.now(UTC).isoformat()
        return receipt

    def trace(self, user_id, session_id, cursor, limit):
        _, state, _ = self.runtime(session_id).snapshot(
            user_id, session_id, read_previous_version=True
        )
        items = state.get("audit", [])
        return {
            "items": items[cursor : cursor + limit],
            "total": len(items),
            "next_cursor": cursor + limit if cursor + limit < len(items) else None,
        }
