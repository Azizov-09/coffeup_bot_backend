"""Add the business contact without replacing existing settings or customer data."""
import sqlalchemy as sa
from alembic import op

revision = "20261205_business_contact"
down_revision = "20261202_delivery_tg"
branch_labels = None
depends_on = None


def upgrade():
    # Historical initial value for this new column only; administrators own it afterwards.
    op.add_column("system_settings", sa.Column("contact_phone", sa.String(16), nullable=False, server_default="+998990824411"))
    op.create_check_constraint("system_settings_contact_phone_check", "system_settings", "contact_phone ~ '^[+][1-9][0-9]{7,14}$'")


def downgrade():
    op.drop_constraint("system_settings_contact_phone_check", "system_settings", type_="check")
    op.drop_column("system_settings", "contact_phone")
