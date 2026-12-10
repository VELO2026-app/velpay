"""The bound on attempts of one invoice (DM-278, contract 6 v0.14).

An attempt is a call to the merchant's agent, and the page is open to anyone
holding the token: an invoice with ``MAX_ACTIVE_ATTEMPTS`` attempts still
``created`` or ``pending`` refuses the next with ``too_many_attempts`` --
the page's alone: no fact, nothing written, the agent not called (the strict
fake would see it). An attempt that ends -- paid, declined, expired, failed
-- frees its place. The count is taken under the invoice's lock: two
attempts at once at the bound make one.
"""

import asyncio
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import make_engine
from app.ledger import create_payment, transition
from app.payments import MAX_ACTIVE_ATTEMPTS
from tests.conftest import client_for, query_scalar
from tests.fakes import script
from tests.test_invoice_page import CHANNELS, NOW, make_app, token
from tests.test_payment_page import ACTION, pay

REFUSED = (422, {"code": "too_many_attempts"})


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


def counts(url: str) -> tuple[object, object]:
    """Payments and facts of invoices."""
    return (
        query_scalar(url, "SELECT count(*) FROM payments"),
        query_scalar(url, "SELECT count(*) FROM facts WHERE kind = 'invoice'"),
    )


def attempts(client: TestClient, n: int) -> None:
    for _ in range(n):
        script("c1").expect("create_payment", returns=ACTION)
        assert pay(client, token())[0] == 200


def end_one(url: str, after: str = "declined") -> None:
    """The oldest ``pending`` attempt ends."""

    async def go() -> None:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                row = (
                    await conn.execute(
                        text(
                            "SELECT p.id, p.invoice_id FROM payments p"
                            " JOIN invoices i ON i.id = p.invoice_id"
                            " WHERE p.status = 'pending'"
                            " ORDER BY p.created_at, p.id LIMIT 1 FOR UPDATE OF i, p"
                        )
                    )
                ).one()
                await transition(
                    conn, "payment", row.id, row.invoice_id, "pending", after, NOW
                )
        finally:
            await engine.dispose()

    asyncio.run(go())


def test_the_bound_is_three() -> None:
    assert MAX_ACTIVE_ATTEMPTS == 3


def test_three_attempts_then_the_fourth_is_refused(
    client: TestClient, migrated_db: str
) -> None:
    attempts(client, 3)
    assert counts(migrated_db) == (3, 0)
    assert pay(client, token()) == REFUSED  # the strict fake: no call
    assert pay(client, token()) == REFUSED  # twice: nothing either time
    assert counts(migrated_db) == (3, 0)


def test_two_attempts_leave_room_for_a_third(
    client: TestClient, migrated_db: str
) -> None:
    """The edge below the bound: the third is taken."""
    attempts(client, 2)
    script("c1").expect("create_payment", returns=ACTION)
    assert pay(client, token())[0] == 200
    assert counts(migrated_db) == (3, 0)


@pytest.mark.parametrize("after", ["declined", "approved", "expired"])
def test_an_attempt_that_ends_frees_its_place(
    client: TestClient, migrated_db: str, after: str
) -> None:
    attempts(client, 3)
    end_one(migrated_db, after)
    script("c1").expect("create_payment", returns=ACTION)
    assert pay(client, token())[0] == 200
    assert counts(migrated_db)[0] == 4


def test_a_created_attempt_counts(client: TestClient, migrated_db: str) -> None:
    """An attempt still ``created`` -- its agent being called, or the page
    fallen between its two transactions -- holds its place too."""
    attempts(client, 2)

    async def go() -> None:
        engine = make_engine(migrated_db)
        try:
            async with engine.begin() as conn:
                invoice_id = (
                    await conn.execute(
                        text("SELECT id FROM invoices WHERE key = 'k-1'")
                    )
                ).scalar_one()
                await create_payment(
                    conn,
                    invoice_id=invoice_id,
                    channel="card",
                    connection="c1",
                    charge=50_750,
                    fee=750,
                    currency="EUR",
                    at=NOW,
                )
        finally:
            await engine.dispose()

    asyncio.run(go())
    assert pay(client, token()) == REFUSED


def test_the_bound_is_of_one_invoice(client: TestClient, migrated_db: str) -> None:
    """Another invoice has its own places."""
    attempts(client, 3)
    script("c1").expect("create_payment", returns=ACTION)
    assert pay(client, token(key="k-2"))[0] == 200


def test_two_attempts_at_once_at_the_bound_make_one(
    client: TestClient, migrated_db: str
) -> None:
    """Two attempts active; a third holder keeps the invoice's row locked
    while two attempts come; it lets go -- one is taken, the other is
    ``too_many_attempts``: the count is taken under the invoice's lock."""
    attempts(client, 2)
    script("c1").expect("create_payment", returns=ACTION)
    results: list[tuple[int, object]] = []
    locked = threading.Event()
    release = threading.Event()

    def holder() -> None:
        async def go() -> None:
            engine = make_engine(migrated_db)
            try:
                async with engine.begin() as conn:
                    await conn.execute(
                        text("SELECT 1 FROM invoices WHERE key = 'k-1' FOR UPDATE")
                    )
                    locked.set()
                    await asyncio.to_thread(release.wait, 10)
            finally:
                await engine.dispose()

        asyncio.run(go())

    def attempt() -> None:
        results.append(pay(client, token()))

    hold = threading.Thread(target=holder)
    hold.start()
    assert locked.wait(10)
    both = [threading.Thread(target=attempt) for _ in range(2)]
    for each in both:
        each.start()
    both[0].join(0.5)
    assert results == []  # both wait on the invoice
    release.set()
    hold.join(10)
    for each in both:
        each.join(10)
    assert sorted(code for code, _ in results) == [200, 422]
    assert REFUSED in results
    assert counts(migrated_db) == (3, 0)
