"""The moment of an attempt's end at the page (DM-277).

``POST /v1/page/payment`` writes the payment ``created`` at the moment of the
request, calls the agent -- which may take up to its timeout -- and then moves
the payment ``created -> pending`` or ``created -> failed``. That transition,
its journal row and the fact ``invoice.attempt_failed`` happened when the
boundary answered or failed: after the call, not at the moment before it.

The clock of the app ticks one millisecond on every reading and the strict
fake moves it on by ``JUMP`` while the agent is being called, so "before the
call" and "after the answer" are told apart, and so is a second reading of
the clock after the answer (the journal and the fact must be one moment).
The moments expected are literals: ``BEFORE`` and ``AFTER`` bound them.
"""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import make_engine
from app.main import create_app
from tests.conftest import TEST_ENV, client_for, make_settings, package_tariffs
from tests.fakes import AGENTS, connection, profile, script, write_set
from tests.test_invoice_page import CHANNELS, SECRETS, token
from tests.test_payment_page import ACTION, pay

START = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
JUMP = timedelta(seconds=5)
BEFORE = datetime(2026, 12, 8, 10, 0, 1, tzinfo=UTC)
"""Every reading before the call is below it: a few ticks of 1 ms."""
AFTER = datetime(2026, 12, 8, 10, 0, 5, tzinfo=UTC)
"""Every reading after the call is at or above it: ``START + JUMP``."""


class Ticking:
    """A clock that moves 1 ms on every reading; ``jump`` moves it on."""

    def __init__(self) -> None:
        self.at = START

    def __call__(self) -> datetime:
        self.at += timedelta(milliseconds=1)
        return self.at

    async def jump(self) -> None:
        self.at += JUMP


@pytest.fixture
def clock() -> Ticking:
    return Ticking()


@pytest.fixture
def client(tmp_path: Path, migrated_db: str, clock: Ticking) -> Iterator[TestClient]:
    root = tmp_path / "set"
    write_set(root, {"c1": connection()}, {"p1": profile(*CHANNELS)})
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": SECRETS,
        }
    )
    yield from client_for(create_app(settings, migrated_db, AGENTS, clock=clock))


def moments(url: str) -> dict[str, list[tuple[str, datetime]]]:
    """The payment's two moments, the journal of payments, the facts of
    invoices -- each with its moment, in order."""

    async def go() -> dict[str, list[tuple[str, datetime]]]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                payment = (
                    await conn.execute(
                        text("SELECT created_at, status_changed_at FROM payments")
                    )
                ).one()
                journal = await conn.execute(
                    text(
                        "SELECT coalesce(from_status, '-') || '>' || to_status, at"
                        " FROM status_log WHERE entity = 'payment' ORDER BY id"
                    )
                )
                facts = await conn.execute(
                    text(
                        "SELECT type, at FROM facts WHERE kind = 'invoice' ORDER BY seq"
                    )
                )
                return {
                    "payment": [("created", payment[0]), ("changed", payment[1])],
                    "journal": [(str(r[0]), r[1]) for r in journal],
                    "facts": [(str(r[0]), r[1]) for r in facts],
                }
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_pending_is_the_moment_the_agent_answered(
    client: TestClient, migrated_db: str, clock: Ticking
) -> None:
    script("c1").expect("create_payment", returns=ACTION, runs=clock.jump)
    assert pay(client, token())[0] == 200
    found = moments(migrated_db)
    (_, created), (_, changed) = found["payment"]
    (first, at_created), (second, at_pending) = found["journal"]
    assert (first, second) == ("->created", "created>pending")
    assert created == at_created and created < BEFORE
    assert changed == at_pending and at_pending >= AFTER
    assert found["facts"] == []


@pytest.mark.parametrize(
    "how", [{"raises": RuntimeError("down")}, {"hangs": True}, {"returns": None}]
)
def test_failed_and_its_fact_are_one_moment_after_the_call(
    client: TestClient, migrated_db: str, clock: Ticking, how: dict[str, object]
) -> None:
    """The agent fails at once, hangs to its timeout, answers nothing: the
    journal row and the fact carry the same moment, after the call."""
    script("c1").expect("create_payment", runs=clock.jump, **how)
    assert pay(client, token()) == (422, {"code": "agent_unavailable"})
    found = moments(migrated_db)
    (_, created), (_, changed) = found["payment"]
    (first, at_created), (second, at_failed) = found["journal"]
    [(fact, at_fact)] = found["facts"]
    assert (first, second, fact) == (
        "->created",
        "created>failed",
        "invoice.attempt_failed",
    )
    assert created == at_created and created < BEFORE
    assert at_failed >= AFTER
    assert changed == at_failed == at_fact


def test_the_creation_stays_at_the_moment_before_the_call(
    client: TestClient, migrated_db: str, clock: Ticking
) -> None:
    """The pair of the two above: the payment written before the call keeps
    the moment of the request -- only the transition after the call moved."""
    script("c1").expect("create_payment", returns=ACTION, runs=clock.jump)
    assert pay(client, token())[0] == 200
    created = moments(migrated_db)["payment"][0][1]
    assert START < created < BEFORE
