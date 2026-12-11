"""An odd order ends with its term (DM-282).

Before, an order the agent answered oddly (``OrderOdd``, DM-281) stayed
``pending`` and was asked every step until its rows were deleted -- three
years of calls to the merchant's agent. Now, once the step's ``probe`` says
the agent answers as itself, an odd order past its term at the agent ends as
an ``Unknown`` one does: ``pending -> expired`` with ``invoice.attempt_failed``
``attempt_expired`` (``created -> failed`` with ``agent_unavailable``), the log
``reconcile.order_odd_expired``; it is never asked again. A success the agent
sends later is a late payment, ``expired -> approved`` with ``invoice.paid``
(TZ 9.6).

One term for one notion (the dispatcher's answer to the gate): the term
given to the agent -- the action's ``expires_at``, or with no action,
``created_at`` and the connection's ``attempt.lifetime_s`` of now -- for
``OrderOdd`` and ``Unknown`` alike. Changed by it for ``Unknown``: an
attempt with an action whose ``lifetime_s`` was changed afterwards ends at
the term it was given, not at the configuration's of now.

The agent is the strict fake: a ``status`` the test did not plan is red --
"never asked again" is measured.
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
    LATE,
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


def odd_step(world: World, ident: uuid.UUID, probe: bool = True) -> None:
    plan = script("c1")
    plan.expect("status", given=ident, returns=odd(ident))
    if probe:
        plan.expect("probe", returns=None)
    else:
        plan.expect("probe", raises=RuntimeError("not of the form"))
    world.step()


# -- past the term -------------------------------------------------------------------


def test_an_odd_order_past_its_term_expires_and_is_never_asked_again(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    [strange] = payments(migrated_db, ("c1", 0))
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        odd_step(world, strange)
        world.step()  # the strict fake: no status of it any more
        world.step()
    assert status_of(migrated_db, strange) == "expired"
    assert facts(migrated_db) == [
        ("invoice.attempt_failed", '{"code": "attempt_expired"}', world.at)
    ]
    assert events(caplog, "reconcile.order_odd_expired") == [str(strange)]
    assert events(caplog, "reconcile.order_odd") == []


def test_an_odd_order_exactly_at_its_term_expires(
    world: World, migrated_db: str
) -> None:
    [strange] = payments(migrated_db, ("c1", 0))
    world.at = AT + TERM  # created at AT: its term
    odd_step(world, strange)
    assert status_of(migrated_db, strange) == "expired"


def test_an_odd_order_just_before_its_term_is_left(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The edge of the one above: DM-281 unchanged within the term."""
    [strange] = payments(migrated_db, ("c1", 0))
    world.at = AT + TERM - timedelta(microseconds=1)
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        odd_step(world, strange)
    assert status_of(migrated_db, strange) == "pending"
    assert facts(migrated_db) == []
    assert events(caplog, "reconcile.order_odd") == [str(strange)]


def test_a_format_changed_expires_nothing(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Past the term, but the probe is not in form either: the odd answer
    says nothing of the order -- it is left, nothing logged of it."""
    [strange] = payments(migrated_db, ("c1", 0))
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        odd_step(world, strange, probe=False)
    assert status_of(migrated_db, strange) == "pending"
    assert facts(migrated_db) == []
    assert events(caplog, "reconcile.order_odd_expired") == []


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


def test_an_odd_order_still_created_fails_past_its_term(
    world: World, migrated_db: str
) -> None:
    strange = created(migrated_db)
    odd_step(world, strange)
    assert status_of(migrated_db, strange) == "failed"
    assert facts(migrated_db) == [
        ("invoice.attempt_failed", '{"code": "agent_unavailable"}', world.at)
    ]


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


def test_an_action_s_shorter_term_ends_an_odd_order(
    tmp_path: Path, migrated_db: str
) -> None:
    """The pair: ``lifetime_s`` two hours now, the order was given ten
    minutes -- at one hour it is past its term."""
    world = World(tmp_path / "set", migrated_db, lifetime_s=7200)
    try:
        [strange] = payments(migrated_db, ("c1", 0))
        act(migrated_db, strange, AT + timedelta(minutes=10))
        odd_step(world, strange)
        assert status_of(migrated_db, strange) == "expired"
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


def test_a_success_after_the_expiry_is_a_late_payment(
    world: World, migrated_db: str
) -> None:
    """The agent's ``approved`` after the odd order expired, asked of it after
    the expiry was written (DM-288): the function of every outcome
    (``settle``) takes ``expired -> approved`` and the invoice is paid; the
    same answer again writes nothing. Changed by DM-288: an ``approved`` over
    an unpaid end counts only as the agent's status asked after that end
    (the test ``test_refund_late.py`` has the callback's way to it)."""
    [strange] = payments(migrated_db, ("c1", 0))
    odd_step(world, strange)
    asked = LATE + timedelta(seconds=1)
    later = LATE + timedelta(seconds=2)
    approved = verdict(strange, "approved")
    assert apply(migrated_db, strange, approved, asked, later) == "applied"
    assert apply(migrated_db, strange, approved, asked, later) == "kept"
    assert status_of(migrated_db, strange) == "approved"
    assert [row[:2] for row in facts(migrated_db)] == [
        ("invoice.attempt_failed", '{"code": "attempt_expired"}'),
        ("invoice.paid", '{"amount": 50000, "currency": "EUR"}'),
    ]


def test_a_success_first_leaves_nothing_to_expire(migrated_db: str) -> None:
    """The other order of the race: ``approved`` first, the odd answer past
    the term after it -- ``kept``."""
    [strange] = payments(migrated_db, ("c1", 0))
    assert apply(migrated_db, strange, verdict(strange, "approved")) == "applied"
    assert apply(migrated_db, strange, odd(strange)) == "kept"
    assert status_of(migrated_db, strange) == "approved"
    assert [row[0] for row in facts(migrated_db)] == ["invoice.paid"]


def test_the_expiry_and_a_success_at_once_make_one_payment(migrated_db: str) -> None:
    """A third holder keeps the invoice's row; the expiry and the success
    (the agent's callback) wait on it, each in its own transaction; it lets
    go -- whichever comes first, the payment is ``approved`` and the invoice
    paid, once. Changed by DM-288: when the expiry comes first, the callback's
    ``approved`` finds an unpaid end and is ``confirm``, nothing written; the
    agent's status asked after the expiry (the callback's way, app.payments)
    then pays it."""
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
            expiry, success = await asyncio.gather(*tasks)
            assert (expiry, success) in (("applied", "confirm"), ("kept", "applied"))
        finally:
            for engine in engines:
                await engine.dispose()

    asyncio.run(go())
    if status_of(migrated_db, strange) == "expired":
        asked = LATE + timedelta(seconds=1)
        later = LATE + timedelta(seconds=2)
        approved = verdict(strange, "approved")
        assert apply(migrated_db, strange, approved, asked, later) == "applied"
    assert status_of(migrated_db, strange) == "approved"
    paid = [row for row in facts(migrated_db) if row[0] == "invoice.paid"]
    assert len(paid) == 1
