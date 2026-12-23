"""request: what the agent was asked when a payment was created

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-23

An agent that knows its orders by its own id alone gives it with its answer to
the creation; the answer lost, the creation is repeated with the same key --
and refused if a field of it is not the same (DM-370). ``payments`` holds the
amount, the currency and the moment; ``payments.request`` holds the rest: the
method, the language, the item's name, the address of the callback and the
lifetime, as they were at the attempt -- the configuration, the passport and
the Brand may change before the repeat (``app.ledger.Asked``). Nothing of a
person and no secret is in it.

NULL for every payment made before this revision: none of them is of an agent
that repeats a creation. The wall of ``payments`` (0008) lets an UPDATE touch
the status and, once, ``agent_order`` -- so ``request`` is closed by it as it
is: written with the row, never changed.

``downgrade`` drops the column: the cycle up -> down -> up is the test of this
revision (par0 6.1); a server only goes forward.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE payments ADD COLUMN request jsonb"
        " CONSTRAINT ck_payments_request CHECK (jsonb_typeof(request) = 'object')"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE payments DROP COLUMN request")
