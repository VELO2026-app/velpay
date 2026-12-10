"""What a payment came to, applied: the one function of an outcome (DM-260).

The agent's callback, the reconciliation and the expiry of an attempt all
call ``settle``; nothing else moves a payment to its end or an invoice to
``paid``. It writes within the caller's transaction and never commits, in the
order of locks of app/models.py: the invoice (through the payment's
``invoice_id``) -> the payment -> (its action, read only) -> the journal ->
the feed.

Under the locks it decides by the outcome, the payment's status and the
invoice's (the grid of the gate of DM-260):

* ``approved`` -- the payment to ``approved``; the invoice ``open`` or
  ``expired`` to ``paid`` with ``invoice.paid`` (a late payment is paid,
  always -- TZ 9.6), an invoice already ``paid`` stays and the fact is
  ``invoice.overpaid`` (contract 5.2). An unpaid end may still become
  ``approved``: the money was taken.
* ``declined``, ``cancelled``, ``expired``, ``failed`` -- the payment to it
  with ``invoice.attempt_failed`` and its code (``CODES``).
* ``pending`` -- a payment still ``created`` to ``pending``; else nothing.
* ``Unknown`` (the agent has no such order) and ``OrderOdd`` (the agent's
  answer of the order is not of its form, and its ``probe`` is: DM-281) --
  no answer in form: nothing before the order's term at the agent has
  passed; after it a ``pending`` payment is ``expired`` (``attempt_expired``),
  one still ``created`` ``failed`` (``agent_unavailable``). The term is the
  one given to the agent (DM-282): the action's ``expires_at``, or with no
  action, ``created_at`` and the connection's ``attempt.lifetime_s`` of now
  -- one term for one notion, as the page's live attempt (DM-281).

A payment still ``created`` -- the agent answered before the page moved it
to ``pending`` -- goes ``created -> pending -> <end>``, two journal rows in
one transaction. An outcome already applied, or one the table of
transitions does not allow from where the payment is, writes nothing: a
repeat of a callback, the callback and the reconciliation of one payment --
one transition.

A verdict whose amount, currency or connection is not the payment's writes
nothing (``MISMATCH``): the caller does not take it. The facts carry the
invoice's amount and currency, never the amount charged (contract 5.4).
"""

import logging
import uuid
from datetime import datetime, timedelta
from typing import Final, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.agents.interface import OrderOdd, Unknown, Verified
from app.ledger import append_fact, transition
from app.models import allowed

logger = logging.getLogger(__name__)

Settled = Literal["applied", "kept", "unknown_payment", "mismatch"]
"""``applied`` -- something was written; ``kept`` -- nothing to write (a
repeat, an outcome the table does not allow, too early to expire);
``unknown_payment`` -- no such payment; ``mismatch`` -- the verdict is not
the payment's."""

CODES: Final = {
    "declined": "declined",
    "cancelled": "cancelled",
    "expired": "attempt_expired",
    "failed": "declined",
}
"""The code of ``invoice.attempt_failed`` for an unpaid end (contract 6): the
agent's ``failed`` is its own answer, so ``declined``; ``agent_unavailable``
is velpay's own call failing."""

_INVOICE_OF = text("SELECT invoice_id FROM payments WHERE id = :id")
_INVOICE = text(
    "SELECT key, amount, currency, status FROM invoices WHERE id = :id FOR UPDATE"
)
_PAYMENT = text(
    "SELECT connection, charge, currency, status, created_at FROM payments"
    " WHERE id = :id FOR UPDATE"
)
_EXPIRES = text("SELECT expires_at FROM payment_actions WHERE payment_id = :id")


async def settle(
    conn: AsyncConnection,
    payment_id: uuid.UUID,
    outcome: Verified | Unknown | OrderOdd,
    connection: str,
    lifetime_s: int,
    at: datetime,
) -> Settled:
    """Apply ``outcome`` of the payment ``payment_id`` of ``connection``."""
    invoice_id = (
        await conn.execute(_INVOICE_OF, {"id": payment_id})
    ).scalar_one_or_none()
    if invoice_id is None:
        return "unknown_payment"
    invoice = (await conn.execute(_INVOICE, {"id": invoice_id})).one()
    payment = (await conn.execute(_PAYMENT, {"id": payment_id})).one()
    if payment.connection != connection:
        return "mismatch"
    status: str = payment.status

    async def move(after: str) -> None:
        nonlocal status
        await transition(conn, "payment", payment_id, invoice_id, status, after, at)
        status = after

    if isinstance(outcome, (Unknown, OrderOdd)):
        found = await conn.execute(_EXPIRES, {"id": payment_id})
        expires = found.scalar_one_or_none()
        if expires is None:
            expires = payment.created_at + timedelta(seconds=lifetime_s)
        if expires > at:
            return "kept"
        if status == "pending":
            await move("expired")
            code = "attempt_expired"
        elif status == "created":
            await move("failed")
            code = "agent_unavailable"
        else:
            return "kept"
        await append_fact(
            conn, "invoice.attempt_failed", invoice.key, {"code": code}, at
        )
        return "applied"

    if outcome.amount != payment.charge or outcome.currency != payment.currency:
        return "mismatch"
    result = outcome.result
    if result == "pending":
        if status != "created":
            return "kept"
        await move("pending")
        return "applied"
    if status == result:
        return "kept"
    origin = "pending" if status == "created" else status
    if not allowed("payment", origin, result):
        logger.warning(
            "payment %s is %s: %s is not taken",
            payment_id,
            status,
            result,
            extra={
                "event": "payment.outcome_ignored",
                "ctx": {"payment": str(payment_id), "status": status, "result": result},
            },
        )
        return "kept"
    if status == "created":
        await move("pending")
    await move(result)
    if result != "approved":
        await append_fact(
            conn, "invoice.attempt_failed", invoice.key, {"code": CODES[result]}, at
        )
        return "applied"
    money = {"amount": invoice.amount, "currency": invoice.currency}
    if invoice.status == "paid":
        await append_fact(
            conn,
            "invoice.overpaid",
            invoice.key,
            {**money, "payment": str(payment_id)},
            at,
        )
        return "applied"
    await transition(
        conn, "invoice", invoice_id, invoice_id, invoice.status, "paid", at
    )
    await append_fact(conn, "invoice.paid", invoice.key, money, at)
    return "applied"
