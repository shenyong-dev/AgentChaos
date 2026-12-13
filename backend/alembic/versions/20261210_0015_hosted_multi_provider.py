"""Allow multiple provider connections per account and custom OpenAI-compatible endpoints."""

import sqlalchemy as sa

from alembic import op

revision = "20261210_0015"
down_revision = "20261209_0014"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        "ALTER TABLE ac_hosted_model_connections "
        "ADD COLUMN base_url VARCHAR(255) NULL, ADD COLUMN label VARCHAR(64) NULL, "
        "DROP PRIMARY KEY, ADD PRIMARY KEY (owner_id, provider)"
    )


def downgrade():
    db = op.get_bind()
    if db.scalar(
        sa.text(
            "SELECT EXISTS("
            "SELECT owner_id FROM ac_hosted_model_connections "
            "GROUP BY owner_id HAVING COUNT(*) > 1"
            ") OR EXISTS("
            "SELECT 1 FROM ac_hosted_model_connections "
            "WHERE provider = 'custom' OR base_url IS NOT NULL OR ciphertext IS NOT NULL"
            ")"
        )
    ):
        raise RuntimeError("Active credentials or multiple/custom connections require this schema")
    op.execute(
        "ALTER TABLE ac_hosted_model_connections DROP PRIMARY KEY, ADD PRIMARY KEY (owner_id), "
        "DROP COLUMN label, DROP COLUMN base_url"
    )
