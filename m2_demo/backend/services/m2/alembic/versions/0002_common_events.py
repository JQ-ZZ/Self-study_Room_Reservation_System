"""持久化公共通知与审计投递队列。"""
import sqlalchemy as sa

from alembic import op

revision = "0002_common_events"
down_revision = "0001_init"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("common_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("delivered", sa.Boolean(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_run", sa.DateTime(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=False))


def downgrade():
    op.drop_table("common_events")
