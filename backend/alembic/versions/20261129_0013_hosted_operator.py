"""Store the selected personal model operator on hosted connections."""

import sqlalchemy as sa

from alembic import op

revision = "20261129_0013"
down_revision = "20261129_0012"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "ac_hosted_model_connections",
        sa.Column("provider", sa.String(32), nullable=False, server_default="deepseek"),
    )


def downgrade():
    op.drop_column("ac_hosted_model_connections", "provider")
