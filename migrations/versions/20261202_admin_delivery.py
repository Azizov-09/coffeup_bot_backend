"""Persist notification events and independently delivered Telegram attachments."""
import sqlalchemy as sa
from alembic import op

revision = "20261202_admin_delivery"
down_revision = "20261202_catalog_admin"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("notifications", sa.Column("telegram_chat_id", sa.BigInteger(), nullable=True))
    op.add_column("notifications", sa.Column("telegram_location_message_id", sa.Integer(), nullable=True))
    op.add_column("notifications", sa.Column("telegram_receipt_message_id", sa.Integer(), nullable=True))
    op.add_column("notifications", sa.Column("receipt_id", sa.String(36), sa.ForeignKey("payment_receipts.id"), nullable=True))
    op.add_column("notifications", sa.Column("event", sa.String(32), nullable=True))
    op.add_column("notifications", sa.Column("event_key", sa.String(200), nullable=True))
    op.create_unique_constraint("uq_notifications_event_key", "notifications", ["event_key"])


def downgrade():
    op.drop_constraint("uq_notifications_event_key", "notifications", type_="unique")
    for name in ("event_key", "event", "receipt_id", "telegram_receipt_message_id", "telegram_location_message_id", "telegram_chat_id"):
        op.drop_column("notifications", name)
