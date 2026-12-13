"""Durable owner-scoped copilot discussion sessions and turn receipts."""

from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, SnapshotJSON, UTCDateTime, key_string, table_args


class CopilotSessionRecord(Base):
    __tablename__ = "ac_copilot_sessions"
    __table_args__ = table_args(
        Index("ix_copilot_sessions_owner_updated", "owner_id", "identity_stamp", "updated_at")
    )

    session_id: Mapped[str] = mapped_column(key_string(36), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("ac_users.id"))
    identity_stamp: Mapped[str] = mapped_column(key_string(64))
    title: Mapped[str] = mapped_column(String(160), default="", server_default="")
    context_json: Mapped[dict[str, Any]] = mapped_column(SnapshotJSON)
    context_hash: Mapped[str] = mapped_column(key_string(64))
    configuration_hash: Mapped[str] = mapped_column(key_string(64))
    selected_json: Mapped[dict[str, Any] | None] = mapped_column(SnapshotJSON)
    pending_task_json: Mapped[dict[str, Any] | None] = mapped_column(SnapshotJSON)
    history_json: Mapped[list[dict[str, Any]]] = mapped_column(SnapshotJSON)
    turns_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime())


class CopilotTurnRecord(Base):
    __tablename__ = "ac_copilot_turns"
    __table_args__ = table_args(
        Index("ix_copilot_turns_session_seq", "session_id", "seq_no")
    )

    session_id: Mapped[str] = mapped_column(
        key_string(36), ForeignKey("ac_copilot_sessions.session_id"), primary_key=True
    )
    request_id: Mapped[str] = mapped_column(key_string(36), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("ac_users.id"))
    seq_no: Mapped[int] = mapped_column(Integer)
    question: Mapped[str] = mapped_column(Text)
    question_hash: Mapped[str] = mapped_column(key_string(64))
    status: Mapped[str] = mapped_column(String(24))
    receipt_json: Mapped[dict[str, Any]] = mapped_column(SnapshotJSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime())
