"""Add durable owner-scoped copilot discussion sessions and turn receipts."""

import sqlalchemy as sa
from sqlalchemy.dialects.mysql import BIGINT, DATETIME, JSON

from alembic import op

revision = "20261209_0014"
down_revision = "20261129_0013"
branch_labels = None
depends_on = None

TABLE_OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_0900_ai_ci",
}


def upgrade():
    op.create_table(
        "ac_copilot_sessions",
        sa.Column("session_id", sa.String(36, collation="utf8mb4_bin"), primary_key=True),
        sa.Column("owner_id", BIGINT(unsigned=True), sa.ForeignKey("ac_users.id"), nullable=False),
        sa.Column("identity_stamp", sa.String(64, collation="utf8mb4_bin"), nullable=False),
        sa.Column("title", sa.String(160), nullable=False, server_default=""),
        sa.Column("context_json", JSON(none_as_null=True), nullable=False),
        sa.Column("context_hash", sa.String(64, collation="utf8mb4_bin"), nullable=False),
        sa.Column("configuration_hash", sa.String(64, collation="utf8mb4_bin"), nullable=False),
        sa.Column("selected_json", JSON(none_as_null=True)),
        sa.Column("pending_task_json", JSON(none_as_null=True)),
        sa.Column("history_json", JSON(none_as_null=True), nullable=False),
        sa.Column("turns_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", DATETIME(fsp=6), nullable=False),
        **TABLE_OPTIONS,
    )
    op.create_index(
        "ix_copilot_sessions_owner_updated",
        "ac_copilot_sessions",
        ["owner_id", "identity_stamp", "updated_at"],
    )
    op.create_table(
        "ac_copilot_turns",
        sa.Column(
            "session_id",
            sa.String(36, collation="utf8mb4_bin"),
            sa.ForeignKey("ac_copilot_sessions.session_id"),
            primary_key=True,
        ),
        sa.Column("request_id", sa.String(36, collation="utf8mb4_bin"), primary_key=True),
        sa.Column("owner_id", BIGINT(unsigned=True), sa.ForeignKey("ac_users.id"), nullable=False),
        sa.Column("seq_no", sa.Integer(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("question_hash", sa.String(64, collation="utf8mb4_bin"), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("receipt_json", JSON(none_as_null=True), nullable=False),
        sa.Column("created_at", DATETIME(fsp=6), nullable=False),
        sa.Column("finished_at", DATETIME(fsp=6)),
        **TABLE_OPTIONS,
    )
    op.create_index(
        "ix_copilot_turns_session_seq",
        "ac_copilot_turns",
        ["session_id", "seq_no"],
    )


def downgrade():
    op.drop_table("ac_copilot_turns")
    op.drop_table("ac_copilot_sessions")
