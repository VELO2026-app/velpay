"""The publication of the profile against the other writers of the feed
(DM-259, par0 7-8). The order of locks: ``published -> feed``
(app/models.py); the acceptance takes the invoice and then the feed;
reading and acknowledging take the feed alone.

Each race holds a transaction open in the test and runs the publisher's own
code against it; a publisher that took the feed before ``published`` would
meet the held transaction in a deadlock.
"""

import asyncio
from datetime import UTC, datetime

from pydantic import JsonValue
from sqlalchemy import text

from app import models
from app.database import make_engine
from app.ledger import append_fact, create_invoice
from app.models import THREE_YEARS_S
from app.profile import Publisher, body_hash
from tests.conftest import query_scalar
from tests.test_profile import BOTH, NONE, published

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
OTHER_BODY: dict[str, JsonValue] = {
    "currency": "EUR",
    "min": 100,
    "max": None,
    "external_hosts": [],
    "channels": [],
}


def _types(url: str) -> object:
    return query_scalar(url, "SELECT string_agg(type, ',' ORDER BY seq) FROM facts")


def test_a_writer_in_the_order_of_locks_and_the_publisher_do_not_deadlock(
    migrated_db: str,
) -> None:
    """B holds ``published``, the publisher waits; B takes the feed, writes
    its body and commits; the publisher goes on, finds another hash and
    publishes its own."""

    async def go() -> None:
        engine = make_engine(migrated_db)
        publisher = Publisher(engine, lambda: dict(BOTH), lambda: NOW)
        b = await engine.connect()
        try:
            await b.execute(text("SET lock_timeout = '10s'"))
            await b.execute(text("SELECT body_hash FROM published FOR UPDATE"))
            task = asyncio.create_task(publisher.publish())
            await asyncio.sleep(0.5)
            assert not task.done()
            await append_fact(b, "profile.changed", None, dict(OTHER_BODY), NOW)
            await b.execute(
                text("UPDATE published SET body_hash = :h"),
                {"h": body_hash(dict(OTHER_BODY))},
            )
            await b.commit()
            assert await task is True
        finally:
            await b.close()
            await engine.dispose()

    asyncio.run(go())
    assert published(migrated_db) == [OTHER_BODY, BOTH]


def test_two_publications_at_once_write_one_fact(migrated_db: str) -> None:
    """Both wait on ``published``; the second finds the hash the first
    left."""

    async def go() -> list[bool]:
        engine = make_engine(migrated_db)
        hold = await engine.connect()
        try:
            await hold.execute(text("SELECT body_hash FROM published FOR UPDATE"))
            first = Publisher(engine, lambda: dict(NONE), lambda: NOW)
            second = Publisher(engine, lambda: dict(NONE), lambda: NOW)
            tasks = [
                asyncio.create_task(first.publish()),
                asyncio.create_task(second.publish()),
            ]
            await asyncio.sleep(0.5)
            assert not any(task.done() for task in tasks)
            await hold.commit()
            return list(await asyncio.gather(*tasks))
        finally:
            await hold.close()
            await engine.dispose()

    assert sorted(asyncio.run(go())) == [False, True]
    assert published(migrated_db) == [NONE]


def test_the_publisher_waits_for_an_acceptance_holding_the_feed(
    migrated_db: str,
) -> None:
    """The acceptance holds its invoice and the feed (a refusal's fact); the
    publisher holds ``published`` and waits for the feed; neither waits for
    what the other will take -- both commit, in that order."""

    async def go() -> None:
        engine = make_engine(migrated_db)
        publisher = Publisher(engine, lambda: dict(NONE), lambda: NOW)
        a = await engine.connect()
        try:
            await create_invoice(
                a,
                key="k-1",
                v=1,
                amount=10,
                currency="EUR",
                lang="en",
                iat=1_765_000_000,
                exp=1_765_000_000 + THREE_YEARS_S,
                status="refused",
                at=NOW,
            )
            await append_fact(a, "invoice.refused", "k-1", {"code": "no_method"}, NOW)
            task = asyncio.create_task(publisher.publish())
            await asyncio.sleep(0.5)
            assert not task.done()
            await a.commit()
            assert await task is True
        finally:
            await a.close()
            await engine.dispose()

    asyncio.run(go())
    assert _types(migrated_db) == "invoice.refused,profile.changed"


def test_the_publication_and_a_reading_of_the_feed_take_it_in_turn(
    migrated_db: str,
) -> None:
    """A reader holds the feed's row (``FOR UPDATE``, as app/feed.py); the
    publisher waits for it and publishes after."""

    async def go() -> None:
        engine = make_engine(migrated_db)
        publisher = Publisher(engine, lambda: dict(NONE), lambda: NOW)
        reader = await engine.connect()
        try:
            await reader.execute(
                text("SELECT acked_up_to, issued_up_to FROM feed FOR UPDATE")
            )
            task = asyncio.create_task(publisher.publish())
            await asyncio.sleep(0.5)
            assert not task.done()
            await reader.commit()
            assert await task is True
        finally:
            await reader.close()
            await engine.dispose()

    asyncio.run(go())
    assert published(migrated_db) == [NONE]


def test_the_order_is_written_in_the_model() -> None:
    doc = models.__doc__ or ""
    assert "published -> feed" in doc
    assert "the start's fact of the profile, take" not in doc
