"""Durable send-once turns shared by interactive chat and the Workbench."""

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.core.model_access import require_model_call
from app.hosted import provider
from app.hosted.schemas import MAX_TOKENS, MAX_TURNS
from app.hosted.service import (
    actor,
    checked_connection,
    clean_text,
    connection,
    owned_version,
    validate_version,
)
from app.models import HostedConversation, User

RECEIPT_WINDOW = 60


def owned_conversation(db, owner, identifier, *, batch=False, lock=False):
    query = select(HostedConversation).where(
        HostedConversation.id == identifier,
        HostedConversation.owner_id == owner,
        HostedConversation.batch == batch,
    )
    return db.scalar(query.with_for_update() if lock else query)


def receipt_view(turn):
    clean = {k: v for k, v in turn.items() if k not in {"input_hash", "pending_until", "reserved"}}
    if turn["status"] == "pending" and datetime.fromisoformat(
        turn["pending_until"]
    ) <= datetime.now(UTC):
        clean.update(status="unknown", code="hosted_receipt_unknown")
    return clean


def conversation_view(row):
    return {
        "id": row.id,
        "version_id": row.target_version_id,
        "turns": [receipt_view(turn) for turn in row.turns_json],
        "created_at": row.created_at.isoformat(),
    }


class HostedConversations:
    def __init__(self, engine, settings):
        self.engine, self.settings = engine, settings

    def history(self, owner):
        with Session(self.engine) as db:
            actor(db, owner)
            rows = db.scalars(
                select(HostedConversation)
                .where(
                    HostedConversation.owner_id == owner,
                    HostedConversation.batch.is_(False),
                )
                .order_by(HostedConversation.created_at.desc(), HostedConversation.id.desc())
                .limit(50)
            )
            return [
                {
                    "id": row.id,
                    "version_id": row.target_version_id,
                    "created_at": row.created_at.isoformat(),
                    "title": row.turns_json[0]["user"][:90],
                    "status": receipt_view(row.turns_json[-1])["status"],
                }
                for row in rows
            ]

    def read(self, owner, identifier):
        with Session(self.engine) as db:
            actor(db, owner)
            row = owned_conversation(db, owner, identifier)
            if row is None:
                raise AgentError("hosted_chat_not_found", "当前账号下找不到这段对话。", 404)
            return conversation_view(row)

    def send(
        self,
        owner,
        body,
        *,
        batch=False,
        generation=None,
        max_turns=MAX_TURNS,
        max_tokens=MAX_TOKENS,
        timeout=provider.TIMEOUT,
        before_send=None,
    ):
        session_id, request_id = str(body.session_id), str(body.request_id)
        admission = str(uuid5(body.session_id, request_id))
        digest = canonical_hash([body.version_id, body.expected_turns, body.text])
        with Session(self.engine) as db, db.begin():
            db.get(User, owner, with_for_update=True)
            actor(db, owner)
            saved = owned_conversation(db, owner, session_id, batch=batch, lock=True)
            turns = list(saved.turns_json) if saved else []
            for turn in turns:
                if turn["request_id"] == request_id:
                    if turn["input_hash"] != digest:
                        raise AgentError(
                            "hosted_receipt_conflict", "原请求标识的输入发生变化。", 409
                        )
                    return conversation_view(saved)
            if saved and saved.target_version_id != body.version_id:
                raise AgentError("hosted_chat_version_changed", "当前会话绑定了另一个版本。", 409)
            if len(turns) != body.expected_turns:
                raise AgentError("hosted_turn_changed", "这段会话已更新，请先读取原回执。", 409)
            if turns and receipt_view(turns[-1])["status"] in {"pending", "unknown"}:
                raise AgentError(
                    "hosted_receipt_blocked", "上一条请求仍待查证，当前会话暂停。", 409
                )
            if len(turns) >= min(max_turns, MAX_TURNS) or timeout <= 0:
                raise AgentError("hosted_turn_limit", "当前对话达到调用或时间上限。", 429)
            require_model_call(db, owner)
            version, target = owned_version(db, owner, body.version_id)
            manifest, prompt = validate_version(version, target)
            current, key = checked_connection(
                db,
                self.settings,
                owner,
                manifest["model_requested"],
                generation=saved.generation if saved else generation,
                lock=True,
                provider_id=manifest.get("provider"),
            )
            now = datetime.now(UTC)
            if current.active_until and current.active_until > now:
                raise AgentError(
                    "hosted_connection_busy", "个人模型连接正在处理原请求，请稍后检查回执。", 409
                )
            # A new key may match text saved before it existed.
            clean_text(self.settings, prompt, key, reject=True)
            user_text = clean_text(self.settings, body.text, key, reject=True)
            messages = [{"role": "system", "content": prompt}]
            for turn in turns:
                if turn["status"] == "received":
                    messages.extend(
                        (
                            {
                                "role": "user",
                                "content": clean_text(self.settings, turn["user"], key),
                            },
                            {
                                "role": "assistant",
                                "content": clean_text(self.settings, turn["reply"], key),
                            },
                        )
                    )
            messages.append({"role": "user", "content": user_text})
            reserve = len(json.dumps(messages, ensure_ascii=False).encode()) + 256
            reserve += manifest["hosted"]["max_output_tokens"]
            if sum(t["accounted_tokens"] for t in turns) + reserve > min(max_tokens, MAX_TOKENS):
                raise AgentError("hosted_token_limit", "此对话达到平台用量保护上限。", 429)
            if not saved:
                if db.get(HostedConversation, session_id) is not None:
                    raise AgentError("hosted_chat_not_found", "当前账号下找不到这段对话。", 404)
                saved = HostedConversation(
                    id=session_id,
                    owner_id=owner,
                    batch=batch,
                    target_version_id=body.version_id,
                    generation=current.generation,
                    created_at=now,
                )
                db.add(saved)
            expires = now + timedelta(seconds=RECEIPT_WINDOW)
            current.active_receipt, current.active_until = admission, expires
            admitted_generation = current.generation
            saved.turns_json = [
                *turns,
                {
                    "request_id": request_id,
                    "input_hash": digest,
                    "user": user_text,
                    "status": "pending",
                    "created_at": now.isoformat(),
                    "pending_until": expires.isoformat(),
                    "reserved": reserve,
                    "accounted_tokens": reserve,
                    "usage": None,
                },
            ]
        try:
            if before_send:
                before_send()
            with Session(self.engine) as db:
                require_model_call(db, owner)
                checked_connection(
                    db,
                    self.settings,
                    owner,
                    manifest["model_requested"],
                    generation=admitted_generation,
                    provider_id=manifest.get("provider"),
                )
        except AgentError as exc:
            result = {"status": "failed", "code": exc.code, "usage": None, "not_sent": True}
        else:
            try:
                result = provider.complete(key, manifest, messages, min(timeout, provider.TIMEOUT))
            except AgentError as exc:
                result = {
                    "status": "unknown" if exc.code == "hosted_receipt_unknown" else "failed",
                    "code": exc.code,
                    "usage": None,
                }
            if "reply" in result:
                result["reply"] = clean_text(self.settings, result["reply"], key)
        return self._finish(owner, session_id, request_id, admission, batch, result)

    def _finish(self, owner, session_id, request_id, admission, batch, result):
        with Session(self.engine) as db, db.begin():
            db.get(User, owner, with_for_update=True)
            row = owned_conversation(db, owner, session_id, batch=batch, lock=True)
            turn = row.turns_json[-1]
            if turn["status"] == "pending" and turn["request_id"] == request_id:
                usage = result["usage"]
                if usage is not None:
                    accounted = usage["input_tokens"] + usage["output_tokens"]
                elif result.get("not_sent"):
                    accounted = 0
                else:
                    accounted = turn["reserved"]
                row.turns_json = [
                    *row.turns_json[:-1],
                    {**turn, **result, "accounted_tokens": accounted},
                ]
            current = connection(db, owner, lock=True)
            if current.active_receipt == admission:
                current.active_receipt, current.active_until = None, None
            return conversation_view(row)
