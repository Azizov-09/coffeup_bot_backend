"""Enforce immutable order snapshots and append-only financial/audit history."""
from alembic import op

revision = "20261201_integrity"
down_revision = "20261201_defaults"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE FUNCTION coffeeup_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN RAISE EXCEPTION 'Immutable business history cannot be changed' USING ERRCODE = '23514'; END $$""")
    for table in ("order_items", "order_status_history", "audit_logs", "bonus_transactions"):
        op.execute(f"CREATE TRIGGER immutable_history BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION coffeeup_append_only()")
    op.execute("""CREATE FUNCTION coffeeup_order_snapshot() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (to_jsonb(NEW) - ARRAY['status','version','notes','estimated_minutes']) IS DISTINCT FROM
         (to_jsonb(OLD) - ARRAY['status','version','notes','estimated_minutes']) THEN
        RAISE EXCEPTION 'Order financial snapshot is immutable' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$""")
    op.execute("CREATE TRIGGER immutable_order BEFORE UPDATE ON orders FOR EACH ROW EXECUTE FUNCTION coffeeup_order_snapshot()")
    op.execute("""CREATE FUNCTION coffeeup_payment_snapshot() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF (to_jsonb(NEW) - ARRAY['status','version','verifier_id','paid_at','refunded_at','reason']) IS DISTINCT FROM
         (to_jsonb(OLD) - ARRAY['status','version','verifier_id','paid_at','refunded_at','reason']) THEN
        RAISE EXCEPTION 'Payment financial snapshot is immutable' USING ERRCODE = '23514';
      END IF;
      RETURN NEW;
    END $$""")
    op.execute("CREATE TRIGGER immutable_payment BEFORE UPDATE ON payments FOR EACH ROW EXECUTE FUNCTION coffeeup_payment_snapshot()")


def downgrade():
    op.execute("DROP TRIGGER immutable_payment ON payments")
    op.execute("DROP FUNCTION coffeeup_payment_snapshot()")
    op.execute("DROP TRIGGER immutable_order ON orders")
    op.execute("DROP FUNCTION coffeeup_order_snapshot()")
    for table in ("order_items", "order_status_history", "audit_logs", "bonus_transactions"):
        op.execute(f"DROP TRIGGER immutable_history ON {table}")
    op.execute("DROP FUNCTION coffeeup_append_only()")
