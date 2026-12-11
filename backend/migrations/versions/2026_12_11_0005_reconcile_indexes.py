"""reconcile indexes: the rows the reconciliation looks for, by index

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-11

The reconciliation (app/reconcile.py, DM-260, DM-278, DM-285) looks every
step for the few rows still to finish among the rows of three years (TZ
15.2): the payments ``created`` or ``pending`` -- by the moment of their
status and its cursor ``(status_changed_at, id)`` (``_DUE_PAYMENTS``), and
counted by connection (``_STRANDED``) -- and the invoices ``open`` by
``exp`` (``_DUE_INVOICES``). Without an index each is a pass over the whole
table (DM-279).

Two partial indexes, each holding the unfinished rows alone:

* ``ix_payments_status_changed_at`` -- ``(status_changed_at, id)`` of the
  payments ``created`` or ``pending``: the order of the walk and its cursor
  are the index's order; ``connection`` is a filter over the live rows, not
  a column -- first, it would break the one order across connections;
* ``ix_invoices_exp`` -- ``exp`` of the invoices ``open``.

The queries and their rows do not change; only how the database finds them.
Built without CONCURRENTLY, in the migration's transaction, before the app
starts: there is no live payment yet (TZ 15.1).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = (
    "CREATE INDEX ix_payments_status_changed_at ON payments"
    " (status_changed_at, id) WHERE status IN ('created', 'pending')",
    "CREATE INDEX ix_invoices_exp ON invoices (exp) WHERE status = 'open'",
)


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP INDEX ix_invoices_exp")
    op.execute("DROP INDEX ix_payments_status_changed_at")
