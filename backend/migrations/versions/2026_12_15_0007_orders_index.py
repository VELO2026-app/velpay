"""orders index: the new orders of a connection in the last minute, by index

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-15

The page counts, before each new order at the agent, the payments of its
connection made in the last 60 seconds (DM-315, ``app.payments``): over the
connection's ``attempt.per_minute`` the page is refused and the agent is not
called. The count runs on every new order, among the payments of three
years (TZ 15.2): without an index it is a pass over the whole table.

``ix_payments_connection`` -- ``(connection, created_at)``: the payments of
one connection by the moment they were made; the count is a range of it.
Built without CONCURRENTLY, in the migration's transaction, before the app
starts: there is no live payment yet (TZ 15.1).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX ix_payments_connection ON payments (connection, created_at)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX ix_payments_connection")
