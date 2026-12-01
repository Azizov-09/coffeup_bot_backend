"""Inactive payment destinations and system policy, with no demo users or recipients."""
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "20261201_defaults"
down_revision = "b3958429f8fb"
branch_labels = None
depends_on = None


def upgrade():
    settings = sa.table("system_settings", sa.column("id", sa.String), sa.column("version", sa.Integer), sa.column("bonus_percent", sa.Integer), sa.column("referral_reward", sa.Integer))
    op.bulk_insert(settings, [{"id": "global", "version": 1, "bonus_percent": 3, "referral_reward": 5000}])
    destinations = sa.table("payment_settings", sa.column("id", sa.String), sa.column("created_at", sa.DateTime(timezone=True)), sa.column("version", sa.Integer), sa.column("method", sa.String), sa.column("recipient", sa.String), sa.column("card_number", sa.String), sa.column("active", sa.Boolean))
    op.bulk_insert(destinations, [{"id": str(uuid.uuid4()), "created_at": datetime.now(UTC), "version": 1, "method": method, "recipient": "", "card_number": "", "active": False} for method in ("CASH", "CARD_TRANSFER", "QR_TRANSFER")])


def downgrade():
    op.execute("DELETE FROM payment_settings WHERE active = false AND recipient = ''")
    op.execute("DELETE FROM system_settings WHERE id = 'global'")
