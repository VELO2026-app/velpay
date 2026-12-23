"""The reconciliation walks fairly and a failure is one item's (DM-278).

Before: the due payments were the ``BATCH`` oldest, and those of a
connection not available were dropped *after* the ``LIMIT`` -- more than
``BATCH`` payments stuck on a connection that is down took every place, and
a payment of a healthy connection was never asked; and payments the agent
keeps ``pending`` held the first places for ever. One failure ended the
step. Now: the connections available are a condition of the query, a cursor
moves on from the last payment asked and starts again after the end, and a
failure of one payment or one invoice is logged and the next goes on.

One ``Reconciler`` lives through the steps of a test, as in the app: the
cursor is its own. The agent is the strict fake: a payment asked that the
test did not plan, or one planned and not asked, is red.
"""

import asyncio
import logging
import uuid
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.boundary import Connections
from app.agents.interface import Verified
from app.agents.registry import Known
from app.configuration.loader import read_set, resolve
from app.database import make_engine
from app.ledger import create_invoice, create_payment, transition
from app.models import THREE_YEARS_S
from app.reconcile import BATCH, Reconciler
from app.settle import settle
from tests.conftest import MARKER
from tests.fakes import (
    AGENTS,
    channel,
    connection,
    profile,
    script,
    tariffs_of,
    write_set,
)

AT = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
IAT = 1_765_000_000
LATE = AT + timedelta(hours=1)
"""Every payment below is due at this moment."""


class World:
    """One reconciler over ``c1`` (healthy) and the disabled ``c2``; its
    clock is ``at`` (``LATE`` unless a test moves it). Changed by DM-282:
    ``lifetime_s`` of the connections and ``at`` are a test's to set -- the
    term of an order is what an odd answer is ended by. Changed by DM-347:
    ``agents`` -- the registry, the fake by default (``PATIENT_AGENTS`` for
    a fake that does work inside a call)."""

    def __init__(
        self,
        root: Path,
        url: str,
        lifetime_s: int = 900,
        agents: Mapping[str, Known] = AGENTS,
    ) -> None:
        self.at = LATE
        write_set(
            root,
            {
                "c1": connection(lifetime_s=lifetime_s),
                "c2": connection(enabled=False, lifetime_s=lifetime_s),
            },
            {"p1": profile(channel(), channel(id="qr", kind="qr", connection="c2"))},
        )
        secrets = {"c1": {"key": f"{MARKER}-c1"}}
        active = resolve(
            read_set(root, agents), "p1", secrets, agents, tariffs=tariffs_of(root)
        )
        self.client = httpx.AsyncClient()
        connections = Connections(
            active.connections,
            active.adapters,
            agents,
            self.client,
            on_change=lambda: None,
        )
        self.connections = connections
        self.engine: AsyncEngine = make_engine(url)
        self.reconciler = Reconciler(self.engine, connections, active, lambda: self.at)

    def step(self) -> None:
        """A step at ``at``, which then moves to the connections' next moment,
        ``every_s`` on (DM-371): two steps at one moment ask an agent once."""
        asyncio.run(self.reconciler.step())
        self.at += timedelta(seconds=30)


@pytest.fixture
def world(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    made = World(tmp_path / "set", migrated_db)
    yield made
    asyncio.run(made.client.aclose())
    asyncio.run(made.engine.dispose())


def payments(url: str, *ways: tuple[str, int]) -> list[uuid.UUID]:
    """One invoice and one ``pending`` payment for each ``(connection,
    second)``: pending since ``AT`` + that many seconds -- the order of the
    walk."""

    async def go() -> list[uuid.UUID]:
        engine = make_engine(url)
        made: list[uuid.UUID] = []
        try:
            async with engine.begin() as conn:
                for number, (through, second) in enumerate(ways):
                    invoice_id = await create_invoice(
                        conn,
                        key=f"k-{number}",
                        v=1,
                        amount=50_000,
                        currency="EUR",
                        lang="en",
                        iat=IAT,
                        exp=IAT + THREE_YEARS_S,
                        status="open",
                        at=AT,
                    )
                    assert invoice_id is not None
                    payment_id = await create_payment(
                        conn,
                        invoice_id=invoice_id,
                        channel="card" if through == "c1" else "qr",
                        connection=through,
                        charge=50_750,
                        fee=750,
                        currency="EUR",
                        at=AT,
                    )
                    await transition(
                        conn,
                        "payment",
                        payment_id,
                        invoice_id,
                        "created",
                        "pending",
                        AT + timedelta(seconds=second),
                    )
                    made.append(payment_id)
            return made
        finally:
            await engine.dispose()

    return asyncio.run(go())


def verdict(ident: uuid.UUID, result: str) -> Verified:
    return Verified(payment_id=ident, result=result, amount=50_750, currency="EUR")  # type: ignore[arg-type]


def statuses(url: str, table: str) -> dict[uuid.UUID, str]:
    """Every row's status by id, ``table`` one of the two literals."""
    assert table in ("payments", "invoices")

    async def go() -> dict[uuid.UUID, str]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                found = await conn.execute(
                    text("SELECT id, status FROM payments")
                    if table == "payments"
                    else text("SELECT id, status FROM invoices")
                )
                return {row[0]: str(row[1]) for row in found}
        finally:
            await engine.dispose()

    return asyncio.run(go())


def status_of(url: str, ident: uuid.UUID) -> str:
    return statuses(url, "payments")[ident]


def test_the_moment_is_past_due() -> None:
    """The literal every test stands on: ``LATE`` is past ``first_s`` of the
    last payment made below (``AT`` + 200 s)."""
    assert LATE - timedelta(seconds=60) > AT + timedelta(seconds=200)


def test_payments_of_a_connection_down_do_not_starve_the_others(
    world: World, migrated_db: str
) -> None:
    """``BATCH`` + 10 payments stuck on the disabled ``c2``, all older than
    the one of ``c1``: the one of ``c1`` is asked in the first step."""
    stuck = [("c2", second) for second in range(BATCH + 10)]
    *_, healthy = payments(migrated_db, *stuck, ("c1", BATCH + 20))
    script("c1").expect("status", given=healthy, returns=verdict(healthy, "approved"))
    world.step()
    assert status_of(migrated_db, healthy) == "approved"


def test_the_walk_reaches_every_payment_and_starts_again(
    world: World, migrated_db: str
) -> None:
    """``BATCH`` + 10 payments of ``c1`` the agent keeps ``pending``: the
    first step asks the first ``BATCH``, the second the other 10, the third
    the first ``BATCH`` again -- the strict fake holds the order."""
    made = payments(migrated_db, *(("c1", second) for second in range(BATCH + 10)))
    plan = script("c1")
    for ident in [*made, *made[:BATCH]]:
        plan.expect("status", given=ident, returns=verdict(ident, "pending"))
    world.step()
    assert len(plan.taken) == BATCH
    world.step()
    assert [given for _, given in plan.taken] == made
    world.step()
    assert len(plan.taken) == BATCH + 10 + BATCH


def test_a_failure_of_one_payment_does_not_stop_the_others(
    world: World,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    first, broken, last = payments(migrated_db, ("c1", 0), ("c1", 1), ("c1", 2))
    for ident in (first, broken, last):
        script("c1").expect("status", given=ident, returns=verdict(ident, "approved"))

    async def failing(
        conn: object, payment_id: uuid.UUID, *rest: object, **named: object
    ) -> str:
        if payment_id == broken:
            raise OSError("the database went away")
        return await settle(conn, payment_id, *rest, **named)  # type: ignore[arg-type]

    monkeypatch.setattr("app.reconcile.settle", failing)
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        world.step()
    assert [status_of(migrated_db, i) for i in (first, broken, last)] == [
        "approved",
        "pending",
        "approved",
    ]
    failed = [
        r for r in caplog.records if getattr(r, "event", "") == "reconcile.failed"
    ]
    assert [r.ctx for r in failed] == [{"error": "OSError", "payment": str(broken)}]  # type: ignore[attr-defined]


def test_a_failure_of_one_invoice_does_not_stop_the_others(
    world: World,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The same class on the terms: three invoices past ``exp``, the second's
    transition fails -- the first and the third expire."""

    async def go() -> list[uuid.UUID]:
        engine = make_engine(migrated_db)
        try:
            async with engine.begin() as conn:
                return [
                    i
                    for number in range(3)
                    if (
                        i := await create_invoice(
                            conn,
                            key=f"e-{number}",
                            v=1,
                            amount=50_000,
                            currency="EUR",
                            lang="en",
                            iat=int(AT.timestamp()) - 100,
                            exp=int(AT.timestamp()) + number,
                            status="open",
                            at=AT,
                        )
                    )
                    is not None
                ]
        finally:
            await engine.dispose()

    first, broken, last = asyncio.run(go())

    async def failing(
        conn: object, entity: str, ident: uuid.UUID, *rest: object
    ) -> None:
        if ident == broken:
            raise OSError("the database went away")
        await transition(conn, entity, ident, *rest)  # type: ignore[arg-type]

    monkeypatch.setattr("app.reconcile.transition", failing)
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        world.step()
    found = statuses(migrated_db, "invoices")
    assert [found[i] for i in (first, broken, last)] == ["expired", "open", "expired"]
    failed = [
        r for r in caplog.records if getattr(r, "event", "") == "reconcile.failed"
    ]
    assert [r.ctx for r in failed] == [{"error": "OSError", "invoice": str(broken)}]  # type: ignore[attr-defined]
