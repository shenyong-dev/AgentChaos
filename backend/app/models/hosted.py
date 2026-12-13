"""Personal provider credentials and durable hosted conversation receipts."""

from datetime import datetime

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, SnapshotJSON, UTCDateTime, key_string, table_args


class HostedConnection(Base):
    __tablename__ = "ac_hosted_model_connections"
    __table_args__ = table_args()

    owner_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("ac_users.id"), primary_key=True, autoincrement=False
    )
    provider: Mapped[str] = mapped_column(String(32), primary_key=True, default="deepseek")
    generation: Mapped[int] = mapped_column(Integer)
    base_url: Mapped[str | None] = mapped_column(String(255))
    label: Mapped[str | None] = mapped_column(String(64))
    ciphertext: Mapped[str | None] = mapped_column(Text)
    key_suffix: Mapped[str | None] = mapped_column(String(4))
    models_json: Mapped[list[str]] = mapped_column(SnapshotJSON)
    active_receipt: Mapped[str | None] = mapped_column(key_string(36))
    active_until: Mapped[datetime | None] = mapped_column(UTCDateTime())


class HostedConversation(Base):
    __tablename__ = "ac_hosted_conversations"
    __table_args__ = table_args(
        Index("ix_hosted_conversation_owner_history", "owner_id", "batch", "created_at")
    )

    id: Mapped[str] = mapped_column(key_string(36), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("ac_users.id"))
    target_version_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("ac_target_versions.id")
    )
    generation: Mapped[int] = mapped_column(Integer)
    batch: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime())
    turns_json: Mapped[list[dict]] = mapped_column(SnapshotJSON)
