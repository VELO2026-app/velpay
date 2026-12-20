"""The new orders at the agent a connection takes a minute (DM-315).

The audit (2026-12-15, finding 2): a bot through the product -- a new token
for every press -- made 3051 orders at the agent in 20 seconds; the bound of
an invoice (three live attempts) does not hold a stream of invoices. Now the
first transaction of the page counts the payments of the channel's
connection made in the last 60 seconds (``app.ledger.orders_of``) under the
connection's lock of orders, after the reuse of a live attempt and after
``too_many_attempts``: as many as its ``attempt.per_minute`` is
``agent_unavailable`` (contract 6, v0.17: the page's alone) -- no payment, no
call to the agent, no fact, the counter of health untouched; a line
``connection.throttled`` -- the first at once, then one summary at most once
a minute.

The agent is the strict fake: a ``create_payment`` the test did not plan is
red -- "the agent is not called" is measured.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.types import ASGIApp

from app.database import make_engine
from app.ledger import create_payment, orders_of
from app.main import create_app
from tests.conftest import MARKER, TEST_ENV, client_for, make_settings, package_tariffs
from tests.fakes import AGENTS, connection, profile, script, write_set
from tests.test_attempt_reuse import ACTION, DOWN, Clock, counts
from tests.test_invoice_page import CARD, NOW, token
from tests.test_reconcile_fair import payments

LIMIT = 5
"""``attempt.per_minute`` of both connections of the tests."""
WINDOW = timedelta(seconds=60)


def make(root: Path, url: str, clock: Clock) -> ASGIApp:
    """The app over ``c1`` (the channel ``card``) and ``c2`` (``down``)."""
    write_set(
        root,
        {ident: connection(per_minute=LIMIT) for ident in ("c1", "c2")},
        {"p1": profile(CARD, DOWN)},
    )
    secrets = {ident: {"key": f"{MARKER}-{ident}"} for ident in ("c1", "c2")}
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps(secrets),
        }
    )
    return create_app(settings, url, AGENTS, clock=clock)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(autouse=True)
def no_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reconciliation is not under test: it would ask the agent."""

    async def idle(self: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("app.reconcile.Reconciler.run", idle)


@pytest.fixture
def client(tmp_path: Path, migrated_db: str, clock: Clock) -> Iterator[TestClient]:
    yield from client_for(make(tmp_path / "set", migrated_db, clock))


KEYS = iter(range(10**6))


def press(
    client: TestClient, channel: str = "card", taken: bool = True
) -> tuple[int, object]:
    """A press with a new token -- a new invoice; ``taken`` -- the agent is
    to be called (the strict fake plans it)."""
    if taken:
        script("c1" if channel == "card" else "c2").expect(
            "create_payment", returns=ACTION
        )
    response = client.post(
        "/v1/page/payment",
        json={"token": token(key=f"k-{next(KEYS)}"), "channel": channel},
    )
    return response.status_code, response.json()


REFUSED = (422, {"code": "agent_unavailable"})


def fill(client: TestClient, channel: str = "card") -> None:
    for _ in range(LIMIT):
        status, _ = press(client, channel)
        assert status == 200


def health(client: TestClient, connection_id: str = "c1") -> object:
    return client.get("/health").json()["details"]["connections"][connection_id]


# -- the stream ----------------------------------------------------------------------


def test_a_stream_of_new_tokens_gets_exactly_the_limit_of_orders(
    client: TestClient, migrated_db: str
) -> None:
    """The test of the card: three times the limit of new tokens -- the
    agent gets ``LIMIT`` orders, the rest are refused, nothing of them
    written; the counter of health untouched."""
    fill(client)
    for _ in range(2 * LIMIT):
        assert press(client, taken=False) == REFUSED
    assert counts(migrated_db) == (LIMIT, LIMIT)
    assert health(client) == {"state": "healthy", "failures": 0}


def test_the_neighbour_pays_after_the_window(client: TestClient, clock: Clock) -> None:
    fill(client)
    assert press(client, taken=False) == REFUSED
    clock.move(60)
    status, _ = press(client)
    assert status == 200


def test_the_window_slides_to_the_microsecond(client: TestClient, clock: Clock) -> None:
    """A payment made exactly 60 s ago is out of the window, one a
    microsecond younger is in it."""
    fill(client)
    clock.at = NOW + WINDOW - timedelta(microseconds=1)
    assert press(client, taken=False) == REFUSED
    clock.at = NOW + WINDOW
    status, _ = press(client)
    assert status == 200


def test_each_connection_has_its_own_limit(
    client: TestClient, migrated_db: str
) -> None:
    fill(client)
    assert press(client, taken=False) == REFUSED
    fill(client, "down")
    assert press(client, "down", taken=False) == REFUSED
    assert counts(migrated_db) == (2 * LIMIT, 2 * LIMIT)


def test_the_limit_survives_a_restart(
    tmp_path: Path, migrated_db: str, clock: Clock
) -> None:
    for first in client_for(make(tmp_path / "first", migrated_db, clock)):
        fill(first)
    for second in client_for(make(tmp_path / "second", migrated_db, clock)):
        assert press(second, taken=False) == REFUSED


def test_a_live_attempt_taken_again_is_no_order(
    client: TestClient, migrated_db: str
) -> None:
    """DM-281: the same channel of a live attempt answers with it -- at the
    limit too, and it spends nothing."""
    again = token(key="k-again")
    script("c1").expect("create_payment", returns=ACTION)
    first = client.post("/v1/page/payment", json={"token": again, "channel": "card"})
    assert first.status_code == 200
    for _ in range(LIMIT - 1):
        press(client)
    for _ in range(3):
        response = client.post(
            "/v1/page/payment", json={"token": again, "channel": "card"}
        )
        assert response.status_code == 200
        assert response.json() == first.json()
    assert counts(migrated_db) == (LIMIT, LIMIT)


# -- the counter of health and the log -----------------------------------------------


def test_a_refusal_over_the_limit_counts_nothing_and_asks_nothing(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    fill(client)
    with caplog.at_level(logging.INFO):
        for _ in range(2 * LIMIT):
            assert press(client, taken=False) == REFUSED
    events = [getattr(r, "event", "") for r in caplog.records]
    assert "connection.health" not in events
    assert "agent.call" not in events
    assert events.count("connection.throttled") == 1
    assert health(client) == {"state": "healthy", "failures": 0}


def throttled(caplog: pytest.LogCaptureFixture) -> list[object]:
    return [
        r.ctx  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == "connection.throttled"
    ]


def test_the_line_of_refusals_is_one_a_minute_with_their_number(
    client: TestClient, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """Fork 4 of the gate: the first refusal at once; the next line not
    before 60 s, with the refusals since the last one, this one counted."""
    fill(client)  # at NOW
    with caplog.at_level(logging.WARNING, logger="app.state"):
        for _ in range(10):  # the first logged at once, nine held
            assert press(client, taken=False) == REFUSED
        clock.at = NOW + WINDOW - timedelta(microseconds=1)
        assert press(client, taken=False) == REFUSED  # held: ten
        assert len(throttled(caplog)) == 1
        clock.at = NOW + WINDOW  # the orders of NOW are out of the window
        fill(client)
        assert press(client, taken=False) == REFUSED  # a minute on: the line
    assert throttled(caplog) == [
        {"connection": "c1", "orders": LIMIT, "limit": LIMIT, "refused": 1},
        {"connection": "c1", "orders": LIMIT, "limit": LIMIT, "refused": 11},
    ]


# -- the race ------------------------------------------------------------------------


def test_two_orders_at_once_for_the_last_place_make_one(migrated_db: str) -> None:
    """``LIMIT`` - 1 orders in the window; two transactions count for the
    last place at once: the first takes the lock, counts, writes its
    payment; the second waits on the lock -- after the first ends it counts
    ``LIMIT``: one order, not two."""
    made = payments(migrated_db, *(("c1", 0),) * (LIMIT - 1))
    at = NOW + timedelta(seconds=10)

    async def invoice_of(engine: AsyncEngine, ident: uuid.UUID) -> uuid.UUID:
        async with engine.connect() as conn:
            found = await conn.execute(
                text("SELECT invoice_id FROM payments WHERE id = :id"), {"id": ident}
            )
            return uuid.UUID(str(found.scalar_one()))

    async def go() -> tuple[int, int]:
        engines = [make_engine(migrated_db) for _ in range(2)]
        try:
            invoice_id = await invoice_of(engines[0], made[0])
            async with engines[0].begin() as first:
                taken = await orders_of(first, "c1", at)
                await create_payment(
                    first,
                    invoice_id=invoice_id,
                    channel="card",
                    connection="c1",
                    charge=50_750,
                    fee=750,
                    currency="EUR",
                    at=at,
                )

                async def second() -> int:
                    async with engines[1].begin() as conn:
                        return await orders_of(conn, "c1", at)

                task = asyncio.create_task(second())
                await asyncio.sleep(0.3)
                assert not task.done(), "the second counted without the lock"
            return taken, await task
        finally:
            for engine in engines:
                await engine.dispose()

    assert asyncio.run(go()) == (LIMIT - 1, LIMIT)
