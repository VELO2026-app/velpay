"""An odd order in the reconciliation does not take the connection down
(DM-281).

Before, an answer of Check Status not of the agent's form was an error of
the connection: one order the agent answers strangely, asked every round,
took the merchant down. Now the adapter answers ``OrderOdd`` for it; the
boundary counts it neither as a success nor as an error; the step asks the
connection's ``probe`` once for all its odd answers: in form -- each order
is logged (``reconcile.order_odd``, at most once in ``ODD_LOG_S``) and left
as it is; not in form -- the agent changed its format, and that is counted,
as any error of the connection.

The agent is the strict fake: a ``probe`` not planned, or one planned and
not made, is red -- "once a step" is measured.
"""

import asyncio
import logging
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.agents.interface import OrderOdd
from app.reconcile import ODD_LOG_S
from tests.fakes import script
from tests.test_reconcile_fair import World, payments, status_of, verdict


@pytest.fixture
def world(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    """One reconciler over ``c1`` (``health.failures`` 3), as in the fair
    walk's tests. Changed by DM-282: the orders live two hours at the agent
    -- every test here is within their term, where an odd order is left as
    it is (``tests/test_odd_expiry.py`` is past it)."""
    made = World(tmp_path / "set", migrated_db, lifetime_s=7200)
    yield made
    asyncio.run(made.client.aclose())
    asyncio.run(made.engine.dispose())


def odd(ident: uuid.UUID) -> OrderOdd:
    return OrderOdd(payment_id=ident)


def logged(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.ctx["payment"]  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == "reconcile.order_odd"
    ]


def health(world: World) -> object:
    return world.reconciler._connections.details()["c1"]


def test_one_odd_order_does_not_take_the_connection_down(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    strange, fine = payments(migrated_db, ("c1", 0), ("c1", 1))
    plan = script("c1")
    plan.expect("status", given=strange, returns=odd(strange))
    plan.expect("status", given=fine, returns=verdict(fine, "approved"))
    plan.expect("probe", returns=None)
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        world.step()
    assert status_of(migrated_db, strange) == "pending"
    assert status_of(migrated_db, fine) == "approved"
    assert logged(caplog) == [str(strange)]
    assert health(world) == {"state": "healthy", "failures": 0}


def test_odd_orders_of_a_step_cost_one_probe(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Two odd orders, one step: one ``probe`` -- never a call of the agent
    per odd order (the dispatcher's bound)."""
    first, second = payments(migrated_db, ("c1", 0), ("c1", 1))
    plan = script("c1")
    plan.expect("status", given=first, returns=odd(first))
    plan.expect("status", given=second, returns=odd(second))
    plan.expect("probe", returns=None)
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        world.step()
    assert logged(caplog) == [str(first), str(second)]
    assert [call for call, _ in plan.taken].count("probe") == 1


def test_an_odd_order_is_logged_once_an_hour(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Asked every round, logged once in ``ODD_LOG_S``."""
    assert ODD_LOG_S == 3600
    [strange] = payments(migrated_db, ("c1", 0))
    plan = script("c1")
    for _ in range(3):
        plan.expect("status", given=strange, returns=odd(strange))
        plan.expect("probe", returns=None)
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        for _ in range(3):
            world.step()
    assert logged(caplog) == [str(strange)]


def test_a_format_changed_is_caught_by_the_probe(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Every order odd and the probe not in form either: counted, a step at a
    time; after ``health.failures`` (3) the connection is down -- and no
    order is logged as odd."""
    [strange] = payments(migrated_db, ("c1", 0))
    plan = script("c1")
    for _ in range(3):
        plan.expect("status", given=strange, returns=odd(strange))
        plan.expect("probe", raises=RuntimeError("not of the form"))
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        world.step()
        assert health(world) == {"state": "healthy", "failures": 1}
        world.step()
        world.step()
    assert health(world) == {"state": "unhealthy", "failures": 3}
    assert logged(caplog) == []
    assert status_of(migrated_db, strange) == "pending"


def test_an_odd_order_neither_counts_nor_clears_an_error(
    world: World, migrated_db: str
) -> None:
    """``OrderOdd`` alone is no success: an error counted before stays; the
    probe in form is a success of the connection, and clears it.

    Changed by DM-290: the error is of the step before. A connection whose
    call failed is not asked again in the same step (``app.reconcile``), so
    the error and the odd answer after it are of two steps now; the same
    payment is asked in each (the walk starts again: fewer than ``BATCH``)."""
    [first] = payments(migrated_db, ("c1", 0))
    plan = script("c1")
    plan.expect("status", given=first, raises=RuntimeError("down"))
    world.step()
    assert health(world) == {"state": "healthy", "failures": 1}
    plan.expect("status", given=first, returns=odd(first))
    plan.expect("probe", raises=RuntimeError("not of the form"))
    world.step()
    assert health(world) == {"state": "healthy", "failures": 2}
