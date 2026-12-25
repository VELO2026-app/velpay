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
  ``approved`` -- the money was taken (DM-256) -- but only by the agent's
  status asked after that end was written (DM-288): ``asked_at``, the moment
  the agent's status was asked, later than the payment's
  ``status_changed_at``. A callback is a message of a past event, sent once
  (TZ 13.2, v0.16); a refund or a void after it changes the present, not the
  message. So an ``approved`` over an unpaid end with no such ``asked_at``
  -- a callback, or an answer of the reconciliation asked before the end --
  writes nothing and is ``confirm``: the callback opens an ask and asks the
  agent now (``app.payments``); the reconciliation lets it go -- the asks
  of the payment are asked in their turn. Paid, by any path, every open ask
  of the payment ends (``approved``).
* ``declined``, ``cancelled``, ``expired``, ``failed`` -- the payment to it
  with ``invoice.attempt_failed`` and its code (``CODES``), and a ``control``
  ask opened (``open_control``).
* the asks (DM-319, migration 0006): an answer of the agent asked after an
  ask was opened ends it -- an unpaid end of a payment already at an unpaid
  end ends every one (``unpaid``); ``Unknown`` of such a payment ends the
  ``control`` ones (``unknown``) and leaves a ``callback`` one open: a signed
  success and "no such order" contradict -- ``contradicted``, logged by who
  asked as an error (``payment.ask_contradicted``, DM-413). ``pending``,
  ``OrderOdd``, a mismatch end none.
* ``pending`` -- a payment still ``created`` to ``pending``; else nothing.
* ``Unknown`` (the agent has no such order) -- nothing before the order's
  term at the agent has passed; after it a ``pending`` payment is
  ``expired`` (``attempt_expired``), one still ``created`` ``failed``
  (``agent_unavailable``), a ``control`` ask opened. The term is the one
  given to the agent (DM-282):
  the action's ``expires_at``, or with no action, ``created_at`` and the
  connection's ``attempt.lifetime_s`` of now -- one term for one notion, as
  the page's live attempt (DM-281).
* ``OrderOdd`` (the agent's answer of the order is not of its form, and its
  ``probe`` is: DM-281) never closes a payment (DM-314; TZ 10.9: none is
  closed unpaid without the agent's last answer understood -- an odd status
  may be a new final "paid", and the agent does not send its callback
  again, TZ 13.2). Nothing is written; past the term of the order, of a
  payment still ``created`` or ``pending``, it is ``overdue`` -- the
  reconciliation counts it for ``/health`` and asks it on.

A payment still ``created`` -- the agent answered before the page moved it
to ``pending`` -- goes ``created -> pending -> <end>``, two journal rows in
one transaction. An outcome already applied, or one the table of
transitions does not allow from where the payment is, writes nothing: a
repeat of a callback, the callback and the reconciliation of one payment --
one transition.

* ``NotAsked`` (the adapter needs the agent's id of the order, the payment
  has none: DM-369) -- as ``OrderOdd``: closes nothing, ``overdue`` past the
  term of a payment still started.

A verdict that names another order of the agent than the one kept at the
payment (``agent_order``, DM-369) is not of the payment, whatever it says --
``mismatch`` before its status and its amount are read: an ``approved`` of
another order over a paid payment may be a second charge, never a silent
repeat. With no id kept -- a callback before the agent's answer to the
creation is written, an agent with none -- nothing is compared, and the id
of the verdict is not written.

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

from app.agents.interface import NotAsked, OrderOdd, Unknown, Verified
from app.ledger import append_fact, end_asks, open_ask, transition
from app.models import ASK_KINDS, UNPAID, allowed

logger = logging.getLogger(__name__)

Settled = Literal[
    "applied",
    "kept",
    "unknown_payment",
    "mismatch",
    "confirm",
    "overdue",
    "contradicted",
]
"""``applied`` -- something was written; ``kept`` -- nothing to write (a
repeat, an outcome the table does not allow, too early to expire);
``overdue`` -- an ``OrderOdd`` or a ``NotAsked`` past the order's term, the
payment still started: nothing written (DM-314, DM-369);
``contradicted`` -- the agent has no order whose signed success came by a
callback, its ask left open: of the payment nothing written (DM-413);
``unknown_payment`` -- no such payment; ``mismatch`` -- the verdict is not
the payment's; ``confirm`` -- an ``approved`` over an unpaid end not asked of
the agent after that end: nothing written (DM-288)."""

CODES: Final = {
    "declined": "declined",
    "cancelled": "cancelled",
    "expired": "attempt_expired",
    "failed": "declined",
}
"""The code of an unpaid end, of its fact ``invoice.attempt_failed`` (contract
6) and of the page of that attempt (``app.attempt``), one table: the
agent's ``failed`` is its own answer, so ``declined``; ``agent_unavailable``
is velpay's own call failing."""

_INVOICE_OF = text("SELECT invoice_id FROM payments WHERE id = :id")
_INVOICE = text(
    "SELECT key, amount, currency, status FROM invoices WHERE id = :id FOR UPDATE"
)
_PAYMENT = text(
    "SELECT connection, charge, currency, status, status_changed_at, created_at,"
    " agent_order"
    " FROM payments WHERE id = :id FOR UPDATE"
)
_EXPIRES = text("SELECT expires_at FROM payment_actions WHERE payment_id = :id")
_CALLBACK_OPEN = text(
    "SELECT count(*) FROM payment_asks WHERE payment_id = :id"
    " AND kind = 'callback' AND ended_at IS NULL AND created_at < :asked_at"
)


async def _term(
    conn: AsyncConnection, payment_id: uuid.UUID, created_at: datetime, lifetime_s: int
) -> datetime:
    """The order's term at the agent (DM-282): the action's ``expires_at``,
    or with no action, ``created_at`` and ``lifetime_s`` of now."""
    found = await conn.execute(_EXPIRES, {"id": payment_id})
    expires: datetime | None = found.scalar_one_or_none()
    return expires or created_at + timedelta(seconds=lifetime_s)


async def open_control(
    conn: AsyncConnection,
    payment_id: uuid.UUID,
    created_at: datetime,
    lifetime_s: int,
    at: datetime,
) -> None:
    """The ``control`` ask of a payment the caller holds locked and moves to
    an unpaid end at ``at`` (DM-319, the gate's fork 4): due when the agent's
    form of the attempt is surely over -- the order's term, or ``at`` if
    later, plus the length of that term (the term given to the agent, from
    the payment's ``created_at``): no key of its own, the connection's
    ``attempt.lifetime_s`` gives both."""
    term = await _term(conn, payment_id, created_at, lifetime_s)
    due = max(term, at) + (term - created_at)
    if await open_ask(conn, payment_id=payment_id, kind="control", due_at=due, at=at):
        _opened(payment_id, "control")


def opened_callback(payment_id: uuid.UUID) -> None:
    """The line of a ``callback`` ask opened (``app.payments``)."""
    _opened(payment_id, "callback")


def log_contradicted(payment_id: uuid.UUID, connection: str) -> None:
    """The line of ``contradicted``: the callback writes it each time, the
    reconciliation, which finds it on every round, not (``app.reconcile``)."""
    logger.error(
        "payment %s: a signed success, and the agent has no such order",
        payment_id,
        extra={
            "event": "payment.ask_contradicted",
            "ctx": {"payment": str(payment_id), "connection": connection},
        },
    )


def _opened(payment_id: uuid.UUID, kind: str) -> None:
    logger.info(
        "payment %s: an ask (%s) is open",
        payment_id,
        kind,
        extra={
            "event": "payment.ask_opened",
            "ctx": {"payment": str(payment_id), "kind": kind},
        },
    )


async def _end(
    conn: AsyncConnection,
    payment_id: uuid.UUID,
    by: str,
    kinds: tuple[str, ...],
    asked_at: datetime | None,
    at: datetime,
) -> None:
    for kind in await end_asks(
        conn, payment_id=payment_id, by=by, kinds=kinds, asked_at=asked_at, at=at
    ):
        logger.info(
            "payment %s: an ask (%s) ended: %s",
            payment_id,
            kind,
            by,
            extra={
                "event": "payment.ask_ended",
                "ctx": {"payment": str(payment_id), "kind": kind, "by": by},
            },
        )


def _ignored(
    payment_id: uuid.UUID, status: str, result: str, *, same: bool, allowed: bool
) -> None:
    """The line of an outcome the payment's status does not take: a move the
    table does not allow -- a refund of a paid payment, TZ 13.3 -- or any
    whose amount or currency is not the payment's (DM-280: ``amount``
    ``differs``, no number); a repeat of the same amount says nothing, as
    before."""
    if same and allowed:
        return
    ctx = {"payment": str(payment_id), "status": status, "result": result}
    if not same:
        ctx["amount"] = "differs"
    logger.warning(
        "payment %s is %s: %s is not taken",
        payment_id,
        status,
        result,
        extra={"event": "payment.outcome_ignored", "ctx": ctx},
    )


async def settle(
    conn: AsyncConnection,
    payment_id: uuid.UUID,
    outcome: Verified | Unknown | OrderOdd | NotAsked,
    connection: str,
    lifetime_s: int,
    at: datetime,
    asked_at: datetime | None = None,
) -> Settled:
    """Apply ``outcome`` of the payment ``payment_id`` of ``connection``;
    ``asked_at`` -- when the agent's status that gave ``outcome`` was asked,
    ``None`` for a callback."""
    invoice_id = (
        await conn.execute(_INVOICE_OF, {"id": payment_id})
    ).scalar_one_or_none()
    if invoice_id is None:
        return "unknown_payment"
    invoice = (await conn.execute(_INVOICE, {"id": invoice_id})).one()
    payment = (await conn.execute(_PAYMENT, {"id": payment_id})).one()
    if payment.connection != connection:
        return "mismatch"
    if (
        isinstance(outcome, Verified)
        and None not in (outcome.agent_order, payment.agent_order)
        and outcome.agent_order != payment.agent_order
    ):
        return "mismatch"
    status: str = payment.status

    async def move(after: str) -> None:
        nonlocal status
        await transition(conn, "payment", payment_id, invoice_id, status, after, at)
        status = after

    if isinstance(outcome, Unknown) and asked_at is not None and status in UNPAID:
        await _end(conn, payment_id, "unknown", ("control",), asked_at, at)
        found = await conn.execute(
            _CALLBACK_OPEN, {"id": payment_id, "asked_at": asked_at}
        )
        return "contradicted" if found.scalar_one() else "kept"
    if isinstance(outcome, (Unknown, OrderOdd, NotAsked)):
        expires = await _term(conn, payment_id, payment.created_at, lifetime_s)
        if expires > at:
            return "kept"
        if not isinstance(outcome, Unknown):
            return "overdue" if status in ("created", "pending") else "kept"
        if status == "pending":
            after, code = "expired", "attempt_expired"
        elif status == "created":
            after, code = "failed", "agent_unavailable"
        else:
            return "kept"
        await open_control(conn, payment_id, payment.created_at, lifetime_s, at)
        await move(after)
        await append_fact(
            conn, "invoice.attempt_failed", invoice.key, {"code": code}, at
        )
        return "applied"

    result = outcome.result
    same = outcome.amount == payment.charge and outcome.currency == payment.currency
    asks_end = asked_at is not None and status in UNPAID and result in UNPAID
    repeat = status == result or (result == "pending" and status != "created")
    origin = "pending" if status == "created" else status
    taken = repeat or result == "pending" or allowed("payment", origin, result)
    # What the outcome cannot change is kept before its amount is compared
    # (DM-280): nothing is written of it whatever the amount -- a refund of
    # part of a paid payment is not a mismatch. An answer that ends the asks
    # changes them: compared first (TZ 10.9, an answer understood).
    if not asks_end and (repeat or not taken):
        _ignored(payment_id, status, result, same=same, allowed=taken)
        return "kept"
    if not same:
        return "mismatch"
    if asks_end:
        await _end(conn, payment_id, "unpaid", ASK_KINDS, asked_at, at)
    if repeat:
        return "kept"
    if not taken:
        _ignored(payment_id, status, result, same=same, allowed=taken)
        return "kept"
    if result == "pending":
        await move("pending")
        return "applied"
    if (
        result == "approved"
        and status in UNPAID
        and (asked_at is None or asked_at <= payment.status_changed_at)
    ):
        return "confirm"
    if result == "approved":
        await _end(conn, payment_id, "approved", ASK_KINDS, None, at)
    else:
        await open_control(conn, payment_id, payment.created_at, lifetime_s, at)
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
