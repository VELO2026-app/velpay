"""actions: what the page was told to do for an attempt

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10

One row per payment that the agent took (DM-281): how the page opens the
agent's form -- ``kind``, ``url``, ``params`` -- and until when the order
lives at the agent (``expires_at``: the payment's ``created_at`` and the
``attempt.lifetime_s`` given to the agent with it). The second transaction
of an attempt writes it, whatever the payment's status by then (a callback
may have come first). A choice of the same channel while the attempt lives
answers with it: no new order at the agent (owner, 2026-12-10).

A table of its own, not a column of ``payments``: the wall that keeps the
money fields of a payment unchanged (``velpay_money_unchanged``, 0002) takes
no exception for a field that is not money. The rows here are insert-only
by the same means: an UPDATE or a TRUNCATE is refused (``velpay_refuse``), a
DELETE only after the term of keeping of the invoice
(``velpay_money_delete``, which reads ``invoice_id``) -- the term of the
payment's own rows. Nothing of a person is in it: the address of the
agent's page, the kind, the parameters of the agent's form.

``downgrade`` drops it: there is no live payment yet (TZ 15.1).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = (
    """
CREATE TABLE payment_actions (
    payment_id uuid NOT NULL,
    invoice_id uuid NOT NULL,
    kind text NOT NULL,
    url text,
    params jsonb NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone NOT NULL,
    CONSTRAINT pk_payment_actions PRIMARY KEY (payment_id),
    CONSTRAINT fk_payment_actions_payment_id FOREIGN KEY (payment_id)
        REFERENCES payments (id),
    CONSTRAINT fk_payment_actions_invoice_id FOREIGN KEY (invoice_id)
        REFERENCES invoices (id),
    CONSTRAINT ck_payment_actions_kind
        CHECK (kind IN ('embedded', 'frame', 'external')),
    CONSTRAINT ck_payment_actions_url CHECK (
        (kind = 'embedded') = (url IS NULL) AND (url IS NULL OR url ~ '^https://')
    ),
    CONSTRAINT ck_payment_actions_params CHECK (jsonb_typeof(params) = 'object'),
    CONSTRAINT ck_payment_actions_expires_at CHECK (expires_at > created_at)
)
""",
    "CREATE INDEX ix_payment_actions_invoice_id ON payment_actions (invoice_id)",
    """
CREATE TRIGGER payment_actions_no_update BEFORE UPDATE ON payment_actions
    FOR EACH ROW EXECUTE FUNCTION velpay_refuse()
""",
    """
CREATE TRIGGER payment_actions_delete BEFORE DELETE ON payment_actions
    FOR EACH ROW EXECUTE FUNCTION velpay_money_delete()
""",
    """
CREATE TRIGGER payment_actions_no_truncate BEFORE TRUNCATE ON payment_actions
    FOR EACH STATEMENT EXECUTE FUNCTION velpay_refuse()
""",
)


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE payment_actions")
