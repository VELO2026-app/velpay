"""The reconciliation and the terms (DM-260, ``app.reconcile``): payments
not ended are asked of the agent and settled as a callback would be; a lost
callback does not lose the outcome; invoices and attempts expire by their
terms. The agent is the strict fake: a payment it is not asked about has no
planned call.

Changed by DM-334: the moment an odd order was last logged leaves the memory
of the task with an answer understood, or once the order is no longer
``created`` nor ``pending`` (a callback ended it) -- measured on the one
``Reconciler`` of ``tests.test_reconcile_fair`` that lives through the steps.

The payment of ``tests.test_settle``: 50 750 EUR through ``c1``, created at
10:00, ``pending`` from 10:00:01; ``c1`` lives an attempt 900 s.
"""

import asyncio
import logging
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.agents.boundary import Connections
from app.agents.interface import OrderOdd, Unknown, Verified
from app.configuration.loader import read_set, resolve
from app.database import make_engine
from app.ledger import create_invoice, create_payment, transition
from app.models import THREE_YEARS_S
from app.reconcile import BATCH, OWN_STEP_S, Reconciler
from tests.conftest import MARKER, execute, query_scalar
from tests.fakes import (
    AGENTS,
    channel,
    connection,
    profile,
    script,
    tariffs_of,
    write_set,
)
from tests.test_reconcile_fair import LATE, payments, status_of, verdict
from tests.test_reconcile_fair import World as FairWorld
from tests.test_settle import AT, IAT, apply, make, state

FIRST_S = 60
EVERY_S = 30
"""``reconcile`` of the connections (``tests.fakes.connection``)."""

PENDING_SINCE = AT + timedelta(seconds=1)


class World:
    """A reconciler over ``c1`` (failures 1: one error takes it down) and
    the disabled ``c2``, its clock moved by the test."""

    def __init__(self, root: Path, url: str) -> None:
        write_set(
            root,
            {"c1": connection(failures=1), "c2": connection(enabled=False)},
            {"p1": profile(channel(), channel(id="qr", kind="qr", connection="c2"))},
        )
        secrets = {"c1": {"key": f"{MARKER}-c1"}}
        self.active = resolve(
            read_set(root, AGENTS), "p1", secrets, AGENTS, tariffs=tariffs_of(root)
        )
        self.now = AT
        self.client = httpx.AsyncClient()
        self.connections = Connections(
            self.active.connections,
            self.active.adapters,
            AGENTS,
            self.client,
            on_change=lambda: None,
        )
        self.url = url

    def step(self, at: datetime) -> None:
        self.now = at

        async def go() -> None:
            engine = make_engine(self.url)
            try:
                await Reconciler(
                    engine, self.connections, self.active, lambda: self.now
                ).step()
            finally:
                await engine.dispose()

        asyncio.run(go())


@pytest.fixture
def world(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    made = World(tmp_path / "set", migrated_db)
    yield made
    asyncio.run(made.client.aclose())


def due() -> datetime:
    return PENDING_SINCE + timedelta(seconds=FIRST_S)


def approved(ident: object) -> Verified:
    return Verified(payment_id=ident, result="approved", amount=50_750, currency="EUR")  # type: ignore[arg-type]


def test_the_numbers_of_the_task() -> None:
    """Changed by DM-371: how often an agent is asked is its connection's."""
    assert (OWN_STEP_S, BATCH) == (30.0, 50)


def test_a_lost_callback_is_found_by_the_reconciliation(
    world: World, migrated_db: str
) -> None:
    ident = make(migrated_db)
    script("c1").expect("status", given=ident, returns=approved(ident))
    world.step(due())
    found = state(migrated_db)
    assert (found["payment"], found["invoice"]) == ("approved", "paid")
    assert [f[0] for f in found["facts"]] == ["invoice.paid"]  # type: ignore[attr-defined]


def test_a_young_payment_is_not_asked(world: World, migrated_db: str) -> None:
    make(migrated_db)
    world.step(due() - timedelta(seconds=1))  # the strict fake: no call planned
    assert state(migrated_db)["payment"] == "pending"


def test_a_created_payment_left_behind_is_asked_too(
    world: World, migrated_db: str
) -> None:
    """The page fell between its two transactions."""
    ident = make(migrated_db, "created")
    script("c1").expect("status", given=ident, returns=approved(ident))
    world.step(AT + timedelta(seconds=FIRST_S))
    assert state(migrated_db)["payment"] == "approved"


def test_pending_at_the_agent_stays_and_is_asked_again(
    world: World, migrated_db: str
) -> None:
    ident = make(migrated_db)
    pending = Verified(
        payment_id=ident, result="pending", amount=50_750, currency="EUR"
    )
    script("c1").expect("status", returns=pending).expect(
        "status", returns=approved(ident)
    )
    world.step(due())
    assert state(migrated_db)["payment"] == "pending"
    world.step(due() + timedelta(seconds=EVERY_S))
    assert state(migrated_db)["payment"] == "approved"


@pytest.mark.parametrize("payment", ["approved", "declined", "failed"])
def test_an_ended_payment_is_not_asked(
    world: World, migrated_db: str, payment: str
) -> None:
    make(migrated_db, payment)
    world.step(AT + timedelta(days=1))


def test_an_error_of_the_connection_writes_nothing_and_takes_it_down(
    world: World, migrated_db: str
) -> None:
    make(migrated_db)
    script("c1").expect("status", raises=RuntimeError("down"))
    world.step(due())
    assert state(migrated_db)["facts"] == []
    assert world.connections.details()["c1"] == {"state": "unhealthy", "failures": 1}
    world.step(due() + timedelta(seconds=EVERY_S))  # unhealthy: not asked


def test_a_payment_of_a_disabled_connection_waits(
    world: World, migrated_db: str
) -> None:
    """``c2`` is off: its payment is not asked (no adapter, no planned call)
    and stays pending until it is back (TZ 10.9)."""

    async def of_c2() -> None:
        engine = make_engine(migrated_db)
        try:
            async with engine.begin() as conn:
                invoice_id = await create_invoice(
                    conn,
                    key="k-2",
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
                ident = await create_payment(
                    conn,
                    invoice_id=invoice_id,
                    channel="qr",
                    connection="c2",
                    charge=50_000,
                    fee=0,
                    currency="EUR",
                    at=AT,
                )
                await transition(
                    conn, "payment", ident, invoice_id, "created", "pending", AT
                )
        finally:
            await engine.dispose()

    asyncio.run(of_c2())
    world.step(AT + timedelta(days=1))
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "pending"


def test_unknown_before_the_lifetime_keeps_the_payment(
    world: World, migrated_db: str
) -> None:
    ident = make(migrated_db)
    script("c1").expect("status", returns=Unknown(payment_id=ident))
    world.step(due())
    assert state(migrated_db)["payment"] == "pending"


def test_unknown_after_the_lifetime_expires_the_attempt(
    world: World, migrated_db: str
) -> None:
    ident = make(migrated_db)
    script("c1").expect("status", returns=Unknown(payment_id=ident))
    world.step(AT + timedelta(seconds=900))
    found = state(migrated_db)
    assert found["payment"] == "expired"
    assert found["facts"] == [("invoice.attempt_failed", {"code": "attempt_expired"})]


def test_a_status_not_of_the_payment_writes_nothing_and_alarms(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    ident = make(migrated_db)
    wrong = Verified(payment_id=ident, result="approved", amount=1, currency="EUR")
    script("c1").expect("status", returns=wrong)
    with caplog.at_level(logging.ERROR):
        world.step(due())
    assert state(migrated_db)["facts"] == []
    assert [
        r.levelname
        for r in caplog.records
        if getattr(r, "event", "") == "reconcile.mismatch"
    ] == ["ERROR"]


# -- the term of an invoice ----------------------------------------------------------


def _invoice(url: str, key: str, exp: int) -> None:
    async def go() -> None:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                await create_invoice(
                    conn,
                    key=key,
                    v=1,
                    amount=50_000,
                    currency="EUR",
                    lang="en",
                    iat=IAT,
                    exp=exp,
                    status="open",
                    at=AT,
                )
        finally:
            await engine.dispose()

    asyncio.run(go())


def _invoices(url: str) -> object:
    return query_scalar(
        url,
        "SELECT json_agg(json_build_array(key, status) ORDER BY key) FROM invoices",
    )


def _facts(url: str) -> object:
    return query_scalar(
        url,
        "SELECT coalesce(json_agg(json_build_array(key, type) ORDER BY seq), '[]')"
        " FROM facts",
    )


def test_an_invoice_past_its_term_expires_once(world: World, migrated_db: str) -> None:
    now = int(AT.timestamp())
    _invoice(migrated_db, "k-past", now + 60)
    _invoice(migrated_db, "k-edge", now + 120)
    _invoice(migrated_db, "k-future", now + 121)
    world.step(AT + timedelta(seconds=120))
    world.step(AT + timedelta(seconds=120))
    assert _invoices(migrated_db) == [
        ["k-edge", "expired"],
        ["k-future", "open"],
        ["k-past", "expired"],
    ]
    assert _facts(migrated_db) == [
        ["k-past", "invoice.expired"],
        ["k-edge", "invoice.expired"],
    ]


def test_a_failure_of_a_step_is_logged_and_the_next_goes_on(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    execute(migrated_db, "ALTER TABLE invoices RENAME TO invoices_gone")
    with caplog.at_level(logging.WARNING):
        world.step(due())
    found = [
        getattr(r, "ctx", None)
        for r in caplog.records
        if getattr(r, "event", "") == "reconcile.failed"
    ]
    assert found == [{"error": "ProgrammingError"}]


# -- the memory of the odd orders (DM-334) -------------------------------------------


@pytest.fixture
def fair(tmp_path: Path, migrated_db: str) -> Iterator[FairWorld]:
    made = FairWorld(tmp_path / "fair", migrated_db)
    yield made
    asyncio.run(made.client.aclose())
    asyncio.run(made.engine.dispose())


def odd_step(world: FairWorld, ident: object, answer: object = None) -> None:
    """One step: ``c1`` answers ``answer`` of the payment -- odd unless
    given, then its probe is in form."""
    plan = script("c1")
    if answer is None:
        plan.expect("status", given=ident, returns=OrderOdd(payment_id=ident))  # type: ignore[arg-type]
        plan.expect("probe", returns=None)
    else:
        plan.expect("status", given=ident, returns=answer)
    world.step()


def odd_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        getattr(r, "event", "")
        for r in caplog.records
        if getattr(r, "event", "").startswith("reconcile.order_odd")
    ]


def test_an_answer_understood_lets_go_of_the_odd_order_s_line(
    fair: FairWorld, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Odd past its term -- logged; then ``pending`` understood -- the memory
    of the line is empty; odd again within ``ODD_LOG_S`` -- logged again, a
    new odd answer. X is: the line kept, the third step would log nothing."""
    [ident] = payments(migrated_db, ("c1", 0))
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        odd_step(fair, ident)
        assert [*fair.reconciler._odd_logged] == [ident]
        odd_step(fair, ident, verdict(ident, "pending"))
        assert fair.reconciler._odd_logged == {}
        assert fair.reconciler._overdue == {}
        odd_step(fair, ident)
    assert odd_lines(caplog) == ["reconcile.order_odd_overdue"] * 2
    assert status_of(migrated_db, ident) == "pending"


@pytest.mark.parametrize(
    "at", [AT + timedelta(seconds=120), LATE], ids=["within-term", "past-term"]
)
def test_an_odd_order_ended_by_a_callback_leaves_the_memory(
    fair: FairWorld, migrated_db: str, at: datetime
) -> None:
    """Odd within its term (logged, not counted) or past it (logged and
    counted); a callback pays it out of the task; the next step -- nothing
    of it is asked, nothing of it stays: neither its line nor its count."""
    [ident] = payments(migrated_db, ("c1", 0))
    fair.at = at
    odd_step(fair, ident)
    assert [*fair.reconciler._odd_logged] == [ident]
    assert apply(migrated_db, ident, approved(ident), at=at) == "applied"
    fair.step()  # the strict fake: nothing planned, nothing asked
    assert fair.reconciler._odd_logged == {}
    assert fair.reconciler._overdue == {}
    assert fair.connections.details()["c1"] == {"state": "healthy", "failures": 0}


def test_an_odd_order_still_odd_keeps_its_line(
    fair: FairWorld, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The twin of the two above: odd, odd again -- the memory keeps it, one
    line in ``ODD_LOG_S``; nothing ended, nothing let go."""
    [ident] = payments(migrated_db, ("c1", 0))
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        odd_step(fair, ident)
        odd_step(fair, ident)
    assert [*fair.reconciler._odd_logged] == [ident]
    assert odd_lines(caplog) == ["reconcile.order_odd_overdue"]


def _declined_with_an_ask_open(url: str) -> uuid.UUID:
    """A payment of ``c1`` ``declined`` half an hour before ``LATE``, its
    ``control`` ask open (due a quarter of an hour before ``LATE``)."""
    [ident] = payments(url, ("c1", 0))
    ended = LATE - timedelta(minutes=30)
    assert apply(url, ident, verdict(ident, "declined"), at=ended) == "applied"
    assert (
        query_scalar(url, "SELECT count(*) FROM payment_asks WHERE ended_at IS NULL")
        == 1
    )
    return ident


def test_an_odd_answer_to_an_ask_open_is_logged_once(
    fair: FairWorld, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The dispatcher's twin of DM-334: ``declined``, an ask open, the agent
    odd three steps running -- one line, the memory keeps it: the payment is
    still started (an ask open), not ``created`` nor ``pending``. Then the
    agent answers ``declined``, understood: the ask ends, the line leaves."""
    ident = _declined_with_an_ask_open(migrated_db)
    fair.at = LATE + timedelta(days=1)
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        for _ in range(3):
            odd_step(fair, ident)
    assert odd_lines(caplog) == ["reconcile.order_odd"]
    assert [*fair.reconciler._odd_logged] == [ident]
    odd_step(fair, ident, verdict(ident, "declined"))
    assert (
        query_scalar(
            migrated_db, "SELECT count(*) FROM payment_asks WHERE ended_at IS NULL"
        )
        == 0
    )
    assert fair.reconciler._odd_logged == {}


def test_an_ask_ended_out_of_the_task_lets_go_of_the_line(
    fair: FairWorld, migrated_db: str
) -> None:
    """``declined``, an ask open, odd; then the agent's ``approved`` asked
    after the ask (the callback's question, ``app.payments``, out of the
    task) pays it and ends the ask; the next step -- nothing asked, nothing
    of it stays."""
    ident = _declined_with_an_ask_open(migrated_db)
    fair.at = LATE + timedelta(days=1)
    odd_step(fair, ident)
    assert [*fair.reconciler._odd_logged] == [ident]
    paid = apply(
        migrated_db,
        ident,
        approved(ident),
        at=fair.at,
        asked_at=fair.at - timedelta(seconds=1),
    )
    assert paid == "applied"
    fair.step()  # the strict fake: nothing planned, nothing asked
    assert fair.reconciler._odd_logged == {}
