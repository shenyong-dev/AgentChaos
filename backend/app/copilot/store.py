"""Owner-scoped durability and atomic admission for copilot discussions."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agents.errors import AgentError
from app.models import CopilotSessionRecord, CopilotTurnRecord

HISTORY_LIMIT = 12
TURN_LEASE_SECONDS = 150


def turn_in_progress(status, created_at, now):
    return status == "processing" and now < created_at + timedelta(seconds=TURN_LEASE_SECONDS)


class CopilotStore:
    def __init__(self, engine):
        self.engine = engine
        inspector = inspect(engine, raiseerr=False)
        self.enabled = inspector is not None and all(
            inspector.has_table(table.__tablename__)
            for table in (CopilotSessionRecord, CopilotTurnRecord)
        )

    def create_session(self, record, legacy_turns=()):
        sid = record["session_id"]
        try:
            with Session(self.engine) as db, db.begin():
                if db.get(CopilotSessionRecord, sid) is not None:
                    return
                count = max(record["turns"], len(legacy_turns))
                db.add(CopilotSessionRecord(
                    session_id=sid,
                    owner_id=record["owner"],
                    identity_stamp=record["identity_stamp"],
                    title=(record.get("title") or "")[:160],
                    context_json=record["context"],
                    context_hash=record["context_hash"],
                    configuration_hash=record["configuration_hash"],
                    selected_json=record.get("selected"),
                    pending_task_json=record.get("pending_task"),
                    history_json=record.get("history", []),
                    turns_count=count,
                    created_at=datetime.fromisoformat(record["created_at"]),
                    updated_at=datetime.now(UTC),
                ))
                db.flush()
                for seq, receipt in enumerate(legacy_turns, count - len(legacy_turns) + 1):
                    db.add(self.turn_row(record, receipt, seq))
        except IntegrityError:
            # A concurrent create can win the insert. The caller verifies its owner and context.
            if self.load_session(sid) is None:
                raise

    @staticmethod
    def turn_row(record, receipt, seq):
        finished = receipt.get("finished_at")
        return CopilotTurnRecord(
            session_id=record["session_id"],
            request_id=receipt["request_id"],
            owner_id=record["owner"],
            seq_no=seq,
            question=receipt["question"],
            question_hash=receipt["question_hash"],
            status=receipt["status"],
            receipt_json=receipt,
            created_at=datetime.fromisoformat(receipt["created_at"]),
            finished_at=datetime.fromisoformat(finished) if finished else None,
        )

    def load_session(self, session_id):
        if not self.enabled:
            return None
        with Session(self.engine) as db:
            row = db.get(CopilotSessionRecord, session_id)
            if row is None:
                return None
            record = {
                "session_id": row.session_id,
                "owner": row.owner_id,
                "identity_stamp": row.identity_stamp,
                "title": row.title,
                "context": row.context_json,
                "context_hash": row.context_hash,
                "configuration_hash": row.configuration_hash,
                "selected": row.selected_json,
                "turns": row.turns_count,
                "created_at": row.created_at.isoformat(),
                "history": row.history_json,
                "_durable": True,
            }
            if row.pending_task_json is not None:
                record["pending_task"] = row.pending_task_json
            return record

    @staticmethod
    def lock_session(db, record):
        row = db.get(CopilotSessionRecord, record["session_id"], with_for_update=True)
        if (
            row is None or row.owner_id != record["owner"]
            or row.identity_stamp != record["identity_stamp"]
        ):
            raise AgentError("copilot_session_forbidden", "当前身份不能访问此助手会话。", 403)
        return row

    def begin_turn(self, record, receipt):
        sid, rid = record["session_id"], receipt["request_id"]
        with Session(self.engine) as db, db.begin():
            session_row = self.lock_session(db, record)
            old = db.get(CopilotTurnRecord, (sid, rid))
            if old:
                if old.owner_id != record["owner"] or old.question_hash != receipt["question_hash"]:
                    raise AgentError(
                        "copilot_request_conflict", "同一请求标识不能更换问题。", 409
                    )
                return None
            latest = db.scalar(
                select(CopilotTurnRecord)
                .where(CopilotTurnRecord.session_id == sid)
                .order_by(CopilotTurnRecord.seq_no.desc())
                .limit(1)
            )
            now = datetime.now(UTC)
            if session_row.turns_count != record["turns"] or (
                latest and turn_in_progress(latest.status, latest.created_at, now)
            ):
                raise AgentError("copilot_busy", "本会话上一问题仍在处理，请查询原回执。", 409)
            session_row.turns_count += 1
            session_row.updated_at = now
            pending = session_row.pending_task_json
            if pending and pending.get("confirmation_id"):
                session_row.pending_task_json = None
            db.add(self.turn_row(record, receipt, session_row.turns_count))
            return session_row.turns_count

    def remember_operation(self, record, receipt):
        with Session(self.engine) as db, db.begin():
            session_row = self.lock_session(db, record)
            row = db.get(CopilotTurnRecord, (session_row.session_id, receipt["request_id"]))
            if (
                row is None
                or row.seq_no != session_row.turns_count
                or not turn_in_progress(row.status, row.created_at, datetime.now(UTC))
                or row.receipt_json.get("task_operation")
            ):
                raise AgentError("copilot_turn_expired", "原请求已结束，请核对回执。", 409)
            row.receipt_json = receipt
            session_row.pending_task_json = None

    def ensure_active(self, session_id, request_id):
        with Session(self.engine) as db:
            row = db.get(CopilotTurnRecord, (session_id, request_id))
            if row is None or not turn_in_progress(row.status, row.created_at, datetime.now(UTC)):
                raise AgentError("copilot_turn_expired", "原请求已结束，请核对回执。", 409)

    def finish_turn(self, record, receipt, history_entry):
        with Session(self.engine) as db, db.begin():
            session_row = self.lock_session(db, record)
            row = db.get(CopilotTurnRecord, (session_row.session_id, receipt["request_id"]))
            if row is None or row.status != "processing":
                raise AgentError("copilot_turn_expired", "原请求已结束，请核对回执。", 409)
            row.status = receipt["status"]
            row.receipt_json = receipt
            row.finished_at = datetime.fromisoformat(receipt["finished_at"])
            if row.seq_no == session_row.turns_count:
                session_row.pending_task_json = record.get("pending_task")
                if history_entry:
                    history = [*session_row.history_json, history_entry]
                    session_row.history_json = history[-HISTORY_LIMIT:]
                if not session_row.title:
                    session_row.title = receipt["question"][:160]
                session_row.updated_at = row.finished_at

    def load_turn(self, session_id, request_id):
        with Session(self.engine) as db:
            row = db.get(CopilotTurnRecord, (session_id, request_id))
            return (row.owner_id, row.receipt_json) if row is not None else None

    @staticmethod
    def turn_indexes(db, session_ids, owner_id):
        result = {sid: {"receipt_ids": [], "pending_id": None} for sid in session_ids}
        now = datetime.now(UTC)
        rows = db.execute(
            select(
                CopilotTurnRecord.session_id, CopilotTurnRecord.request_id,
                CopilotTurnRecord.status, CopilotTurnRecord.created_at,
            )
            .where(
                CopilotTurnRecord.session_id.in_(session_ids),
                CopilotTurnRecord.owner_id == owner_id,
            )
            .order_by(CopilotTurnRecord.seq_no, CopilotTurnRecord.request_id)
        )
        for sid, request, status, created in rows:
            if turn_in_progress(status, created, now):
                result[sid]["pending_id"] = request
            else:
                result[sid]["receipt_ids"].append(request)
        return result

    def turn_index(self, session_id, owner_id):
        with Session(self.engine) as db:
            return self.turn_indexes(db, [session_id], owner_id)[session_id]

    def list_sessions(self, owner_id, identity_stamp, *, limit=20):
        if not self.enabled:
            return []
        with Session(self.engine) as db:
            sessions = list(db.scalars(
                select(CopilotSessionRecord)
                .where(
                    CopilotSessionRecord.owner_id == owner_id,
                    CopilotSessionRecord.identity_stamp == identity_stamp,
                )
                .order_by(CopilotSessionRecord.updated_at.desc(), CopilotSessionRecord.session_id)
                .limit(limit)
            ))
            indexes = self.turn_indexes(db, [row.session_id for row in sessions], owner_id)
            return [
                {
                    "session_id": row.session_id,
                    "title": row.title,
                    "context": row.context_json,
                    "context_hash": row.context_hash,
                    "configuration_hash": row.configuration_hash,
                    "turns": row.turns_count,
                    **indexes[row.session_id],
                    "created_at": row.created_at.isoformat(),
                    "updated_at": row.updated_at.isoformat(),
                }
                for row in sessions
            ]
