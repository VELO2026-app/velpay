"""Races of the model of money, on two real connections (DM-256).

The feed's number: a fact with a smaller number must never commit after one
with a larger -- the instance acknowledges up to what it has read, and a
smaller number committed later would be below the cursor and lost (contract
4.3-4.5). A sequence loses it; the feed's row does not. And the order of
locks of app/models.py: two paths that take an invoice and the feed in
opposite orders deadlock; in the order they do not.
"""

import asyncio
import json
from collections.abc import Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app import models
from app.database import make_engine
from tests.money import PROFILE_DATA, bound, ident, invoice, run

# How long a blocked statement is left waiting before the test says it waits.
WAIT_S = 0.5
LOCK_TIMEOUT = "SET lock_timeout = '10s'"

FACT = (
    "INSERT INTO facts (id, seq, kind, type, at, key, data) VALUES (:id, :seq,"
    " 'profile', 'profile.changed', now(), NULL, CAST(:data AS jsonb))"
)
NUMBER = "UPDATE feed SET last_seq = last_seq + 1 RETURNING last_seq"
UNACKED = (
    "SELECT coalesce(json_agg(seq ORDER BY seq), '[]') FROM facts"
    " WHERE seq > (SELECT acked_up_to FROM feed)"
)


async def _open(engine: AsyncEngine) -> AsyncConnection:
    conn = await engine.connect()
    await conn.execute(text(LOCK_TIMEOUT))
    await conn.commit()
    return conn


async def _write_fact(conn: AsyncConnection) -> int:
    """A writer of a fact, in the transaction ``conn`` holds open: the
    number from the feed, the fact with it."""
    number = int((await conn.execute(text(NUMBER))).scalar_one())
    await conn.execute(
        text(FACT), {"id": ident(), "seq": number, "data": _profile_json()}
    )
    return number


def _profile_json() -> str:
    return json.dumps(PROFILE_DATA)


async def _read(engine: AsyncEngine) -> list[int]:
    """The instance reads what is not acknowledged (contract 4.2)."""
    conn = await _open(engine)
    try:
        return list((await conn.execute(text(UNACKED))).scalar_one())
    finally:
        await conn.close()


async def _ack(engine: AsyncEngine, up_to: int) -> None:
    """The instance acknowledges up to ``up_to``, read before (contract 4.3)."""
    conn = await _open(engine)
    try:
        await conn.execute(
            text(
                "UPDATE feed SET issued_up_to = greatest(issued_up_to, :n),"
                " acked_up_to = greatest(acked_up_to, :n)"
            ),
            {"n": up_to},
        )
        await conn.commit()
    finally:
        await conn.close()


def _race(url: str, scenario: Callable[[AsyncEngine], Awaitable[None]]) -> None:
    async def go() -> None:
        engine = make_engine(url)
        try:
            await scenario(engine)
        finally:
            await engine.dispose()

    asyncio.run(go())


def test_a_sequence_loses_the_fact_committed_late(migrated_db: str) -> None:
    """The counter-example, on a sequence of this test only: A takes 1, B
    takes 2 and commits, the instance reads 2 and acknowledges up to 2, A
    commits 1 -- below the cursor, never read."""
    run(
        migrated_db,
        ("CREATE TABLE race_facts (seq bigint PRIMARY KEY)", {}),
        ("CREATE SEQUENCE race_seq", {}),
        ("CREATE TABLE race_cursor (acked bigint NOT NULL)", {}),
        ("INSERT INTO race_cursor VALUES (0)", {}),
    )

    async def scenario(engine: AsyncEngine) -> None:
        a, b = await _open(engine), await _open(engine)
        insert = "INSERT INTO race_facts VALUES (nextval('race_seq')) RETURNING seq"
        try:
            assert (await a.execute(text(insert))).scalar_one() == 1
            assert (await b.execute(text(insert))).scalar_one() == 2
            await b.commit()  # B is not held up by A
            async with engine.begin() as reader:
                seen = list(
                    (
                        await reader.execute(
                            text(
                                "SELECT seq FROM race_facts WHERE seq >"
                                " (SELECT acked FROM race_cursor) ORDER BY seq"
                            )
                        )
                    ).scalars()
                )
                assert seen == [2]
                await reader.execute(text("UPDATE race_cursor SET acked = 2"))
            await a.commit()
            async with engine.connect() as reader:
                after = list(
                    (
                        await reader.execute(
                            text(
                                "SELECT seq FROM race_facts WHERE seq >"
                                " (SELECT acked FROM race_cursor)"
                            )
                        )
                    ).scalars()
                )
            assert after == []  # fact 1 is in the table and will never be read
        finally:
            await a.close()
            await b.close()

    _race(migrated_db, scenario)


def test_the_feed_never_lets_a_smaller_number_commit_later(migrated_db: str) -> None:
    """The same race on the feed: B waits for A's lock and gets 2 only after
    A commits 1. The instance reads nothing, then 1 alone; its acknowledgement
    of 1 waits for B's commit on the feed's row; then it reads 2 -- in order,
    nothing lost."""

    async def scenario(engine: AsyncEngine) -> None:
        a, b = await _open(engine), await _open(engine)
        try:
            assert await _write_fact(a) == 1
            second = asyncio.create_task(_write_fact(b))
            await asyncio.sleep(WAIT_S)
            assert not second.done()  # B waits on the feed's row
            assert await _read(engine) == []
            await a.commit()
            assert await second == 2
            assert await _read(engine) == [1]  # a prefix: 2 is not seen yet
            ack = asyncio.create_task(_ack(engine, 1))
            await asyncio.sleep(WAIT_S)
            assert not ack.done()  # the acknowledgement waits for writer B
            await b.commit()
            await ack
            assert await _read(engine) == [2]
            await _ack(engine, 2)
            assert await _read(engine) == []
        finally:
            await a.close()
            await b.close()

    _race(migrated_db, scenario)
    assert asyncio.run(_count(migrated_db)) == [1, 2]


def test_a_rolled_back_number_is_given_again_without_a_gap(migrated_db: str) -> None:
    """A takes 1 and rolls back; B, waiting, gets 1: no gap in the numbers."""

    async def scenario(engine: AsyncEngine) -> None:
        a, b = await _open(engine), await _open(engine)
        try:
            assert await _write_fact(a) == 1
            second = asyncio.create_task(_write_fact(b))
            await asyncio.sleep(WAIT_S)
            assert not second.done()
            await a.rollback()
            assert await second == 1
            await b.commit()
        finally:
            await a.close()
            await b.close()

    _race(migrated_db, scenario)
    assert asyncio.run(_count(migrated_db)) == [1]


async def _count(url: str) -> list[int]:
    engine = make_engine(url)
    try:
        async with engine.connect() as conn:
            found = await conn.execute(text("SELECT seq FROM facts ORDER BY seq"))
            return [int(row) for row in found.scalars()]
    finally:
        await engine.dispose()


LOCK_INVOICE = "SELECT id FROM invoices WHERE id = :id FOR UPDATE"
LOCK_FEED = "SELECT last_seq FROM feed FOR UPDATE"


def _two_paths(url: str, second_reversed: bool) -> list[str]:
    """T1 takes the invoice, then the feed (the order); T2 takes them in the
    order, or reversed. The errors each path met."""
    invoice_id = ident()
    run(url, *invoice(invoice_id))
    values = bound({"id": invoice_id})

    async def scenario(engine: AsyncEngine) -> list[str]:
        first, second = await _open(engine), await _open(engine)
        errors: list[str] = []

        async def path(conn: AsyncConnection, order: list[str], pause: bool) -> None:
            try:
                await conn.execute(text(order[0]), values)
                if pause:
                    await asyncio.sleep(WAIT_S)
                await conn.execute(text(order[1]), values)
                await conn.commit()
            except DBAPIError as error:
                errors.append(str(error.orig))
                await conn.rollback()

        try:
            reverse = [LOCK_FEED, LOCK_INVOICE]
            await asyncio.gather(
                path(first, [LOCK_INVOICE, LOCK_FEED], True),
                path(
                    second,
                    reverse if second_reversed else [LOCK_INVOICE, LOCK_FEED],
                    True,
                ),
            )
        finally:
            await first.close()
            await second.close()
        return errors

    async def go() -> list[str]:
        engine = make_engine(url)
        try:
            return await scenario(engine)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_paths_against_the_order_of_locks_deadlock(migrated_db: str) -> None:
    errors = _two_paths(migrated_db, second_reversed=True)
    assert len(errors) == 1
    assert "deadlock detected" in errors[0]


def test_paths_in_the_order_of_locks_do_not(migrated_db: str) -> None:
    """Pair: the same two paths in the order of app/models.py -- the second
    waits for the first and both commit."""
    assert _two_paths(migrated_db, second_reversed=False) == []


def test_the_order_of_locks_is_written_in_the_model() -> None:
    """The order the next cards refer to: the header of app/models.py.
    Changed by DM-281: the action of an attempt is third. Changed by DM-319:
    the asks of a payment are fourth. Changed by DM-315: the lock of a
    connection's new orders is second."""
    doc = models.__doc__ or ""
    steps = (
        "1. the invoice",
        "2. the orders",
        "3. the payment",
        "4. the action",
        "5. the asks",
        "6. the journal",
        "7. the feed",
    )
    at = [doc.index(step) for step in steps]
    assert at == sorted(at)
