"""An odd order past its term is not closed (DM-314; was DM-282).

DM-282 ended an order the agent answered oddly (``OrderOdd``, DM-281) with
its term at the agent, as an ``Unknown`` one: ``pending -> expired``. DM-314
took that back (TZ 10.9): none is closed unpaid without the agent's last
answer understood -- an odd status may be a new final "paid", and the agent
does not send its callback again (TZ 13.2). Now, once the step's ``probe``
says the agent answers as itself, an odd order past its term at the agent is
left ``created`` or ``pending``, asked on every round, logged as an error
(``reconcile.order_odd_overdue``, at most once in ``ODD_LOG_S``) and counted
for ``/health`` (``odd``, by connection, no order nor amount). A later
answer understood settles it as any: ``Approved`` pays it.

One term for one notion (DM-282, kept): the term given to the agent -- the
action's ``expires_at``, or with no action, ``created_at`` and the
connection's ``attempt.lifetime_s`` of now -- for ``OrderOdd`` (overdue) and
``Unknown`` (ended) alike.

The agent is the strict fake: a ``status`` the test did not plan is red --
"asked on" is measured.
"""

import asyncio
import logging
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.interface import OrderOdd, Unknown, Verified
from app.database import make_engine
from app.ledger import create_invoice, create_payment, write_action
from app.models import THREE_YEARS_S
from app.settle import settle
from tests.fakes import script
from tests.test_reconcile_fair import (
    AT,
    IAT,
    World,
    payments,
    status_of,
    verdict,
)

TERM = timedelta(seconds=900)
"""``attempt.lifetime_s`` of the world, unless a test says otherwise."""


@pytest.fixture
def world(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    made = World(tmp_path / "set", migrated_db)
    yield made
    asyncio.run(made.client.aclose())
    asyncio.run(made.engine.dispose())


def odd(ident: uuid.UUID) -> OrderOdd:
    return OrderOdd(payment_id=ident)


def events(caplog: pytest.LogCaptureFixture, event: str) -> list[str]:
    return [
        r.ctx["payment"]  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == event
    ]


def facts(url: str) -> list[tuple[object, ...]]:
    async def go() -> list[tuple[object, ...]]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                found = await conn.execute(
                    text(
                        "SELECT type, data::text, at FROM facts"
                        " WHERE kind = 'invoice' ORDER BY seq"
                    )
                )
                return [tuple(row) for row in found]
        finally:
            await engine.dispose()

    return asyncio.run(go())


def act(url: str, payment_id: uuid.UUID, expires_at: datetime) -> None:
    """The action of ``payment_id``, with the term ``expires_at`` given."""

    async def go() -> None:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                invoice_id = (
                    await conn.execute(
                        text("SELECT invoice_id FROM payments WHERE id = :id"),
                        {"id": payment_id},
                    )
                ).scalar_one()
                await write_action(
                    conn,
                    payment_id=payment_id,
                    invoice_id=invoice_id,
                    kind="external",
                    url="https://pay.fake-agent.example/pay/1",
                    params={},
                    expires_at=expires_at,
                    at=AT,
                )
        finally:
            await engine.dispose()

    asyncio.run(go())


def odd_of(world: World) -> object:
    """The ``odd`` of ``c1`` in ``/health``, ``None`` with none."""
    return world.connections.details()["c1"].get("odd")  # type: ignore[union-attr]


def odd_step(world: World, ident: uuid.UUID, probe: bool = True) -> None:
    plan = script("c1")
    plan.expect("status", given=ident, returns=odd(ident))
    if probe:
        plan.expect("probe", returns=None)
    else:
        plan.expect("probe", raises=RuntimeError("not of the form"))
    world.step()


# -- past the term -------------------------------------------------------------------


def test_an_odd_order_past_its_term_is_not_closed_and_asked_on(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    [strange] = payments(migrated_db, ("c1", 0))
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        odd_step(world, strange)
        odd_step(world, strange)  # the strict fake: asked again, probed again
    assert status_of(migrated_db, strange) == "pending"
    assert facts(migrated_db) == []
    assert odd_of(world) == 1
    assert events(caplog, "reconcile.order_odd_overdue") == [str(strange)]
    assert events(caplog, "reconcile.order_odd") == []


def test_an_odd_order_exactly_at_its_term_is_overdue(
    world: World, migrated_db: str
) -> None:
    [strange] = payments(migrated_db, ("c1", 0))
    world.at = AT + TERM  # created at AT: its term
    odd_step(world, strange)
    assert status_of(migrated_db, strange) == "pending"
    assert odd_of(world) == 1


def test_an_odd_order_just_before_its_term_is_left_and_not_counted(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The edge of the one above: DM-281 unchanged within the term."""
    [strange] = payments(migrated_db, ("c1", 0))
    world.at = AT + TERM - timedelta(microseconds=1)
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        odd_step(world, strange)
    assert status_of(migrated_db, strange) == "pending"
    assert facts(migrated_db) == []
    assert odd_of(world) is None
    assert events(caplog, "reconcile.order_odd") == [str(strange)]


def test_a_format_changed_counts_no_odd_order(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Past the term, but the probe is not in form either: the odd answer
    says nothing of the order -- left, nothing logged nor counted of it."""
    [strange] = payments(migrated_db, ("c1", 0))
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        odd_step(world, strange, probe=False)
    assert status_of(migrated_db, strange) == "pending"
    assert facts(migrated_db) == []
    assert odd_of(world) is None
    assert events(caplog, "reconcile.order_odd_overdue") == []


def created(url: str) -> uuid.UUID:
    """An attempt still ``created`` -- its page never moved it -- at ``AT``."""

    async def go() -> uuid.UUID:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                invoice_id = await create_invoice(
                    conn,
                    key="k-c",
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
                return await create_payment(
                    conn,
                    invoice_id=invoice_id,
                    channel="card",
                    connection="c1",
                    charge=50_750,
                    fee=750,
                    currency="EUR",
                    at=AT,
                )
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_an_odd_order_still_created_is_not_failed_past_its_term(
    world: World, migrated_db: str
) -> None:
    strange = created(migrated_db)
    odd_step(world, strange)
    assert status_of(migrated_db, strange) == "created"
    assert facts(migrated_db) == []
    assert odd_of(world) == 1


# -- the term given to the agent -----------------------------------------------------


def test_the_term_of_an_odd_order_is_its_action_s(
    world: World, migrated_db: str
) -> None:
    """``lifetime_s`` is 900 now; the order was given two hours: at one hour
    it lives -- left."""
    [strange] = payments(migrated_db, ("c1", 0))
    act(migrated_db, strange, AT + timedelta(hours=2))
    odd_step(world, strange)
    assert status_of(migrated_db, strange) == "pending"
    assert odd_of(world) is None


def test_an_action_s_shorter_term_makes_an_odd_order_overdue(
    tmp_path: Path, migrated_db: str
) -> None:
    """The pair: ``lifetime_s`` two hours now, the order was given ten
    minutes -- at one hour it is past its term."""
    world = World(tmp_path / "set", migrated_db, lifetime_s=7200)
    try:
        [strange] = payments(migrated_db, ("c1", 0))
        act(migrated_db, strange, AT + timedelta(minutes=10))
        odd_step(world, strange)
        assert status_of(migrated_db, strange) == "pending"
        assert odd_of(world) == 1
    finally:
        asyncio.run(world.client.aclose())
        asyncio.run(world.engine.dispose())


def test_the_term_of_an_unknown_order_is_its_action_s(
    world: World, migrated_db: str
) -> None:
    """Changed by DM-282 for ``Unknown``: the term given to the agent, not
    the configuration's of now -- given two hours, at one hour it lives,
    though ``lifetime_s`` is 900 now."""
    [lost] = payments(migrated_db, ("c1", 0))
    act(migrated_db, lost, AT + timedelta(hours=2))
    script("c1").expect("status", given=lost, returns=Unknown(payment_id=lost))
    world.step()
    assert status_of(migrated_db, lost) == "pending"


def test_an_unknown_order_without_action_keeps_the_configuration_s_term(
    world: World, migrated_db: str
) -> None:
    """As before DM-282: no action, the term of ``lifetime_s`` of now."""
    [lost] = payments(migrated_db, ("c1", 0))
    script("c1").expect("status", given=lost, returns=Unknown(payment_id=lost))
    world.step()
    assert status_of(migrated_db, lost) == "expired"


# -- a late payment and the race -----------------------------------------------------


def apply(
    url: str,
    ident: uuid.UUID,
    outcome: Verified | OrderOdd,
    asked_at: datetime | None = None,
    at: datetime = AT + timedelta(hours=1),
) -> str:
    async def go() -> str:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                return await settle(
                    conn, ident, outcome, "c1", 900, at, asked_at=asked_at
                )
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_an_approved_after_odd_answers_past_the_term_pays(
    world: World, migrated_db: str
) -> None:
    """The dispatcher's test of DM-314: an odd answer past the term of the
    attempt -- not ``expired``, ``odd`` 1 in ``/health``; then the agent says
    ``Approved`` -- paid, and the count is empty."""
    [strange] = payments(migrated_db, ("c1", 0))
    odd_step(world, strange)
    assert status_of(migrated_db, strange) == "pending"
    assert odd_of(world) == 1
    script("c1").expect("status", given=strange, returns=verdict(strange, "approved"))
    world.step()
    assert status_of(migrated_db, strange) == "approved"
    assert [row[:2] for row in facts(migrated_db)] == [
        ("invoice.paid", '{"amount": 50000, "currency": "EUR"}'),
    ]
    assert odd_of(world) is None


def test_a_payment_odd_past_its_term_is_not_closed_after_a_restart(
    tmp_path: Path, world: World, migrated_db: str
) -> None:
    """The count lives in the memory of the task: a new one (a restart)
    starts with none -- and the payment is still not closed, the rule is
    ``settle``'s, of each fresh answer; the first round counts it again."""
    [strange] = payments(migrated_db, ("c1", 0))
    odd_step(world, strange)
    assert odd_of(world) == 1
    again = World(tmp_path / "again", migrated_db)
    try:
        again.at = world.at
        assert odd_of(again) is None
        odd_step(again, strange)
        assert status_of(migrated_db, strange) == "pending"
        assert facts(migrated_db) == []
        assert odd_of(again) == 1
    finally:
        asyncio.run(again.client.aclose())
        asyncio.run(again.engine.dispose())


def test_a_payment_ended_by_a_callback_leaves_the_count(
    world: World, migrated_db: str
) -> None:
    """Ended elsewhere -- a callback understood -- it is neither ``created``
    nor ``pending``: never asked again, and out of the count at the next
    step."""
    [strange] = payments(migrated_db, ("c1", 0))
    odd_step(world, strange)
    assert odd_of(world) == 1
    assert apply(migrated_db, strange, verdict(strange, "declined")) == "applied"
    world.step()  # the strict fake: no status of it any more
    assert odd_of(world) is None


def test_a_success_first_leaves_nothing_overdue(migrated_db: str) -> None:
    """``approved`` first, the odd answer past the term after it --
    ``kept``: the payment is no longer started."""
    [strange] = payments(migrated_db, ("c1", 0))
    assert apply(migrated_db, strange, verdict(strange, "approved")) == "applied"
    assert apply(migrated_db, strange, odd(strange)) == "kept"
    assert status_of(migrated_db, strange) == "approved"
    assert [row[0] for row in facts(migrated_db)] == ["invoice.paid"]


def test_an_odd_answer_and_a_success_at_once_make_one_payment(
    migrated_db: str,
) -> None:
    """A third holder keeps the invoice's row; the odd answer past the term
    and the success (the agent's callback) wait on it, each in its own
    transaction; it lets go -- whichever comes first, the payment is
    ``approved`` and the invoice paid, once: the odd answer writes nothing
    either way (DM-314; DM-282 had it expire first)."""
    [strange] = payments(migrated_db, ("c1", 0))

    async def go() -> None:
        engines = [make_engine(migrated_db) for _ in range(3)]
        try:
            async with engines[0].begin() as holder:
                await holder.execute(
                    text("SELECT 1 FROM invoices WHERE key = 'k-0' FOR UPDATE")
                )

                async def one(engine: AsyncEngine, outcome: Verified | OrderOdd) -> str:
                    async with engine.begin() as conn:
                        return await settle(
                            conn, strange, outcome, "c1", 900, AT + timedelta(hours=1)
                        )

                tasks = [
                    asyncio.create_task(one(engines[1], odd(strange))),
                    asyncio.create_task(one(engines[2], verdict(strange, "approved"))),
                ]
                await asyncio.sleep(0.3)
                assert not any(task.done() for task in tasks)
            odd_one, success = await asyncio.gather(*tasks)
            assert (odd_one, success) in (("overdue", "applied"), ("kept", "applied"))
        finally:
            for engine in engines:
                await engine.dispose()

    asyncio.run(go())
    assert status_of(migrated_db, strange) == "approved"
    paid = [row for row in facts(migrated_db) if row[0] == "invoice.paid"]
    assert len(paid) == 1
