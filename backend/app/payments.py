"""An attempt to pay and the agent's callback (DM-260).

``POST /v1/page/payment`` ``{"token", "channel"}`` -- velpay's page starts an
attempt through a channel the human chose. Its form is velpay's, for the
page (DM-261), not the contract's for products:

* 200 -- ``{"payment": "<id>", "action": {"kind", "params", "url"}}``: the
  payment is at the agent, ``pending``; the page opens the agent's form as
  ``action`` says;
* 422 -- ``{"code": "<code>"}``: the codes of ``POST /v1/page/invoice``
  (DM-257: ``bad_signature``, ``bad_invoice``, ``expired``, ``already_paid``,
  ``bad_currency``, ``no_method``, ``key_conflict``), ``too_many_attempts``
  when the invoice has ``MAX_ACTIVE_ATTEMPTS`` attempts ``created`` or
  ``pending`` already (contract 6, v0.14; DM-278), ``no_method`` for a
  channel not offered for the amount now, and ``agent_unavailable`` when the
  agent could not be reached.

The body is read strictly (``app.strict_json``): not JSON, a key twice,
nesting too deep -- ``bad_signature``, as any body not of the form; the token
is checked before a transaction is opened (``app.invoices.check``).

Two transactions and the agent's call between them, never under a lock:

1. the token is taken as by the page (``app.invoices.check``, then
   ``app.invoices.accept``, the invoice held); an invoice not ``open`` is its
   code; under the invoice's lock, its attempts still ``created`` or
   ``pending`` are counted -- ``MAX_ACTIVE_ATTEMPTS`` of them already is
   ``too_many_attempts``, nothing written: an attempt is a call to the
   merchant's agent, and the page is open to anyone holding the token; the
   channel must be among the quotes; the payment is written ``created`` with
   the amount charged, the fee and the currency of now -- committed, so a
   callback that comes at once finds it;
2. ``create_payment`` through the boundary -- the item's name is the
   Brand's ``item_name`` in the invoice's language (TZ 13.12, DM-262);
3. at the moment the boundary answered (or failed), the invoice, then the
   payment, held: still ``created`` -- ``pending``,
   or ``failed`` with ``invoice.attempt_failed agent_unavailable`` when the
   call failed; no longer ``created`` (the agent's callback came first) --
   nothing.

The page never moves a payment to an end of the agent's or an invoice to
``paid`` or ``expired``: only ``created``, ``pending`` and ``failed`` of its
own call (TZ 5.7).

``POST /v1/callback/{connection}`` -- the agent's callback, on the public
domain of the page (``VELPAY_PUBLIC_URL``; the agent is outside). The
connection's adapter checks it through the boundary; a verified one goes to
``app.settle.settle`` and is committed before the agent is told it is taken
(``callback_reply``). Anything velpay does not take -- the connection off or
unknown, a refusal (``unconfirmed`` -- no signature that holds, whatever
the body; ``form`` -- confirmed, not of the agent's form: DM-278), a verdict
whose amount, currency or connection is not the payment's
(``callback.mismatch``, an error), a failure of the database or no
connection left in the pool -- velpay answers itself ``503`` with no
body: not taken, the agent sends it again (TZ 10.9). A verified callback of
no payment of velpay is taken (``callback.unknown_payment``): a payment
deleted after its term or an order of another site of the merchant -- the
agent need not send it again.

Each callback is one line of the log (``callback.received``): the
connection, the verdict and the sha256 of the body (TZ 10.13). The body
itself, and whatever of the payer it carries, is never stored nor logged.
"""

import hashlib
import logging
from collections.abc import Mapping
from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app import strict_json
from app.agents.boundary import NOT_TAKEN, ConnectionFailedError
from app.agents.interface import CallbackRefused, PaymentRequest, RawReply, RawRequest
from app.invoices import RefusalError, accept, check
from app.ledger import append_fact, create_payment, transition
from app.settle import settle
from app.state import PageState, refused

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_ACTIVE_ATTEMPTS: Final = 3
"""The attempts of one invoice still ``created`` or ``pending`` at most
(contract 6, v0.14): not a rule of money -- a bound on calls to the
merchant's agent from a page anyone holding the token may open."""

_INVOICE_ID = text("SELECT id FROM invoices WHERE key = :key")
_ACTIVE_ATTEMPTS = text(
    "SELECT count(*) FROM payments"
    " WHERE invoice_id = :id AND status IN ('created', 'pending')"
)
_HOLD_INVOICE = text("SELECT key FROM invoices WHERE id = :id FOR UPDATE")
_HOLD_PAYMENT = text("SELECT status FROM payments WHERE id = :id FOR UPDATE")


def _action(
    payment: str, kind: str, params: Mapping[str, JsonValue], url: str | None
) -> JSONResponse:
    return JSONResponse(
        {
            "payment": payment,
            "action": {"kind": kind, "params": dict(params), "url": url},
        }
    )


@router.post("/v1/page/payment")
async def page_payment(request: Request) -> JSONResponse:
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
    available = state.connections.available()
    try:
        async with state.engine.begin() as conn:
            outcome = await accept(conn, invoice, state.active.profile, available, at)
            if outcome.code is not None:
                return refused(outcome.code)
            invoice_id = (
                await conn.execute(_INVOICE_ID, {"key": outcome.invoice.key})
            ).scalar_one()
            active = (
                await conn.execute(_ACTIVE_ATTEMPTS, {"id": invoice_id})
            ).scalar_one()
            if active >= MAX_ACTIVE_ATTEMPTS:
                return refused("too_many_attempts")
            chosen = [q for q in outcome.channels if q.channel.id == body["channel"]]
            if not chosen:
                return refused("no_method")
            quote = chosen[0]
            payment_id = await create_payment(
                conn,
                invoice_id=invoice_id,
                channel=quote.channel.id,
                connection=quote.channel.connection,
                charge=quote.charge,
                fee=quote.fee,
                currency=state.active.profile.currency,
                at=at,
            )
    except RefusalError as refusal:
        return refused(refusal.code)

    ident = quote.channel.connection
    payment_request = PaymentRequest(
        payment_id=payment_id,
        charge=quote.charge,
        currency=state.active.profile.currency,
        method=quote.channel.method,
        lang=outcome.invoice.lang,
        item_name=state.brand.choose(outcome.invoice.lang)[1]["item_name"],
        callback_url=f"{state.public_url}v1/callback/{ident}",
        lifetime_s=state.lifetime_s(ident),
    )
    try:
        action = await state.connections.create_payment(ident, payment_request)
    except ConnectionFailedError:
        action = None
    # The moment of the agent's answer, or of its failure -- the call may take
    # up to its timeout: the transition and its fact happened now, not at
    # ``at`` before the call (DM-277).
    done = state.clock()

    async with state.engine.begin() as conn:
        key = (await conn.execute(_HOLD_INVOICE, {"id": invoice_id})).scalar_one()
        status = (await conn.execute(_HOLD_PAYMENT, {"id": payment_id})).scalar_one()
        if status == "created":
            after = "pending" if action is not None else "failed"
            await transition(
                conn, "payment", payment_id, invoice_id, "created", after, done
            )
            if action is None:
                await append_fact(
                    conn,
                    "invoice.attempt_failed",
                    key,
                    {"code": "agent_unavailable"},
                    done,
                )
    if action is None:
        return refused("agent_unavailable")
    return _action(str(payment_id), action.kind, action.params, action.url)


def _headers(request: Request) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, value in request.headers.items():
        found[name] = f"{found[name]}, {value}" if name in found else value
    return found


def _log(
    connection: str, body: bytes, verdict: str, outcome: str | None = None
) -> None:
    ctx: dict[str, JsonValue] = {
        "connection": connection,
        "verdict": verdict,
        "body_sha256": hashlib.sha256(body).hexdigest(),
    }
    if outcome is not None:
        ctx["outcome"] = outcome
    logger.info(
        "a callback of %s: %s",
        connection,
        verdict,
        extra={"event": "callback.received", "ctx": ctx},
    )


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
        _log(connection, body, "error")
        return _reply(NOT_TAKEN)
    if isinstance(verdict, CallbackRefused):
        _log(connection, body, f"refused:{verdict.reason}")
        return _reply(NOT_TAKEN)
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
    except (DBAPIError, OSError, PoolTimeoutError) as error:
        _log(connection, body, verdict.result, f"db:{type(error).__name__}")
        return _reply(NOT_TAKEN)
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
    if outcome == "unknown_payment":
        logger.warning(
            "a callback of %s names no payment",
            connection,
            extra={
                "event": "callback.unknown_payment",
                "ctx": {"connection": connection, "payment": str(verdict.payment_id)},
            },
        )
    return _reply(await state.connections.callback_reply(connection, verdict))
