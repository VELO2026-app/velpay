"""The bound on live attempts of one invoice (DM-278; DM-281, contract 6 v0.15).

Changed by DM-281: the bound counted every attempt ``created`` or
``pending``, and only the reconciliation ended one -- which does not ask a
connection that is down: a connection down locked the invoice, and every
reload of an honest payer spent an attempt. Now the bound counts live
attempts only -- ``created`` or ``pending``, on a connection available, its
order alive at the agent -- and a choice of the channel of a live attempt
reuses it before the bound is asked (``tests/test_attempt_reuse.py``). The
invoice is never locked by the state of the connections: each state has its
test here.

An invoice with ``MAX_ACTIVE_ATTEMPTS`` live attempts refuses a new one with
``too_many_attempts`` -- the page's alone: no fact, nothing written, the
agent not called (the strict fake would see it). The count is taken under
the invoice's lock: two attempts at once at the bound make one.
"""

import asyncio
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import make_engine
from app.ledger import transition
from app.payments import MAX_ACTIVE_ATTEMPTS
from tests.conftest import client_for
from tests.fakes import script
from tests.test_attempt_reuse import (
    ACTION,
    APPLE,
    DOWN,
    GOOGLE,
    LIFETIME,
    Clock,
    counts,
    make,
    no_action,
    opened,
    pay,
)
from tests.test_invoice_page import CARD, NOW, QR

REFUSED = (422, {"code": "too_many_attempts"})
CHANNELS = [CARD, QR, APPLE, GOOGLE, DOWN]


@pytest.fixture(autouse=True)
def no_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reconciliation is not under test here (as in test_attempt_reuse)."""

    async def idle(self: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("app.reconcile.Reconciler.run", idle)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def client(tmp_path: Path, migrated_db: str, clock: Clock) -> Iterator[TestClient]:
    yield from client_for(make(tmp_path / "set", migrated_db, clock, CHANNELS))


def three(client: TestClient) -> None:
    for channel in ("card", "qr", "apple"):
        opened(client, channel)


def test_the_bound_is_three() -> None:
    assert MAX_ACTIVE_ATTEMPTS == 3


def test_three_live_attempts_then_a_fourth_channel_is_refused(
    client: TestClient, migrated_db: str
) -> None:
    three(client)
    assert pay(client, "google") == REFUSED  # the strict fake: no call
    assert pay(client, "google") == REFUSED  # twice: nothing either time
    assert counts(migrated_db) == (3, 3)


def test_at_the_bound_a_live_attempt_is_still_taken_again(
    client: TestClient, migrated_db: str
) -> None:
    """The bound is asked after the reuse: a reload at the bound spends
    nothing and is not refused."""
    three(client)
    status, body = pay(client, "qr")
    assert status == 200 and isinstance(body, dict)
    assert counts(migrated_db) == (3, 3)


def test_two_live_attempts_leave_room_for_a_third(
    client: TestClient, migrated_db: str
) -> None:
    opened(client, "card")
    opened(client, "qr")
    opened(client, "apple")
    assert counts(migrated_db) == (3, 3)


def end_one(url: str, after: str) -> None:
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


@pytest.mark.parametrize("after", ["declined", "expired"])
def test_an_attempt_that_ends_frees_its_place(
    client: TestClient, migrated_db: str, after: str
) -> None:
    three(client)
    end_one(migrated_db, after)
    opened(client, "google")
    assert counts(migrated_db) == (4, 4)


def test_attempts_past_their_term_hold_no_place(
    client: TestClient, migrated_db: str, clock: Clock
) -> None:
    """Never asked by the reconciliation, still ``pending``: past the term
    the agent was given, they are not live."""
    three(client)
    clock.move(LIFETIME)
    opened(client, "google")
    assert counts(migrated_db) == (4, 4)


def test_attempts_on_a_connection_down_hold_no_place(
    client: TestClient, migrated_db: str
) -> None:
    """Two live attempts of ``c1`` and one of ``c2`` -- the bound; ``c2``
    goes down (its errors in a row): its attempt holds no place, its channel
    is hidden, the invoice is not locked."""
    opened(client, "card")
    opened(client, "qr")
    script("c2").expect("create_payment", returns=ACTION)
    assert pay(client, "down")[0] == 200
    assert pay(client, "apple") == REFUSED
    # c2's health.failures: three errors in a row. Changed by DM-314: a
    # signed callback not of the form counts no more -- the probe does.
    connections = client.app.app.state.page.connections  # type: ignore[attr-defined]
    for _ in range(3):
        script("c2").expect("probe", raises=RuntimeError("not of the form"))
        assert client.portal.call(connections.odd_is_the_order, "c2") is False  # type: ignore[union-attr]
    assert pay(client, "down") == (422, {"code": "no_method"})
    opened(client, "apple")
    assert counts(migrated_db) == (4, 4)


def test_attempts_on_a_connection_removed_hold_no_place(
    tmp_path: Path, migrated_db: str, clock: Clock
) -> None:
    """The profile no longer names ``c2``: its attempt holds no place."""
    for app in client_for(make(tmp_path / "a", migrated_db, clock, CHANNELS)):
        opened(app, "card")
        opened(app, "qr")
        script("c2").expect("create_payment", returns=ACTION)
        assert pay(app, "down")[0] == 200
    without = [CARD, QR, APPLE, GOOGLE]
    for app in client_for(make(tmp_path / "b", migrated_db, clock, without)):
        opened(app, "apple")
    assert counts(migrated_db) == (4, 4)


def test_an_attempt_being_opened_counts(client: TestClient, migrated_db: str) -> None:
    """``created``, no action yet -- its agent is being called: it holds its
    place too."""
    opened(client, "qr")
    opened(client, "apple")
    no_action(migrated_db, NOW)
    assert pay(client, "google") == REFUSED


def test_the_bound_is_of_one_invoice(client: TestClient) -> None:
    """Another invoice has its own places."""
    three(client)
    script("c1").expect("create_payment", returns=ACTION)
    assert pay(client, "google", key="k-2")[0] == 200


def test_two_attempts_at_once_at_the_bound_make_one(
    client: TestClient, migrated_db: str
) -> None:
    """Two attempts live; a third holder keeps the invoice's row locked while
    two choices of two other channels come; it lets go -- one is taken, the
    other is ``too_many_attempts``: the count is taken under the invoice's
    lock."""
    opened(client, "card")
    opened(client, "qr")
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

    hold = threading.Thread(target=holder)
    hold.start()
    assert locked.wait(10)
    both = [
        threading.Thread(target=lambda c=c: results.append(pay(client, c)))
        for c in ("apple", "google")
    ]
    for each in both:
        each.start()
    both[0].join(0.5)
    assert results == []
    release.set()
    hold.join(10)
    for each in both:
        each.join(10)
    assert sorted(code for code, _ in results) == [200, 422]
    assert REFUSED in results
    assert counts(migrated_db) == (3, 3)
