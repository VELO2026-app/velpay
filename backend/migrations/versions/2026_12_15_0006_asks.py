"""asks: a payment at an unpaid end that velpay must still ask the agent of

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-15

The agent does not send a callback again, on our 503 or after ``accept``
(TZ 13.2, v0.16), and the reconciliation asks only the payments ``created``
or ``pending`` (DM-260): money the agent took for a payment at an unpaid end
was lost when the one callback that said so could not be confirmed at once
(DM-319). A row here is the promise to ask the agent of that payment until it
answers in a way velpay understands (TZ 10.9):

* ``callback`` -- a signed ``approved`` over an unpaid end that could not be
  confirmed at once (``app.payments``): due at once;
* ``control`` -- every unpaid end: one more question once the agent's form
  of the attempt is surely over -- the term given to the agent, or the
  moment of the end if later, plus the length of that term (``app.settle``).

A row ends once, by the agent's status asked after it was opened (the gate
of DM-319, fork 6): ``approved`` -- the payment is paid; ``unpaid`` -- the agent
says the payment is not paid; ``unknown`` -- the agent has no such order (a
``control`` row only; a ``callback`` row stays: a signed success and "no
such order" contradict, a person looks). Nothing else ends it.

A table of its own, not a column of ``payments`` (the gate, fork 1): the wall
that keeps a payment's row unchanged but for its status
(``velpay_money_unchanged``, 0002) takes no exception for a field that is not
money, and the journal of statuses holds changes of a status, which this is
not. The database keeps the promise, not the code alone:

* an UPDATE may only end an open row -- ``ended_at`` and ``ended_by`` from
  NULL, nothing else changed (``velpay_ask_ends``);
* a DELETE only after the term of keeping of the invoice
  (``velpay_money_delete``, which reads ``invoice_id``); a TRUNCATE never;
* one open row of a kind to a payment (``ix_payment_asks_payment_id``, unique
  and partial): a callback twice opens one row.

``ix_payment_asks_due_at`` -- ``(due_at, id)`` of the open rows: the walk of
the reconciliation (``_DUE_ASKS``) and its cursor are the index's order.
Nothing of a person is in it.

``downgrade`` drops it: there is no live payment yet (TZ 15.1).
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UPGRADE = (
    """
CREATE TABLE payment_asks (
    id bigint GENERATED ALWAYS AS IDENTITY,
    payment_id uuid NOT NULL,
    invoice_id uuid NOT NULL,
    kind text NOT NULL,
    due_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone NOT NULL,
    ended_at timestamp with time zone,
    ended_by text,
    CONSTRAINT pk_payment_asks PRIMARY KEY (id),
    CONSTRAINT fk_payment_asks_payment_id FOREIGN KEY (payment_id)
        REFERENCES payments (id),
    CONSTRAINT fk_payment_asks_invoice_id FOREIGN KEY (invoice_id)
        REFERENCES invoices (id),
    CONSTRAINT ck_payment_asks_kind CHECK (kind IN ('callback', 'control')),
    CONSTRAINT ck_payment_asks_ended CHECK (
        (ended_at IS NULL) = (ended_by IS NULL)
        AND (ended_by IS NULL OR ended_by IN ('approved', 'unpaid', 'unknown'))
    )
)
""",
    "CREATE UNIQUE INDEX ix_payment_asks_payment_id ON payment_asks"
    " (payment_id, kind) WHERE ended_at IS NULL",
    "CREATE INDEX ix_payment_asks_due_at ON payment_asks (due_at, id)"
    " WHERE ended_at IS NULL",
    "CREATE INDEX ix_payment_asks_invoice_id ON payment_asks (invoice_id)",
    """
CREATE FUNCTION velpay_ask_ends() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.ended_at IS NOT NULL OR NEW.ended_at IS NULL
       OR (to_jsonb(NEW) - ARRAY['ended_at', 'ended_by'])
          IS DISTINCT FROM (to_jsonb(OLD) - ARRAY['ended_at', 'ended_by']) THEN
        RAISE EXCEPTION 'an ask of a payment only ends, and once'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$
""",
    """
CREATE TRIGGER payment_asks_end BEFORE UPDATE ON payment_asks
    FOR EACH ROW EXECUTE FUNCTION velpay_ask_ends()
""",
    """
CREATE TRIGGER payment_asks_delete BEFORE DELETE ON payment_asks
    FOR EACH ROW EXECUTE FUNCTION velpay_money_delete()
""",
    """
CREATE TRIGGER payment_asks_no_truncate BEFORE TRUNCATE ON payment_asks
    FOR EACH STATEMENT EXECUTE FUNCTION velpay_refuse()
""",
)


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE payment_asks")
    op.execute("DROP FUNCTION velpay_ask_ends()")
