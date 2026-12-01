"""Add waiter role and persistent seed identities."""
import sqlalchemy as sa
from alembic import op

revision = "20261201_seeders"
down_revision = "20261201_integrity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("users_role_check", "users", type_="check")
    op.create_check_constraint("users_role_check", "users", "role IN ('CUSTOMER','ADMIN','OPERATOR','BARISTA','WAITER')")
    op.create_table("seed_records", sa.Column("key", sa.String(100), primary_key=True), sa.Column("resource_id", sa.String(36), nullable=False))


def downgrade() -> None:
    op.execute("DO $$ BEGIN IF EXISTS (SELECT 1 FROM users WHERE role='WAITER') THEN RAISE EXCEPTION 'Remove or explicitly reassign WAITER accounts before downgrading'; END IF; END $$")
    op.drop_table("seed_records")
    op.drop_constraint("users_role_check", "users", type_="check")
    op.create_check_constraint("users_role_check", "users", "role IN ('CUSTOMER','ADMIN','OPERATOR','BARISTA')")
