"""Normalize branch delivery fee to zero and store verified Telegram username."""
import sqlalchemy as sa
from alembic import op

revision = "20261202_delivery_tg"
down_revision = "20261202_admin_delivery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("telegram_username", sa.String(64), nullable=True))
    op.execute("UPDATE branches SET delivery_fee = 0 WHERE delivery_fee <> 0")


def downgrade() -> None:
    op.drop_column("users", "telegram_username")
