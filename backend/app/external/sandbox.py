"""Owner-bound turn receipts for interactive external tests."""

import json
from time import time

from redis import Redis
from redis.exceptions import RedisError, WatchError

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.external.self_service import RATE
from app.external.transport import call_diagnostic

TTL = 8 * 3600
MAX_TURNS = 12
PENDING_SECONDS = 65


def sandbox_turn(settings, owner, service, request_id, session_id, revision, digest, send):
    if session_id is None:
        if revision != 0:
            raise AgentError("external_sandbox_session_missing", "请重新开启试聊会话。", 409)
        session_id = request_id
    scope = canonical_hash([settings.mysql_database, settings.cloud_deployment_id, owner])[:20]
    prefix = f"{settings.executor_namespace}:external-sandbox"
    session_key = f"{prefix}:{scope}:session:{session_id}"
    request_key = f"{prefix}:{scope}:request:{request_id}"
    request_hash = canonical_hash([service, session_id, revision, digest])
    receipt = {"status": "pending", "session_id": session_id, "request_id": request_id}
    try:
        with Redis.from_url(
            settings.redis_url, socket_timeout=2, socket_connect_timeout=2
        ) as redis:
            with redis.pipeline() as pipe:
                try:
                    pipe.watch(request_key, session_key)
                    if old := pipe.get(request_key):
                        stored = json.loads(old)
                        if stored["hash"] != request_hash:
                            raise AgentError(
                                "external_request_conflict", "该请求标识已用于其他试聊内容。", 409
                            )
                        saved = stored["receipt"]
                        if (
                            saved["status"] == "pending"
                            and time() - stored["at"] >= PENDING_SECONDS
                        ):
                            return {**saved, "status": "unknown"}
                        return saved
                    raw = pipe.get(session_key)
                    state = json.loads(raw) if raw else None
                    if state is None:
                        if revision or session_id != request_id:
                            raise AgentError(
                                "external_sandbox_session_missing",
                                "试聊会话已失效，请开启新会话。",
                                409,
                            )
                        state = {
                            "service": service, "revision": 0, "conversation": None, "history": []
                        }
                    if (
                        state["service"] != service or state["revision"] != revision
                        or state.get("pending") or revision >= MAX_TURNS
                    ):
                        raise AgentError(
                            "external_sandbox_turn_conflict",
                            "试聊会话状态已变化，请查证原请求或开启新会话。",
                            409,
                        )
                    if redis.eval(RATE, 2, f"{prefix}:{scope}:rate", f"{prefix}:rate", 12, 64) != 1:
                        raise AgentError("external_sandbox_rate", "试聊过于频繁，请稍后再试。", 429)
                    state["pending"] = request_id
                    record = {"hash": request_hash, "at": time(), "receipt": receipt}
                    pipe.multi()
                    pipe.set(request_key, json.dumps(record), ex=TTL)
                    pipe.set(session_key, json.dumps(state), ex=TTL)
                    pipe.execute()
                except WatchError:
                    raise AgentError(
                        "external_sandbox_busy", "正在登记试聊请求，请用原请求查证。", 409
                    ) from None

            try:
                response, history = send(session_id, state["conversation"], state["history"])
            except AgentError as exc:
                receipt.update(status="unknown", diagnostic=call_diagnostic(exc, request_id))
            else:
                receipt.update(status="received", **response)
                state.update(
                    conversation=response["conversation_id"],
                    revision=revision + 1,
                    history=history,
                    pending=None,
                )
            with redis.pipeline(transaction=True) as pipe:
                pipe.set(request_key, json.dumps(record, ensure_ascii=False), ex=TTL)
                pipe.set(session_key, json.dumps(state, ensure_ascii=False), ex=TTL)
                pipe.execute()
            return receipt
    except RedisError:
        raise AgentError(
            "external_sandbox_unavailable", "暂时无法保存或查证试聊回执，请保留原请求。", 503
        ) from None
