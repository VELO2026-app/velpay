"""An attempt to pay and the agent's callback (DM-260).

``POST /v1/page/payment`` ``{"token", "channel"}`` -- velpay's page starts an
attempt through a channel the human chose. Its form is velpay's, for the
page (DM-261), not the contract's for products:

* 200 -- ``{"payment": "<id>", "action": {"kind", "params", "url"}}``: the
  payment is at the agent; the page opens the agent's form as ``action``
  says -- a new attempt's, or the one of a live attempt of the same channel.
  Of an ``embedded`` one ``params`` is ``{"attempt": "<key>"}``: what opens
  the agent's form is given to the document of the form alone, by that key
  (``app.attempt``, DM-411);
* 422 -- ``{"code": "<code>"}``: the codes of ``POST /v1/page/invoice``
  (DM-257: ``bad_signature``, ``bad_invoice``, ``expired``, ``already_paid``,
  ``bad_currency``, ``no_method``, ``key_conflict``), ``no_method`` for a
  channel not offered for the amount now, ``attempt_open`` while a live
  attempt of the same channel is being opened at the agent,
  ``too_many_attempts`` when the invoice has ``MAX_ACTIVE_ATTEMPTS`` live
  attempts already (contract 6, v0.15; DM-278, DM-281), and
  ``agent_unavailable`` when the agent could not be reached -- or, the page's
  alone (contract 6, v0.17; DM-315), when the connection has taken its
  ``attempt.per_minute`` new orders in the last 60 seconds: no payment, no
  call, no fact, the counter of health untouched, a line
  ``connection.throttled`` (``app.state.ThrottleLog``);
* 429 -- over the bound of the invoice's requests (``app.page_limit``,
  DM-419), before any connection to the database.

A live attempt (DM-281) is one ``created`` or ``pending``, on a connection
available now, whose order still lives at the agent: until its action's
``expires_at`` -- the term given to the agent with it -- or, with no action
yet, until its ``created_at`` and the connection's ``attempt.lifetime_s`` of
now. An attempt on a connection down, removed or past its term holds no
place: the invoice is never locked by the state of the connections.

One live attempt to a channel (owner, 2026-12-10). A choice of the channel
of a live attempt whose action is kept, for the same amount charged, answers
with that attempt and its action: nothing written, the agent not called --
a reload or a "back" spends nothing. A live attempt of the channel with no
action, younger than the connection's timeout of ``create_payment``, is
being opened: ``attempt_open``, no second order. Older, it never reached the
page (the request broke between its transactions): it holds no channel, and
its place only while it lives. A live attempt charged otherwise (the fee or
the limits changed) is not the human's total any more: a new attempt.

The body is read strictly (``app.strict_json``): not JSON, a key twice,
nesting too deep -- ``bad_signature``, as any body not of the form; the token
is checked before a transaction is opened (``app.invoices.check``).

Two transactions and the agent's call between them, never under a lock:

1. the token is taken as by the page (``app.invoices.check``, then
   ``app.invoices.accept``, the invoice held); an invoice not ``open`` is its
   code; the channel must be among the quotes; under the invoice's lock its
   live attempts are read with their actions: one of the channel answers as
   above; ``MAX_ACTIVE_ATTEMPTS`` live already is ``too_many_attempts``,
   nothing written -- an attempt is a call to the merchant's agent, and the
   page is open to anyone holding the token; then the new orders of the
   connection in the last 60 seconds are counted under its lock of orders
   (``app.ledger.orders_of``, DM-315) -- as many as its ``per_minute`` is
   ``agent_unavailable``, nothing written: a token is cheap, the merchant's
   standing with its agent is not; the payment is written
   ``created`` with the amount charged, the fee and the currency of now, at
   the moment read under these locks (DM-331: the wait for the pool and for
   the invoice is before it, the call right after the commit -- the window
   of ``attempt_open`` and the terms run from it, not from the request's
   start) -- and with it the fields of the request to the agent the row
   does not hold (``request``, DM-370: a creation repeated later is the same
   request, whatever the configuration by then) -- committed, so a callback
   that comes at once finds it;
2. ``create_payment`` through the boundary -- the item's name is the
   Brand's ``item_name`` in the invoice's language (TZ 13.12, DM-262), or
   the neutral one where the Brand has a gap (``Brand.item_name``, DM-292);
3. at the moment the boundary answered (or failed), the invoice, then the
   payment, held: the action is written whatever the status by then (a
   callback may have come first: the action is still what the page was
   told; DM-281), and with it the agent's own id of the order, if it gave
   one (``agent_order``, DM-369; the other writer is the reconciliation,
   for an answer lost: DM-370). An id
   another payment of the connection has already is no order of this one: the
   page gets no form, an error (``payment.agent_order_taken``), and the
   attempt goes on as with a call failed; still ``created`` -- ``pending``,
   or ``failed`` with
   ``invoice.attempt_failed agent_unavailable`` and a ``control`` ask
   (``app.settle.open_control``, DM-319) when the call failed; no longer
   ``created`` -- no transition.

A failure of the database in the third step is its line
(``payment.attempt_not_kept``: the connection, the payment, the kind of the
error) and ``AttemptNotKeptError``, a 500 as before (DM-373): the text of the
database's own error may hold the row it refused -- the address of the
agent's page -- and never goes to the log.

The page never moves a payment to an end of the agent's or an invoice to
``paid`` or ``expired``: only ``created``, ``pending`` and ``failed`` of its
own call (TZ 5.7).

``POST /v1/callback/{connection}`` -- the agent's callback, on the public
domain of the page (``VELPAY_PUBLIC_URL``; the agent is outside). The
connection's adapter checks it through the boundary; a verified one goes to
``app.settle.settle`` and is committed before the agent is told it is taken
(``callback_reply``). A finishing connection's callback (switched off, its
secrets still given: DM-285) goes the same way: the switch stops new
payments, not the end of the started ones. Anything velpay does not take --
a connection with no adapter or unknown, a refusal (``unconfirmed`` -- no
signature that holds, whatever the body; ``form`` -- confirmed, not of the
agent's form: DM-278), a verdict whose amount, currency or connection is
not the payment's, or that names another order of the agent than the
payment's (DM-369) (``callback.mismatch``, an error), a failure of the database or no
connection left in the pool -- velpay answers itself ``503`` with no
body: not taken. The agent does not send a callback again, on a ``503`` nor
after ``accept`` (TZ 13.2, v0.16): a started payment is finished by the
reconciliation (TZ 10.9). A verified callback of no payment of velpay is
taken (``callback.unknown_payment``): a payment deleted after its term, or a
row the database lost -- so an ``approved`` one is a warning, the only trace
of its money; any other is for the record (DM-370). A callback the adapter
confirms as of no payment of velpay (``NotOurs``, DM-370: another kind of
event, an order of another site of the merchant) is taken with the adapter's
reply, ``ignored``: its line alone, nothing written, no counter moved. Both
come only after the signature holds: nobody outside makes them.

An ``approved`` over an unpaid end of the payment (``settle`` answers
``confirm``, nothing written: DM-288) is a message of the past -- a refund
or a void may have come after it. In the same transaction velpay opens the
payment's ``callback`` ask (DM-319, migration 0006): the promise to ask the
agent until it answers in a way velpay understands -- the reconciliation
asks it every step it is due (``app.reconcile``), so the money is not lost
when the agent does not send the callback again. The ask committed, velpay
asks the agent's present status (``status``, through the boundary, outside
any transaction) and settles that answer, asked after the end was written:

* ``approved`` -- a late payment, paid (TZ 9.6), the ask ended: taken;
* an unpaid end -- the payment is not paid now (refunded, voided, declined):
  the outcome is what was written already, the ask ended, the callback taken
  and logged (``callback.superseded``);
* anything else -- the call failed, ``pending``, ``Unknown`` (a
  contradiction, an error: ``app.settle``), ``OrderOdd``, ``NotAsked`` (the
  agent's id of the order is not kept: DM-369), an amount or a
  currency not the payment's, a question not later than the end by velpay's
  clock (a clock set back), a failure of the database -- the ask stays and
  the callback is taken all the same (the gate of DM-319, fork 3): velpay
  has promised to finish it. Only an ask that could not be written is
  ``503``: the ``control`` ask of the unpaid end (``app.settle``) asks the
  agent once more after the term, whatever came of the callback.

Each callback is one line of the log (``callback.received``): the
connection, the verdict and the sha256 of the body (TZ 10.13) -- but of the
refusals anybody makes without a pause one a minute of a kind, with their
number (``app.callback_refusals``, DM-419). The body
itself, and whatever of the payer it carries, is never stored nor logged.
"""

import hashlib
import logging
import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Final, NamedTuple

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app import strict_json
from app.agents.boundary import NOT_TAKEN, ConnectionFailedError
from app.agents.interface import (
    CallbackRefused,
    NotAsked,
    NotOurs,
    OrderOdd,
    RawReply,
    RawRequest,
    Verified,
)
from app.attempt import attempt_key
from app.invoices import Invoice, RefusalError, accept, check
from app.ledger import (
    Asked,
    agent_order_of,
    append_fact,
    create_payment,
    open_ask,
    orders_of,
    payment_request,
    transition,
    write_action,
    write_agent_order,
)
from app.settle import log_contradicted, open_control, opened_callback, settle
from app.state import PageState, refused

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_ACTIVE_ATTEMPTS: Final = 3
"""The live attempts of one invoice at most (contract 6, v0.15): not a rule
of money -- a bound on calls to the merchant's agent from a page anyone
holding the token may open."""

_INVOICE_ID = text("SELECT id FROM invoices WHERE key = :key")
_OPEN_ATTEMPTS = text(
    "SELECT p.id, p.channel, p.connection, p.charge, p.created_at,"
    " a.kind, a.url, a.params, a.expires_at"
    " FROM payments p LEFT JOIN payment_actions a ON a.payment_id = p.id"
    " WHERE p.invoice_id = :id AND p.status IN ('created', 'pending')"
    " AND p.connection = ANY(:available) ORDER BY p.created_at, p.id"
)


class AttemptNotKeptError(Exception):
    """The database failed after the agent's call; no word of its error."""


class _Open(NamedTuple):
    """An attempt ``created`` or ``pending`` on a connection available, with
    its action if it has one (``_OPEN_ATTEMPTS``)."""

    id: uuid.UUID
    channel: str
    connection: str
    charge: int
    created_at: datetime
    kind: str | None
    url: str | None
    params: dict[str, JsonValue] | None
    expires_at: datetime | None


_HOLD_INVOICE = text("SELECT key FROM invoices WHERE id = :id FOR UPDATE")
_HOLD_PAYMENT = text("SELECT status FROM payments WHERE id = :id FOR UPDATE")


def _action(
    state: PageState,
    invoice: Invoice,
    payment: str,
    kind: str,
    params: Mapping[str, JsonValue],
    url: str | None,
) -> JSONResponse:
    if kind == "embedded":
        key = attempt_key(payment, invoice.lang, invoice.key, state.secret)
        params = {"attempt": key}
    return JSONResponse(
        {
            "payment": payment,
            "action": {"kind": kind, "params": dict(params), "url": url},
        }
    )


@router.post("/v1/page/payment")
async def page_payment(request: Request) -> JSONResponse:
    """An attempt of the channel the human chose (the module's docstring).

    The page asks again on any failure of this request -- the network, an
    error, an answer not of its form -- by the person's press of the same
    channel (DM-286): a live attempt with its action answers with it, one
    without, younger than the timeout of ``create_payment``, is
    ``attempt_open`` (``_opening``).

    KNOWN CEILING -- a second order after the database failed between the
    agent's call and the write of its action.
    1. Mechanics: step 2 created the order at the agent, step 3 failed on the
       database (or the process ended between them): the page gets an error,
       the payment stays ``created`` with no action. The window of
       ``attempt_open`` (``_opening``) holds the channel for the timeout of
       ``create_payment``; a press after it is a new attempt and a second
       order at the agent. No money is taken twice: the first order's address
       never reached the person, no field of the client went to the agent,
       and the reconciliation ends the orphan by the agent's answer, or with
       its term when the agent has no such order (DM-282; an odd answer ends
       nothing, DM-314). An agent that knows its orders by its own id alone
       lost it with the write: the reconciliation has the creation repeated,
       and then asks by the id (DM-370, ``app.reconcile``).
    2. Status: acknowledged by design.
    3. Task: none -- the path needs a failure of velpay's own database
       between the call and the write; nothing outside can make it (owner,
       gate of DM-286).
    4. Trigger: ``reconcile.order_odd_overdue``, or an ``attempt_expired``
       of an attempt with no action, on the stand or in production.
    5. Agreed fix: none agreed yet -- the trigger brings it to the owner.
    6. Rejected (DM-281): an attempt with no action holding its channel until
       its term -- a request broken before the agent's call would lock the
       channel for the whole lifetime of an attempt.
    """
    state: PageState = request.app.state.page
    try:
        body: object = strict_json.loads(await request.body())
    except ValueError:  # not JSON, a key twice, nested too deep
        return refused("bad_signature")
    if (
        not isinstance(body, dict)
        or set(body) != {"token", "channel"}
        or not isinstance(body["channel"], str)
    ):
        return refused("bad_signature")
    at = state.clock()
    try:
        invoice = check(body["token"], state.secret, at)
    except RefusalError as refusal:
        return refused(refusal.code)  # before any connection (DM-278)
    over = state.limits.invoice(request, invoice.key)
    if over is not None:
        return over
    available = state.connections.available()
    try:
        async with state.engine.begin() as conn:
            outcome = await accept(conn, invoice, state.active.profile, available, at)
            if outcome.code is not None:
                return refused(outcome.code)
            invoice_id = (
                await conn.execute(_INVOICE_ID, {"key": outcome.invoice.key})
            ).scalar_one()
            chosen = [q for q in outcome.channels if q.channel.id == body["channel"]]
            if not chosen:
                return refused("no_method")
            quote = chosen[0]
            found = await conn.execute(
                _OPEN_ATTEMPTS, {"id": invoice_id, "available": sorted(available)}
            )
            live = [row for row in map(_Open._make, found) if _lives(state, row, at)]
            for row in live:
                if row.channel != quote.channel.id:
                    continue
                if row.kind is not None and row.charge == quote.charge:
                    return _action(
                        state,
                        invoice,
                        str(row.id),
                        row.kind,
                        row.params or {},
                        row.url,
                    )
                if row.kind is None and _opening(state, row, at):
                    return refused("attempt_open")
            if len(live) >= MAX_ACTIVE_ATTEMPTS:
                return refused("too_many_attempts")
            through = quote.channel.connection
            orders = await orders_of(conn, through, at)
            limit = state.per_minute(through)
            if orders >= limit:
                state.throttle.refused(through, orders, limit, at)
                return refused("agent_unavailable")
            # The moment of the attempt, read under every lock of this
            # transaction (DM-331): the wait for the pool and for the
            # invoice is behind it, the agent's call right after the commit.
            # The window of ``attempt_open``, the term of an attempt with no
            # action and the term of its action are counted from it.
            called = state.clock()
            fields = Asked(
                method=quote.channel.method,
                lang=outcome.invoice.lang,
                item_name=state.brand.item_name(outcome.invoice.lang),
                callback_url=f"{state.public_url}v1/callback/{through}",
                lifetime_s=state.lifetime_s(through),
            )
            payment_id = await create_payment(
                conn,
                invoice_id=invoice_id,
                channel=quote.channel.id,
                connection=through,
                charge=quote.charge,
                fee=quote.fee,
                currency=state.active.profile.currency,
                at=called,
                request=fields,
            )
    except RefusalError as refusal:
        return refused(refusal.code)

    ident = quote.channel.connection
    wanted = payment_request(
        payment_id, quote.charge, state.active.profile.currency, called, fields
    )
    try:
        action = await state.connections.create_payment(ident, wanted)
    except ConnectionFailedError:
        action = None
    # The moment of the agent's answer, or of its failure -- the call may take
    # up to its timeout: the transition and its fact happened now, not at
    # ``at`` before the call (DM-277).
    done = state.clock()

    try:
        async with state.engine.begin() as conn:
            key = (await conn.execute(_HOLD_INVOICE, {"id": invoice_id})).scalar_one()
            status = (
                await conn.execute(_HOLD_PAYMENT, {"id": payment_id})
            ).scalar_one()
            order = None if action is None else action.agent_order
            if order is not None and not await write_agent_order(
                conn, payment_id, order
            ):
                logger.error(
                    "the agent gave payment %s the order of another payment",
                    payment_id,
                    extra={
                        "event": "payment.agent_order_taken",
                        "ctx": {
                            "connection": ident,
                            "payment": str(payment_id),
                            "agent_order": order,
                        },
                    },
                )
                action = None
            if action is not None:
                await write_action(
                    conn,
                    payment_id=payment_id,
                    invoice_id=invoice_id,
                    kind=action.kind,
                    url=action.url,
                    params=action.params,
                    expires_at=called + timedelta(seconds=wanted.lifetime_s),
                    at=done,
                )
            if status == "created":
                after = "pending" if action is not None else "failed"
                await transition(
                    conn, "payment", payment_id, invoice_id, "created", after, done
                )
                if action is None:
                    await open_control(
                        conn, payment_id, called, wanted.lifetime_s, done
                    )
                    await append_fact(
                        conn,
                        "invoice.attempt_failed",
                        key,
                        {"code": "agent_unavailable"},
                        done,
                    )
    except (DBAPIError, OSError, PoolTimeoutError) as error:
        kind = type(error).__name__
        logger.error(
            "payment %s: the database failed after the agent's call (%s)",
            payment_id,
            kind,
            extra={
                "event": "payment.attempt_not_kept",
                "ctx": {
                    "connection": ident,
                    "payment": str(payment_id),
                    "error_class": kind,
                },
            },
        )
        raise AttemptNotKeptError(kind) from None
    if action is None:
        return refused("agent_unavailable")
    return _action(
        state, invoice, str(payment_id), action.kind, action.params, action.url
    )


def _lives(state: PageState, row: _Open, at: datetime) -> bool:
    """Whether the attempt of ``row`` -- ``created`` or ``pending``, on a
    connection available -- still lives at the agent at ``at``: until its
    action's ``expires_at``, or with no action, until its ``created_at`` and
    the connection's ``attempt.lifetime_s`` of now."""
    if row.expires_at is not None:
        expires = row.expires_at
    else:
        expires = row.created_at + timedelta(seconds=state.lifetime_s(row.connection))
    return at < expires


def _opening(state: PageState, row: _Open, at: datetime) -> bool:
    """Whether the attempt of ``row``, with no action, may still be at its
    call of ``create_payment``: younger than the call's timeout -- from its
    ``created_at``, the moment read under the locks of its first
    transaction, right before the call (DM-331)."""
    limit = state.connections.limits(row.connection)["create_payment"]
    return at - row.created_at < timedelta(seconds=limit)


def _headers(request: Request) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, value in request.headers.items():
        found[name] = f"{found[name]}, {value}" if name in found else value
    return found


def _log(
    connection: str,
    body: bytes,
    verdict: str,
    outcome: str | None = None,
    refused: int | None = None,
) -> None:
    ctx: dict[str, JsonValue] = {
        "connection": connection,
        "verdict": verdict,
        "body_sha256": hashlib.sha256(body).hexdigest(),
    }
    if outcome is not None:
        ctx["outcome"] = outcome
    if refused is not None:
        ctx["refused"] = refused
    logger.info(
        "a callback of %s: %s",
        connection,
        verdict,
        extra={"event": "callback.received", "ctx": ctx},
    )


def _log_refused(
    state: PageState,
    connection: str,
    body: bytes,
    verdict: CallbackRefused | NotOurs | None,
    word: str,
    outcome: str | None = None,
) -> None:
    """The line of a callback velpay does nothing by: of a kind anybody makes,
    once in a while with their number (``app.callback_refusals``, DM-419)."""
    kind = state.connections.refusal(connection, verdict)
    if kind is None:
        _log(connection, body, word, outcome)
        return
    count = state.connections.refused("callback.received", connection, kind)
    if count is not None:
        _log(connection, body, word, outcome, count)


def _reply(reply: RawReply) -> Response:
    return Response(
        content=reply.body, status_code=reply.status, headers=dict(reply.headers)
    )


@router.post("/v1/callback/{connection}")
async def callback(connection: str, request: Request) -> Response:
    state: PageState = request.app.state.page
    body = await request.body()
    raw = RawRequest(headers=_headers(request), body=body)
    try:
        verdict = await state.connections.parse_callback(connection, raw)
    except ConnectionFailedError:
        _log_refused(state, connection, body, None, "error")
        return _reply(NOT_TAKEN)
    if isinstance(verdict, CallbackRefused):
        _log_refused(state, connection, body, verdict, f"refused:{verdict.reason}")
        return _reply(NOT_TAKEN)
    if isinstance(verdict, NotOurs):
        _log_refused(state, connection, body, verdict, "not_ours", "ignored")
        return _reply(await state.connections.callback_reply(connection, verdict))
    try:
        async with state.engine.begin() as conn:
            outcome = await settle(
                conn,
                verdict.payment_id,
                verdict,
                connection,
                state.lifetime_s(connection),
                state.clock(),
            )
            opened = outcome == "confirm" and await open_ask(
                conn,
                payment_id=verdict.payment_id,
                kind="callback",
                due_at=state.clock(),
                at=state.clock(),
            )
    except (DBAPIError, OSError, PoolTimeoutError) as error:
        _log(connection, body, verdict.result, f"db:{type(error).__name__}")
        return _reply(NOT_TAKEN)
    if opened:
        opened_callback(verdict.payment_id)
    _log(connection, body, verdict.result, outcome)
    if outcome == "mismatch":
        logger.error(
            "a callback of %s does not match its payment",
            connection,
            extra={
                "event": "callback.mismatch",
                "ctx": {"connection": connection, "payment": str(verdict.payment_id)},
            },
        )
        return _reply(NOT_TAKEN)
    if outcome == "confirm":
        return await _confirm(state, connection, body, verdict)
    if outcome == "unknown_payment":
        logger.log(
            logging.WARNING if verdict.result == "approved" else logging.INFO,
            "a callback of %s names no payment",
            connection,
            extra={
                "event": "callback.unknown_payment",
                "ctx": {"connection": connection, "payment": str(verdict.payment_id)},
            },
        )
    return _reply(await state.connections.callback_reply(connection, verdict))


async def _confirm(
    state: PageState, connection: str, body: bytes, verdict: Verified
) -> Response:
    """An ``approved`` callback over an unpaid end, its ask committed (the
    module's docstring): the agent's status asked now and settled with the
    moment it was asked, by the agent's id of the order kept at the payment
    (DM-369); whatever comes of it, the callback is taken -- the ask stays
    until the agent answers in a way velpay understands."""
    asked_at = state.clock()
    try:
        async with state.engine.connect() as conn:
            order = await agent_order_of(conn, verdict.payment_id)
    except (DBAPIError, OSError, PoolTimeoutError) as error:
        _log(connection, body, "checked:error", f"db:{type(error).__name__}")
        return await _taken(state, connection, verdict)
    try:
        answer = await state.connections.status(connection, verdict.payment_id, order)
    except ConnectionFailedError:
        _log(connection, body, "checked:error")
        return await _taken(state, connection, verdict)
    if isinstance(answer, (OrderOdd, NotAsked)) or (
        isinstance(answer, Verified) and answer.result == "pending"
    ):
        word = "not_asked" if isinstance(answer, NotAsked) else "odd"
        if isinstance(answer, Verified):
            word = answer.result
        _log(connection, body, f"checked:{word}")
        return await _taken(state, connection, verdict)
    found = answer.result if isinstance(answer, Verified) else "unknown"
    try:
        async with state.engine.begin() as conn:
            outcome = await settle(
                conn,
                verdict.payment_id,
                answer,
                connection,
                state.lifetime_s(connection),
                state.clock(),
                asked_at=asked_at,
            )
    except (DBAPIError, OSError, PoolTimeoutError) as error:
        _log(connection, body, f"checked:{found}", f"db:{type(error).__name__}")
        return await _taken(state, connection, verdict)
    _log(connection, body, f"checked:{found}", outcome)
    if outcome == "contradicted":
        log_contradicted(verdict.payment_id, connection)
    if outcome == "mismatch":
        logger.error(
            "the agent's status of payment %s does not match it",
            verdict.payment_id,
            extra={
                "event": "callback.mismatch",
                "ctx": {"connection": connection, "payment": str(verdict.payment_id)},
            },
        )
    if not isinstance(answer, Verified) or outcome not in ("applied", "kept"):
        return await _taken(state, connection, verdict)
    if answer.result != "approved":
        logger.warning(
            "a callback of %s says approved, the agent says %s now",
            connection,
            answer.result,
            extra={
                "event": "callback.superseded",
                "ctx": {
                    "connection": connection,
                    "payment": str(verdict.payment_id),
                    "now": answer.result,
                },
            },
        )
    return _reply(await state.connections.callback_reply(connection, verdict))


async def _taken(state: PageState, connection: str, verdict: Verified) -> Response:
    """The callback taken with its ask kept open (the gate of DM-319, fork
    3): the agent does not send it again on any answer, and the ask is
    velpay's promise to finish it."""
    return _reply(await state.connections.callback_reply(connection, verdict))
