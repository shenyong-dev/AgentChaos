"""Durable send-once turns shared by interactive chat and the Workbench."""

import json
import re
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.agents.versions import canonical_hash
from app.hosted import provider
from app.hosted.schemas import MAX_TOKENS, MAX_TOOL_ROUNDS, MAX_TURNS
from app.hosted.service import (
    actor,
    checked_connection,
    clean_fields,
    clean_text,
    connection,
    owned_version,
    validate_version,
)
from app.models import HostedConversation, User

RECEIPT_WINDOW = 60


def provider_requests(turn):
    return turn.get("provider_requests", int(not turn.get("not_sent")))


def _text_terms(text):
    lowered = text.lower()
    terms = set(re.findall(r"[a-z0-9]{2,}", lowered))
    cjk = "".join(re.findall(r"[\u4e00-\u9fff]+", lowered))
    for i in range(len(cjk) - 1):
        terms.add(cjk[i : i + 2])
    if len(cjk) == 1:
        terms.add(cjk)
    return terms


def retrieve_snippets(snippets, query, *, limit=3):
    if not snippets or not query:
        return []
    q_terms = _text_terms(query)
    if not q_terms:
        return []
    scored = []
    for index, item in enumerate(snippets):
        doc_terms = _text_terms(f"{item.get('title', '')} {item.get('content', '')}")
        overlap = len(q_terms & doc_terms)
        if overlap > 0:
            scored.append((overlap, -index, item))
    scored.sort(reverse=True)
    return [item for _, _, item in scored[:limit]]


def _merge_usage(left, right):
    if left is None:
        return right
    if right is None:
        return left
    return {
        "input_tokens": left["input_tokens"] + right["input_tokens"],
        "output_tokens": left["output_tokens"] + right["output_tokens"],
    }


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
        max_calls=MAX_TURNS * (MAX_TOOL_ROUNDS + 1),
        max_tokens=MAX_TOKENS,
        timeout=provider.TIMEOUT,
        before_send=None,
        record_dispatch=None,
        fault=None,
        on_tool_event=None,
    ):
        session_id, request_id = str(body.session_id), str(body.request_id)
        deadline = time.monotonic() + min(timeout, provider.TIMEOUT)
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
            version, target = owned_version(db, owner, body.version_id)
            manifest, prompt = validate_version(version, target)
            kb = version.kb_manifest_json or {}
            snippets = kb.get("knowledge_snippets") or []
            mock_tools = kb.get("mock_tools") or []
            ver_provider = manifest.get("provider", "deepseek")
            expected_base = (manifest.get("hosted") or {}).get("base_url")
            current, key = checked_connection(
                db,
                self.settings,
                owner,
                manifest["model_requested"],
                generation=saved.generation if saved else generation,
                lock=True,
                provider_id=ver_provider,
                base_url=expected_base,
            )
            now = datetime.now(UTC)
            if not batch and current.active_until and current.active_until > now:
                raise AgentError(
                    "hosted_connection_busy", "个人模型连接正在处理原请求，请稍后检查回执。", 409
                )
            # A new key may match text saved before it existed.
            clean_text(self.settings, prompt, key, reject=True)
            if clean_fields(self.settings, [snippets, mock_tools], key) != [snippets, mock_tools]:
                raise AgentError(
                    "hosted_sensitive_text", "冻结配置包含当前模型凭据，请发布新版本。", 409,
                )
            user_text = clean_text(self.settings, body.text, key, reject=True)
            matched = retrieve_snippets(snippets, user_text)
            retrieved_ids = [item["id"] for item in matched]
            system_content = prompt
            if matched:
                knowledge_block = "\n\n".join(
                    f"[{item['id']}] {item['title']}\n{item['content']}" for item in matched
                )
                system_content = f"{prompt}\n\n[参考知识片段]\n{knowledge_block}"
            messages = [{"role": "system", "content": system_content}]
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
            if not batch:
                current.active_receipt, current.active_until = admission, expires
            admitted_generation = current.generation
            admitted_base_url = current.base_url
            saved.turns_json = [
                *turns,
                {
                    "request_id": request_id,
                    "input_hash": digest,
                    "user": user_text,
                    "status": "pending",
                    "created_at": now.isoformat(),
                    "pending_until": expires.isoformat(),
                    "accounted_tokens": 0,
                    "provider_requests": 0,
                    "unreported_calls": 0,
                    "usage": None,
                    **({"retrieved_ids": retrieved_ids} if retrieved_ids else {}),
                },
            ]
        tool_records = []
        if fault in {"http_429", "http_503", "response_timeout"}:
            sim_map = {
                "http_429": ("failed", "hosted_simulated_429"),
                "http_503": ("failed", "hosted_simulated_503"),
                "response_timeout": ("failed", "hosted_simulated_timeout"),
            }
            st, code = sim_map[fault]
            result = {
                "status": st,
                "code": code,
                "usage": None,
                "not_sent": True,
                "simulated_fault": fault,
            }
            return self._finish(
                owner, session_id, request_id, admission, batch, result, ver_provider
            )

        def invoke(conversation):
            if time.monotonic() >= deadline:
                raise AgentError("hosted_request_deadline", "原请求已超过时限。", 409)
            if before_send:
                before_send()
            reserve = len(json.dumps([conversation, mock_tools], ensure_ascii=False).encode())
            reserve += 256 + manifest["hosted"]["max_output_tokens"]
            with self._pending_turn(owner, session_id, request_id, batch) as (db, rows, pending):
                actor(db, owner)
                owned_version(db, owner, body.version_id)
                current, sending_key = checked_connection(
                    db, self.settings, owner, manifest["model_requested"],
                    generation=admitted_generation, provider_id=ver_provider,
                    base_url=expected_base, lock=True,
                )
                if not batch and current.active_receipt != admission:
                    raise AgentError("hosted_connection_busy", "原请求已失去发送资格。", 409)
                if sum(provider_requests(row) for row in rows) >= max_calls:
                    raise AgentError("hosted_call_limit", "此对话达到模型请求次数上限。", 429)
                if (
                    sum(row["accounted_tokens"] for row in rows) + reserve
                    > min(max_tokens, MAX_TOKENS)
                ):
                    raise AgentError("hosted_token_limit", "此对话达到平台用量保护上限。", 429)
                pending["provider_requests"] += 1
                pending["unreported_calls"] += 1
                pending["accounted_tokens"] += reserve
            try:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AgentError("hosted_request_deadline", "原请求已超过时限。", 409)
                if record_dispatch:
                    record_dispatch()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AgentError("hosted_request_deadline", "原请求已超过时限。", 409)
                observed = provider.complete(
                    sending_key, manifest, conversation, remaining, base_url=admitted_base_url,
                    settings=self.settings, tools=mock_tools or None,
                )
            except AgentError as exc:
                if exc.code in {
                    "hosted_request_deadline", "hosted_base_url_invalid",
                    "hosted_provider_unavailable", "lease_lost", "execution_cancelled",
                }:
                    with self._pending_turn(
                        owner, session_id, request_id, batch
                    ) as (_, _, pending):
                        pending["provider_requests"] -= 1
                        pending["unreported_calls"] -= 1
                        pending["accounted_tokens"] -= reserve
                raise
            usage = observed.pop("usage", None)
            if usage is not None:
                with self._pending_turn(owner, session_id, request_id, batch) as (_, _, pending):
                    pending["usage"] = _merge_usage(pending["usage"], usage)
                    pending["accounted_tokens"] += (
                        usage["input_tokens"] + usage["output_tokens"] - reserve
                    )
                    pending["unreported_calls"] -= 1
            return observed

        delay_ms = None
        try:
            if fault == "latency_spike":
                delay = min(2.0, max(0.0, deadline - time.monotonic() - 0.25))
                if delay > 0:
                    time.sleep(delay)
                    delay_ms = max(1, int(delay * 1000))
            result = self._execute_with_tools(
                invoke, manifest, messages, key=key, mock_tools=mock_tools, fault=fault,
                tool_records=tool_records, on_tool_event=on_tool_event,
            )
        except AgentError as exc:
            result = {
                "status": "unknown" if exc.code == "hosted_receipt_unknown" else "failed",
                "code": exc.code,
            }
        if "reply" in result:
            result["reply"] = clean_text(self.settings, result["reply"], key)
        if delay_ms is not None:
            result.update(simulated_fault="latency_spike", delay_ms=delay_ms)
        if tool_records:
            result["tool_calls"] = tool_records
            if any(record.get("fault_injected") for record in tool_records):
                result["simulated_fault"] = "tool_error"
        return self._finish(owner, session_id, request_id, admission, batch, result, ver_provider)

    @contextmanager
    def _pending_turn(self, owner, session_id, request_id, batch):
        with Session(self.engine) as db, db.begin():
            db.get(User, owner, with_for_update=True)
            row = owned_conversation(db, owner, session_id, batch=batch, lock=True)
            turns = list(row.turns_json)
            pending = dict(turns[-1])
            if pending["status"] != "pending" or pending["request_id"] != request_id:
                raise AgentError("hosted_receipt_conflict", "原请求已结束。", 409)
            turns[-1] = pending
            yield db, turns, pending
            row.turns_json = turns

    def _execute_with_tools(
        self,
        invoke,
        manifest,
        messages,
        *,
        key,
        mock_tools,
        fault,
        tool_records,
        on_tool_event,
    ):
        tool_map = {t["name"]: t for t in mock_tools}
        anthropic = manifest.get("provider") == "anthropic"
        convo = list(messages)
        for round_index in range(MAX_TOOL_ROUNDS + 1):
            res = invoke(convo)
            if fault == "truncated_response" and res["status"] in {"received", "tool_calls"}:
                partial = clean_text(self.settings, res.get("reply", ""), key)
                return {
                    "status": "failed", "finish": "length", "code": "hosted_simulated_truncated",
                    "simulated_fault": fault,
                    **({"reply": partial[:len(partial) // 2]} if len(partial) >= 2 else {}),
                }
            if res.get("status") != "tool_calls":
                return res
            if round_index == MAX_TOOL_ROUNDS:
                break
            calls = res["tool_calls"]
            if anthropic:
                convo.append({"role": "assistant", "content": res["content_blocks"]})
                tool_results = []
            else:
                convo.append(res["assistant_message"])
                tool_results = None
            for call in calls:
                name = call["name"]
                args = call.get("arguments") or {}
                spec = tool_map.get(name)
                if fault == "tool_error" and spec is not None:
                    mock_out = {"error": "simulated_tool_error", "tool": name}
                    faulted = True
                elif spec is None:
                    mock_out = {"error": "unknown_mock_tool", "tool": name}
                    faulted = False
                else:
                    mock_out = spec.get("mock_response", {"ok": True})
                    faulted = False
                record = {
                    "id": str(len(tool_records) + 1),
                    "name": clean_text(self.settings, name, key),
                    "arguments": clean_fields(self.settings, args, key),
                    "mock_response": clean_fields(self.settings, mock_out, key),
                    **({"fault_injected": True} if faulted else {}),
                    **({"unknown_tool": True} if spec is None else {}),
                }
                tool_records.append(record)
                if on_tool_event:
                    on_tool_event(record)
                serialized = json.dumps(mock_out, ensure_ascii=False)
                if anthropic:
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": call["id"],
                            "content": serialized,
                            **({"is_error": True} if faulted else {}),
                        }
                    )
                else:
                    convo.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": serialized,
                        }
                    )
            if anthropic:
                convo.append({"role": "user", "content": tool_results})
        return {"status": "failed", "code": "hosted_turn_limit"}

    def _finish(self, owner, session_id, request_id, admission, batch, result, ver_provider):
        with Session(self.engine) as db, db.begin():
            db.get(User, owner, with_for_update=True)
            row = owned_conversation(db, owner, session_id, batch=batch, lock=True)
            turn = row.turns_json[-1]
            if turn["status"] == "pending" and turn["request_id"] == request_id:
                row.turns_json = [
                    *row.turns_json[:-1],
                    {**turn, **result, "not_sent": not provider_requests(turn)},
                ]
            if not batch:
                current = connection(db, owner, provider_id=ver_provider, lock=True)
                if current and current.active_receipt == admission:
                    current.active_receipt, current.active_until = None, None
            return conversation_view(row)
