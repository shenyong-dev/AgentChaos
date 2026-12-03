"""Add owner-scoped provider keys and hosted conversation receipts."""

import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.dialects.mysql import BIGINT, DATETIME, JSON

from alembic import op

revision = "20261129_0012"
down_revision = "20261120_0011"
branch_labels = None
depends_on = None

TABLE_OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_0900_ai_ci",
}

HOSTED_CASE = """EXISTS (
 SELECT 1 FROM ac_test_cases c
 JOIN ac_test_runs r ON r.id=NEW.run_id
 JOIN ac_target_versions v ON v.id=r.target_version_id
 JOIN ac_targets t ON t.id=v.target_id
 WHERE c.id=NEW.case_revision_id
 AND c.review_status='draft' AND c.dataset_split='dev'
 AND t.owner_id=r.created_by AND t.archived_at IS NULL
 AND REGEXP_LIKE(t.adapter_type,'^hosted_dialogue:[0-9a-f]{32}$','c')
 AND c.source=CONCAT('hosted_private:',t.adapter_type,':owner:',r.created_by)
 AND JSON_UNQUOTE(JSON_EXTRACT(c.fixture_json,'$.fixture'))='hosted-dialogue-v1'
 AND JSON_UNQUOTE(JSON_EXTRACT(c.fixture_json,'$.adapter_type'))=t.adapter_type
 AND JSON_UNQUOTE(JSON_EXTRACT(r.manifest_json,'$.adapter_type'))=t.adapter_type
 AND JSON_CONTAINS(
     JSON_EXTRACT(r.manifest_json,'$.cases'),
     JSON_OBJECT('case_revision_id',c.id,'content_hash',c.content_hash)
 )
 AND JSON_EXTRACT(NEW.input_snapshot_json,'$.case_revision_id')=c.id
 AND JSON_UNQUOTE(JSON_EXTRACT(NEW.input_snapshot_json,'$.content_hash'))=c.content_hash
)"""


def previous_rule():
    scripts = ScriptDirectory.from_config(op.get_context().config)
    external = scripts.get_revision("20261119_0008").module
    rule = external.previous_rule()
    return rule.install, " OR ".join((rule.NORMAL, rule.PRIVATE, external.PERSONAL))


def upgrade():
    op.create_table(
        "ac_hosted_model_connections",
        sa.Column(
            "owner_id",
            BIGINT(unsigned=True),
            sa.ForeignKey("ac_users.id"),
            primary_key=True,
            autoincrement=False,
        ),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("ciphertext", sa.Text()),
        sa.Column("key_suffix", sa.String(4)),
        sa.Column("models_json", JSON(none_as_null=True), nullable=False),
        sa.Column("active_receipt", sa.String(36, collation="utf8mb4_bin")),
        sa.Column("active_until", DATETIME(fsp=6)),
        **TABLE_OPTIONS,
    )
    op.create_table(
        "ac_hosted_conversations",
        sa.Column("id", sa.String(36, collation="utf8mb4_bin"), primary_key=True),
        sa.Column("owner_id", BIGINT(unsigned=True), sa.ForeignKey("ac_users.id"), nullable=False),
        sa.Column(
            "target_version_id",
            BIGINT(unsigned=True),
            sa.ForeignKey("ac_target_versions.id"),
            nullable=False,
        ),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("batch", sa.Boolean(), nullable=False),
        sa.Column("created_at", DATETIME(fsp=6), nullable=False),
        sa.Column("turns_json", JSON(none_as_null=True), nullable=False),
        **TABLE_OPTIONS,
    )
    op.create_index(
        "ix_hosted_conversation_owner_history",
        "ac_hosted_conversations",
        ["owner_id", "batch", "created_at"],
    )
    install, prior = previous_rule()
    try:
        install(prior + " OR " + HOSTED_CASE)
    except Exception:
        install(prior)
        raise


def downgrade():
    db = op.get_bind()
    if db.scalar(
        sa.text(
            "SELECT EXISTS(SELECT 1 FROM ac_hosted_model_connections) OR "
            "EXISTS(SELECT 1 FROM ac_hosted_conversations) OR "
            "EXISTS(SELECT 1 FROM ac_targets WHERE "
            "REGEXP_LIKE(adapter_type,'^hosted_dialogue:[0-9a-f]{32}$','c'))"
        )
    ):
        raise RuntimeError("Hosted Agent records exist; keep their schema and execution rule")
    install, prior = previous_rule()
    install(prior)
    op.drop_table("ac_hosted_conversations")
    op.drop_table("ac_hosted_model_connections")
