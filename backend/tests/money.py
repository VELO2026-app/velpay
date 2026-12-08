"""Rows of the model of money for the tests, written by plain SQL with bound
values -- as the schema takes them, with no code of a writer (the writers are
the next cards). Every invoice and payment comes with its journal row, and
every fact takes its number from the feed in the same transaction.
"""

import asyncio
import json
import uuid
from collections.abc import Mapping
from datetime import datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.database import make_engine

Step = tuple[str, Mapping[str, object]]

AT = "2026-12-08T10:00:00Z"
IAT = 1_765_000_000

PROFILE_DATA = {
    "currency": "XTS",
    "min": 100,
    "max": None,
    "external_hosts": [],
    "channels": [],
}


IDS = ("id", "invoice_id", "payment_id")


def bound(values: Mapping[str, object]) -> dict[str, object]:
    """Values as asyncpg takes them: a moment written as text becomes a
    ``datetime``, an identifier written as text a ``UUID``."""
    out: dict[str, object] = {}
    for name, value in values.items():
        if isinstance(value, str) and name == "at":
            out[name] = datetime.fromisoformat(value)
        elif isinstance(value, str) and name in IDS:
            out[name] = uuid.UUID(value)
        else:
            out[name] = value
    return out


def run(url: str, *steps: Step) -> None:
    """``steps`` in one transaction, committed."""

    async def go() -> None:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                for statement, values in steps:
                    await conn.execute(text(statement), bound(values))
        finally:
            await engine.dispose()

    asyncio.run(go())


def refused(url: str, *steps: Step) -> str:
    """The text of the database's refusal of ``steps`` in one transaction --
    at a statement or at COMMIT; nothing of them stays."""
    with pytest.raises(IntegrityError) as caught:
        run(url, *steps)
    return str(caught.value.orig)


def scalar(
    url: str, statement: str, values: Mapping[str, object] | None = None
) -> object:
    async def go() -> object:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                found = await conn.execute(text(statement), bound(values or {}))
                return found.scalar()
        finally:
            await engine.dispose()

    return asyncio.run(go())


def ident() -> str:
    return str(uuid.uuid4())


def invoice(
    id_: str,
    key: str = "k-1",
    *,
    amount: object = 50_000,
    currency: object = "XTS",
    lang: object = "en",
    iat: object = IAT,
    exp: object = IAT + 86_400,
    v: object = 1,
    status: str = "open",
    at: str | datetime = AT,
    journal: bool = True,
) -> list[Step]:
    """An invoice and its journal row (the creation, ``None -> status``)."""
    steps: list[Step] = [
        (
            "INSERT INTO invoices (id, key, v, amount, currency, lang, iat, exp,"
            " status, status_changed_at, created_at) VALUES (:id, :key, :v, :amount,"
            " :currency, :lang, :iat, :exp, :status, :at, :at)",
            {
                "id": id_,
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
    ]
    if journal:
        steps.append(log(id_, None, "invoice", None, status, at))
    return steps


def payment(
    id_: str,
    invoice_id: str,
    *,
    channel: object = "card",
    connection: object = "c1",
    charge: object = 50_000,
    fee: object = 0,
    currency: object = "XTS",
    status: str = "created",
    at: str | datetime = AT,
    journal: bool = True,
) -> list[Step]:
    """A payment and its journal row."""
    steps: list[Step] = [
        (
            "INSERT INTO payments (id, invoice_id, channel, connection, charge, fee,"
            " currency, status, status_changed_at, created_at) VALUES (:id,"
            " :invoice_id, :channel, :connection, :charge, :fee, :currency, :status,"
            " :at, :at)",
            {
                "id": id_,
                "invoice_id": invoice_id,
                "channel": channel,
                "connection": connection,
                "charge": charge,
                "fee": fee,
                "currency": currency,
                "status": status,
                "at": at,
            },
        )
    ]
    if journal:
        steps.append(log(invoice_id, id_, "payment", None, status, at))
    return steps


def log(
    invoice_id: str,
    payment_id: str | None,
    entity: str,
    before: str | None,
    after: str,
    at: str | datetime,
) -> Step:
    return (
        "INSERT INTO status_log (invoice_id, payment_id, entity, from_status,"
        " to_status, at) VALUES (:invoice_id, :payment_id, :entity, :before,"
        " :after, :at)",
        {
            "invoice_id": invoice_id,
            "payment_id": payment_id,
            "entity": entity,
            "before": before,
            "after": after,
            "at": at,
        },
    )


def move(
    table: str,
    id_: str,
    invoice_id: str,
    before: str,
    after: str,
    at: str | datetime,
) -> list[Step]:
    """A transition with its journal row: ``table`` is invoices or payments."""
    entity = "invoice" if table == "invoices" else "payment"
    payment_id = None if entity == "invoice" else id_
    update = {
        "invoices": "UPDATE invoices SET status = :s, status_changed_at = :at"
        " WHERE id = :id",
        "payments": "UPDATE payments SET status = :s, status_changed_at = :at"
        " WHERE id = :id",
    }[table]
    return [
        (update, {"s": after, "at": at, "id": id_}),
        log(invoice_id, payment_id, entity, before, after, at),
    ]


def fact(
    type_: str,
    key: str | None,
    data: object,
    *,
    at: str | datetime = AT,
    kind: str | None = None,
    seq: int | None = None,
) -> list[Step]:
    """A fact numbered by the feed in the same transaction; ``seq`` given --
    that number instead of the feed's (to be refused)."""
    insert = (
        "INSERT INTO facts (id, seq, kind, type, at, key, data) VALUES (:id,"
        " (SELECT last_seq FROM feed), :kind, :type, :at, :key, CAST(:data AS jsonb))"
        if seq is None
        else "INSERT INTO facts (id, seq, kind, type, at, key, data) VALUES (:id,"
        " :seq, :kind, :type, :at, :key, CAST(:data AS jsonb))"
    )
    return [
        ("UPDATE feed SET last_seq = last_seq + 1", {}),
        (
            insert,
            {
                "id": ident(),
                "seq": seq,
                "kind": kind or type_.split(".", 1)[0],
                "type": type_,
                "at": at,
                "key": key,
                "data": json.dumps(data),
            },
        ),
    ]


def feed(url: str) -> tuple[object, ...]:
    """``(last_seq, issued_up_to, acked_up_to)``."""

    async def go() -> tuple[object, ...]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                row = (
                    await conn.execute(
                        text("SELECT last_seq, issued_up_to, acked_up_to FROM feed")
                    )
                ).one()
                return tuple(row)
        finally:
            await engine.dispose()

    return asyncio.run(go())
