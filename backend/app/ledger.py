"""The writing of money: an invoice's creation, a payment's creation, a
transition with its journal row, a fact numbered by the feed (DM-257, DM-260;
the writers of DM-259 and DM-260 take the same functions).

Each function writes within the transaction of the connection it is given and
never commits: the caller commits, once, everything of one request. The order
of locks is the header of ``app/models.py``: the invoice (its insertion or
``SELECT ... FOR UPDATE``) -> the orders of a connection (DM-315) -> the
payment -> the action (DM-281) -> the asks (DM-319) -> the journal -> the
feed, last.

The database holds the rules too (migration 0002): a status without its
journal row, a fact numbered otherwise than by the feed, a money field
changed -- each is refused at the latest at COMMIT. The table of transitions
is ``app.models.TRANSITIONS``: a transition it does not allow is refused here,
before anything is written.
"""

import json
import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Final, TypedDict

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.agents.interface import PaymentRequest
from app.models import Entity, allowed


class TransitionError(Exception):
    """A transition the table does not allow, or a row not in the status the
    transition starts from."""


_INSERT_INVOICE = text(
    "INSERT INTO invoices (id, key, v, amount, currency, lang, iat, exp, status,"
    " status_changed_at, created_at) VALUES (:id, :key, :v, :amount, :currency,"
    " :lang, :iat, :exp, :status, :at, :at) ON CONFLICT (key) DO NOTHING"
    " RETURNING id"
)
_JOURNAL = text(
    "INSERT INTO status_log (invoice_id, payment_id, entity, from_status,"
    " to_status, at) VALUES (:invoice_id, :payment_id, :entity, :before, :after,"
    " :at)"
)
_MOVE = {
    "invoice": text(
        "UPDATE invoices SET status = :after, status_changed_at = :at"
        " WHERE id = :id AND status = :before"
    ),
    "payment": text(
        "UPDATE payments SET status = :after, status_changed_at = :at"
        " WHERE id = :id AND status = :before"
    ),
}
_NUMBER = text("UPDATE feed SET last_seq = last_seq + 1 RETURNING last_seq")
_NOTIFY = text("SELECT pg_notify('velpay_facts', '')")
"""Wakes the readers waiting on the feed (``app.feed``); Postgres delivers it
at COMMIT and drops it on ROLLBACK -- a fact not committed wakes no one."""
_FACT = text(
    "INSERT INTO facts (id, seq, kind, type, at, key, data) VALUES (:id, :seq,"
    " :kind, :type, :at, :key, CAST(:data AS jsonb))"
)


async def create_invoice(
    conn: AsyncConnection,
    *,
    key: str,
    v: int,
    amount: int,
    currency: str,
    lang: str,
    iat: int,
    exp: int,
    status: str,
    at: datetime,
) -> uuid.UUID | None:
    """The invoice with its journal row (``None -> status``); ``None`` when
    the key is there already -- the insertion waits for a concurrent one of
    the same key and then yields to it (``ON CONFLICT DO NOTHING``)."""
    if not allowed("invoice", None, status):
        raise TransitionError(f"invoice: None -> {status} is no transition")
    ident = uuid.uuid4()
    inserted = await conn.execute(
        _INSERT_INVOICE,
        {
            "id": ident,
            "key": key,
            "v": v,
            "amount": amount,
            "currency": currency,
            "lang": lang,
            "iat": iat,
            "exp": exp,
            "status": status,
            "at": at,
        },
    )
    if inserted.scalar_one_or_none() is None:
        return None
    await conn.execute(
        _JOURNAL,
        {
            "invoice_id": ident,
            "payment_id": None,
            "entity": "invoice",
            "before": None,
            "after": status,
            "at": at,
        },
    )
    return ident


_INSERT_PAYMENT = text(
    "INSERT INTO payments (id, invoice_id, channel, connection, charge, fee,"
    " currency, status, status_changed_at, created_at, request) VALUES (:id,"
    " :invoice_id, :channel, :connection, :charge, :fee, :currency, 'created',"
    " :at, :at, CAST(:request AS jsonb))"
)


class Asked(TypedDict):
    """``payments.request`` (DM-370): the fields of a request to the agent
    that the row does not hold -- of the configuration, the passport and the
    Brand, any of which may change before the creation is repeated. Nothing
    of a person, no secret."""

    method: str
    lang: str
    item_name: str
    callback_url: str
    lifetime_s: int


def payment_request(
    payment_id: uuid.UUID,
    charge: int,
    currency: str,
    created_at: datetime,
    fields: Asked,
) -> PaymentRequest:
    """The request to the agent of a payment: the same from ``Asked`` at
    the attempt and from the row that kept it (DM-370)."""
    return PaymentRequest(
        payment_id=payment_id,
        charge=charge,
        currency=currency,
        created_at=created_at,
        **fields,
    )


async def create_payment(
    conn: AsyncConnection,
    *,
    invoice_id: uuid.UUID,
    channel: str,
    connection: str,
    charge: int,
    fee: int,
    currency: str,
    at: datetime,
    request: Asked | None = None,
) -> uuid.UUID:
    """An attempt to pay the invoice the caller holds locked, ``created``,
    with its journal row (``None -> created``); its id -- the order's
    reference at the agent (DM-260); ``request`` -- ``Asked`` (DM-370)."""
    ident = uuid.uuid4()
    await conn.execute(
        _INSERT_PAYMENT,
        {
            "id": ident,
            "invoice_id": invoice_id,
            "channel": channel,
            "connection": connection,
            "charge": charge,
            "fee": fee,
            "currency": currency,
            "at": at,
            "request": None if request is None else json.dumps(request),
        },
    )
    await conn.execute(
        _JOURNAL,
        {
            "invoice_id": invoice_id,
            "payment_id": ident,
            "entity": "payment",
            "before": None,
            "after": "created",
            "at": at,
        },
    )
    return ident


_AGENT_ORDER = text("UPDATE payments SET agent_order = :agent_order WHERE id = :id")
_AGENT_ORDER_OF = text("SELECT agent_order FROM payments WHERE id = :id")
_UNIQUE_VIOLATION: Final = "23505"


async def write_agent_order(
    conn: AsyncConnection, payment_id: uuid.UUID, agent_order: str
) -> bool:
    """The agent's id of the order of the payment the caller holds locked
    (DM-369), written once (the wall of migration 0008); false -- another
    payment of the connection has it already, nothing is written. In a
    savepoint: the caller's transaction goes on. A concurrent writer of the
    same id is waited for on the index; each writes one id before the feed,
    so two never wait for each other."""
    try:
        async with conn.begin_nested():
            await conn.execute(
                _AGENT_ORDER, {"agent_order": agent_order, "id": payment_id}
            )
    except IntegrityError as error:
        if getattr(error.orig, "sqlstate", None) != _UNIQUE_VIOLATION:
            raise
        return False
    return True


async def agent_order_of(conn: AsyncConnection, payment_id: uuid.UUID) -> str | None:
    """The agent's id of the payment's order as it is now, or ``None``
    (DM-369) -- read right before the agent is asked."""
    found = await conn.execute(_AGENT_ORDER_OF, {"id": payment_id})
    order: str | None = found.scalar_one_or_none()
    return order


_REQUEST_OF = text(
    "SELECT charge, currency, created_at, request FROM payments WHERE id = :id"
)
_HOLD_INVOICE_OF = text(
    "SELECT 1 FROM invoices WHERE id = (SELECT invoice_id FROM payments"
    " WHERE id = :id) FOR UPDATE"
)
_HOLD_AGENT_ORDER = text("SELECT agent_order FROM payments WHERE id = :id FOR UPDATE")


async def request_of(
    conn: AsyncConnection, payment_id: uuid.UUID
) -> PaymentRequest | None:
    """The request the payment was created with at the agent, field by field
    as it was (DM-370); ``None`` for a payment that kept none."""
    row = (await conn.execute(_REQUEST_OF, {"id": payment_id})).one()
    if row.request is None:
        return None
    return payment_request(
        payment_id, row.charge, row.currency, row.created_at, row.request
    )


async def keep_agent_order(
    conn: AsyncConnection, payment_id: uuid.UUID, agent_order: str
) -> str | None:
    """The agent's id a creation repeated gave (DM-370), kept at the payment:
    the invoice, then the payment, held. The id the payment has now -- one
    written meanwhile by the page stays as it is -- or ``None``: another
    payment of the connection has this one."""
    await conn.execute(_HOLD_INVOICE_OF, {"id": payment_id})
    found = await conn.execute(_HOLD_AGENT_ORDER, {"id": payment_id})
    known: str | None = found.scalar_one()
    if known is not None:
        return known
    taken = not await write_agent_order(conn, payment_id, agent_order)
    return None if taken else agent_order


_INSERT_ACTION = text(
    "INSERT INTO payment_actions (payment_id, invoice_id, kind, url, params,"
    " expires_at, created_at) VALUES (:payment_id, :invoice_id, :kind, :url,"
    " CAST(:params AS jsonb), :expires_at, :at)"
)


async def write_action(
    conn: AsyncConnection,
    *,
    payment_id: uuid.UUID,
    invoice_id: uuid.UUID,
    kind: str,
    url: str | None,
    params: Mapping[str, object],
    expires_at: datetime,
    at: datetime,
) -> None:
    """What the page was told to do for the payment the caller holds locked,
    and until when its order lives at the agent (DM-281): written once,
    never changed (migration 0004)."""
    await conn.execute(
        _INSERT_ACTION,
        {
            "payment_id": payment_id,
            "invoice_id": invoice_id,
            "kind": kind,
            "url": url,
            "params": json.dumps(dict(params), separators=(",", ":")),
            "expires_at": expires_at,
            "at": at,
        },
    )


async def transition(
    conn: AsyncConnection,
    entity: Entity,
    ident: uuid.UUID,
    invoice_id: uuid.UUID,
    before: str,
    after: str,
    at: datetime,
) -> None:
    """``before -> after`` of an invoice or a payment the caller holds
    locked, with its journal row at the same moment."""
    if not allowed(entity, before, after):
        raise TransitionError(f"{entity}: {before} -> {after} is no transition")
    moved = await conn.execute(
        _MOVE[entity], {"after": after, "at": at, "id": ident, "before": before}
    )
    if moved.rowcount != 1:
        raise TransitionError(f"{entity} {ident} is not {before}")
    await conn.execute(
        _JOURNAL,
        {
            "invoice_id": invoice_id,
            "payment_id": ident if entity == "payment" else None,
            "entity": entity,
            "before": before,
            "after": after,
            "at": at,
        },
    )


async def append_fact(
    conn: AsyncConnection,
    type_: str,
    key: str | None,
    data: Mapping[str, object],
    at: datetime,
) -> int:
    """A fact numbered by the feed in this transaction -- the last step of
    the order of locks; its number. Its notification goes out with the
    caller's COMMIT."""
    seq = int((await conn.execute(_NUMBER)).scalar_one())
    await conn.execute(
        _FACT,
        {
            "id": uuid.uuid4(),
            "seq": seq,
            "kind": type_.split(".", 1)[0],
            "type": type_,
            "at": at,
            "key": key,
            "data": json.dumps(data, separators=(",", ":")),
        },
    )
    await conn.execute(_NOTIFY)
    return seq


ORDERS_WINDOW: Final = timedelta(seconds=60)
"""The window of a connection's new orders (DM-315): sliding, a payment made
exactly this long ago is out of it."""
_ORDERS_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))")
_ORDERS = text(
    "SELECT count(*) FROM payments WHERE connection = :connection"
    " AND created_at > :since"
)


async def orders_of(conn: AsyncConnection, connection: str, at: datetime) -> int:
    """The new orders of ``connection`` in the window before ``at`` -- the
    payments made after ``at`` - ``ORDERS_WINDOW`` (migration 0007) --
    counted under the connection's lock of orders, held to the end of the
    caller's transaction (DM-315): the next new order of the connection, in
    any process, counts after this transaction ends, its payment too. Two
    connections whose keys hash alike share the lock: a wait, never a wrong
    count."""
    await conn.execute(_ORDERS_LOCK, {"key": f"velpay.orders.{connection}"})
    found = await conn.execute(
        _ORDERS, {"connection": connection, "since": at - ORDERS_WINDOW}
    )
    return int(found.scalar_one())


_OPEN_ASK = text(
    "INSERT INTO payment_asks (payment_id, invoice_id, kind, due_at, created_at)"
    " SELECT id, invoice_id, :kind, :due_at, :at FROM payments WHERE id = :id"
    " ON CONFLICT (payment_id, kind) WHERE ended_at IS NULL DO NOTHING"
    " RETURNING id"
)
_END_ASKS = text(
    "UPDATE payment_asks SET ended_at = :at, ended_by = :by"
    " WHERE payment_id = :id AND ended_at IS NULL AND kind = ANY(:kinds)"
    " AND (CAST(:asked_at AS timestamptz) IS NULL OR created_at < :asked_at)"
    " RETURNING kind"
)


async def open_ask(
    conn: AsyncConnection,
    *,
    payment_id: uuid.UUID,
    kind: str,
    due_at: datetime,
    at: datetime,
) -> bool:
    """An ask of ``kind`` of the payment the caller holds locked, due at
    ``due_at`` (DM-319, migration 0006); ``False`` when one of that kind is
    open already -- one row, whatever the number of callbacks."""
    opened = await conn.execute(
        _OPEN_ASK, {"id": payment_id, "kind": kind, "due_at": due_at, "at": at}
    )
    return opened.scalar_one_or_none() is not None


async def end_asks(
    conn: AsyncConnection,
    *,
    payment_id: uuid.UUID,
    by: str,
    kinds: tuple[str, ...],
    asked_at: datetime | None,
    at: datetime,
) -> list[str]:
    """Ends the open asks of ``kinds`` of the payment the caller holds
    locked, ``by`` the agent's answer asked at ``asked_at`` -- only those
    opened before it (the gate of DM-319, fork 6); ``None`` -- every one
    (the payment is paid). The kinds ended."""
    ended = await conn.execute(
        _END_ASKS,
        {
            "id": payment_id,
            "by": by,
            "kinds": list(kinds),
            "asked_at": asked_at,
            "at": at,
        },
    )
    return sorted(ended.scalars().all())
