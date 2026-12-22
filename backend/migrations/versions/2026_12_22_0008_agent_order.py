"""agent order: the agent's own id of a payment's order

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-22

An agent may know its orders by an id of its own and answer of them by that
id alone (DM-369). ``payments.agent_order`` keeps it: an opaque string of the
adapter, 1-255 of ``A-Z a-z 0-9 _ . -``, NULL for an agent that needs none
and for every payment made before this revision. Nothing of a person and no
secret of the agent's form is in it (``app.agents.boundary``).

* ``uq_payments_agent_order`` -- one order of a connection is one payment:
  one paid order never pays two invoices. Partial: NULLs are not in it.
* The wall of 0002 lets an UPDATE of ``payments`` touch the status alone;
  0004 and 0006 kept what they added out of the table for that. Here the wall
  of ``payments`` gets a function of its own, ``velpay_payment_unchanged``:
  the same wall, and ``agent_order`` from NULL to a value, once -- never
  changed, never taken back. ``invoices`` keep the function of 0002.

Built without CONCURRENTLY, in the migration's transaction, before the app
starts: the column is new and empty, the partial index has no row to read in.

``downgrade`` drops the column with its ids and puts the wall of 0002 back:
the cycle up -> down -> up is the test of this revision (par0 6.1); a server
only goes forward.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = (
    """
ALTER TABLE payments ADD COLUMN agent_order text
    CONSTRAINT ck_payments_agent_order
        CHECK (agent_order ~ '^[A-Za-z0-9_.-]{1,255}$')
""",
    """
CREATE UNIQUE INDEX uq_payments_agent_order ON payments (connection, agent_order)
    WHERE agent_order IS NOT NULL
""",
    """
CREATE FUNCTION velpay_payment_unchanged() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    free text[] := ARRAY['status', 'status_changed_at', 'agent_order'];
BEGIN
    IF (to_jsonb(NEW) - free) IS DISTINCT FROM (to_jsonb(OLD) - free) THEN
        RAISE EXCEPTION
            'UPDATE of % may change its status only, and write agent_order once',
            TG_TABLE_NAME USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.agent_order IS NOT NULL
       AND NEW.agent_order IS DISTINCT FROM OLD.agent_order THEN
        RAISE EXCEPTION 'agent_order of % is written once', TG_TABLE_NAME
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$
""",
    "DROP TRIGGER payments_money_unchanged ON payments",
    """
CREATE TRIGGER payments_money_unchanged BEFORE UPDATE ON payments
    FOR EACH ROW EXECUTE FUNCTION velpay_payment_unchanged()
""",
)

DOWNGRADE = (
    "DROP TRIGGER payments_money_unchanged ON payments",
    "DROP FUNCTION velpay_payment_unchanged()",
    """
CREATE TRIGGER payments_money_unchanged BEFORE UPDATE ON payments
    FOR EACH ROW EXECUTE FUNCTION velpay_money_unchanged()
""",
    "DROP INDEX uq_payments_agent_order",
    "ALTER TABLE payments DROP COLUMN agent_order",
)


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for statement in DOWNGRADE:
        op.execute(statement)
