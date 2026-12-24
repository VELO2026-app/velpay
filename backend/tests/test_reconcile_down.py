"""An agent down holds no step of the reconciliation (DM-290).

Before, the step asked its payments one by one; a finishing connection
(DM-285) has no health, so with its agent hanging each of its payments
waited the timeout of ``status`` -- a step of ``min(K, BATCH)`` timeouts,
every step, while the payments of the healthy connections and the terms of
the invoices waited. An offered connection that failed in the middle of a
batch was asked for the rest of it too.

Now a connection whose call fails in a step is not asked again in that step
-- offered or finishing -- and its odd orders are not probed; the others are
asked as before. A finishing connection then rests for its
``health.retry_s`` by the clock of the reconciliation: no health counted,
nothing in ``/health``, no ``profile.changed``. When its agent is back, its
payments are finished.

The agent is the strict fake, its timeout of ``status`` 0.3 s: a call not
planned, or one planned and not made, is red -- "asked once" and "not
asked" are measured by the calls; one test bounds the step by the clock on
the wall as well. ``c1`` is offered, ``c2`` switched off with its secrets:
finishing, ``retry_s`` 60.
"""

import asyncio
import time
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from app.agents.interface import OrderOdd
from tests.fakes import connection, script
from tests.test_callback import facts
from tests.test_finishing import World
from tests.test_reconcile import approved
from tests.test_reconcile_fair import LATE, payments, status_of

RETRY_S = 60
TIMEOUT_S = 0.3
"""The fake agent's timeout of ``status`` (tests/fakes.py)."""


@pytest.fixture
def world(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    made = World(
        tmp_path / "set",
        migrated_db,
        {
            "c1": connection(failures=10),
            "c2": connection(enabled=False, retry_s=RETRY_S),
        },
        ["c1", "c2"],
        named=["c1"],
    )
    yield made
    made.close()


def step(world: World, after_s: float = 0) -> float:
    """One step at ``LATE`` + ``after_s``; how long it took on the wall."""
    world.at = LATE + timedelta(seconds=after_s)
    started = time.monotonic()
    asyncio.run(world.reconciler.step())
    return time.monotonic() - started


def on_c2_then_c1(url: str, k: int = 20) -> tuple[list[uuid.UUID], uuid.UUID]:
    """``k`` payments of ``c2``, then one of ``c1`` -- last in the walk."""
    made = payments(url, *[("c2", n) for n in range(k)], ("c1", k))
    return made[:k], made[k]


def statuses(url: str, idents: list[uuid.UUID]) -> list[str]:
    return [status_of(url, ident) for ident in idents]


# -- a finishing agent down ----------------------------------------------------------


def test_a_hanging_finishing_agent_does_not_hold_the_step(
    world: World, migrated_db: str
) -> None:
    """20 payments of ``c2``, its agent hanging, and one of ``c1`` after
    them: ``c2`` asked once, ``c1`` asked and paid; the step is not 20
    timeouts long (6 s) but less than 5 (1.5 s)."""
    on_c2, healthy = on_c2_then_c1(migrated_db)
    script("c2").expect("status", given=on_c2[0], hangs=True)
    script("c1").expect("status", given=healthy, returns=approved(healthy))
    took = step(world)
    assert took < 5 * TIMEOUT_S, took
    assert status_of(migrated_db, healthy) == "approved"
    assert statuses(migrated_db, on_c2) == ["pending"] * 20
    assert facts(migrated_db) == ["invoice.paid"]


def test_an_erring_finishing_agent_is_asked_once_a_step(
    world: World, migrated_db: str
) -> None:
    on_c2, healthy = on_c2_then_c1(migrated_db)
    script("c2").expect("status", given=on_c2[0], raises=RuntimeError("down"))
    script("c1").expect("status", given=healthy, returns=approved(healthy))
    step(world)
    assert status_of(migrated_db, healthy) == "approved"
    assert statuses(migrated_db, on_c2) == ["pending"] * 20


def test_a_finishing_connection_waits_its_retry_s(
    world: World, migrated_db: str
) -> None:
    """Failed at ``LATE``: not asked at + 30 s nor at + 59 s; asked at + 60 s,
    fails again -- rests again from there; asked at + 120 s."""
    [ident] = payments(migrated_db, ("c2", 0))
    plan = script("c2")
    plan.expect("status", given=ident, raises=RuntimeError("down"))
    step(world)
    step(world, 30)
    step(world, RETRY_S - 1)
    assert plan.taken == [("status", ident)]
    plan.expect("status", given=ident, raises=RuntimeError("down"))
    step(world, RETRY_S)
    step(world, 2 * RETRY_S - 1)
    assert len(plan.taken) == 2
    plan.expect("status", given=ident, returns=approved(ident))
    step(world, 2 * RETRY_S)
    assert status_of(migrated_db, ident) == "approved"


def test_a_finishing_agent_back_finishes_its_payments(
    world: World, migrated_db: str
) -> None:
    """The agent hangs, rests, comes back: every payment of ``c2`` is asked
    and paid -- none is lost by the rest.

    Changed by DM-393: the one the agent hung on is asked last."""
    on_c2, healthy = on_c2_then_c1(migrated_db)
    script("c2").expect("status", given=on_c2[0], hangs=True)
    script("c1").expect("status", given=healthy, returns=approved(healthy))
    step(world)
    for ident in (*on_c2[1:], on_c2[0]):
        script("c2").expect("status", given=ident, returns=approved(ident))
    step(world, RETRY_S)
    assert statuses(migrated_db, on_c2) == ["approved"] * 20
    assert facts(migrated_db) == ["invoice.paid"] * 21


def test_a_failed_probe_rests_a_finishing_connection(
    world: World, migrated_db: str
) -> None:
    """An odd answer, then a probe not in form: the agent is down as much as
    by a failed ``status`` -- not asked again before ``retry_s``."""
    [ident] = payments(migrated_db, ("c2", 0))
    plan = script("c2")
    plan.expect("status", given=ident, returns=OrderOdd(payment_id=ident))
    plan.expect("probe", raises=RuntimeError("down"))
    step(world)
    step(world, RETRY_S - 1)
    assert len(plan.taken) == 2
    plan.expect("status", given=ident, returns=approved(ident))
    step(world, RETRY_S)
    assert status_of(migrated_db, ident) == "approved"


def test_the_rest_touches_no_health_and_no_profile_fact(
    world: World, migrated_db: str
) -> None:
    """DM-285: a finishing connection's failures are not its health -- the
    rest changes nothing of ``/health`` and calls no ``on_change``
    (``profile.changed``), its agent down or back."""
    on_c2, healthy = on_c2_then_c1(migrated_db, 1)
    before = world.connections.details()
    assert before["c2"] == {"state": "disabled", "failures": 0}
    script("c2").expect("status", given=on_c2[0], raises=RuntimeError("down"))
    script("c1").expect("status", given=healthy, returns=approved(healthy))
    step(world)
    assert world.connections.details() == before
    assert world.connections.available() == frozenset({"c1"})
    script("c2").expect("status", given=on_c2[0], returns=approved(on_c2[0]))
    step(world, RETRY_S)
    assert world.connections.details() == before
    assert world.changes == 0


# -- an offered connection down in a step --------------------------------------------


def test_an_offered_connection_failing_midway_is_skipped_for_the_step(
    world: World, migrated_db: str
) -> None:
    """Five payments of ``c1`` and one of ``c2`` after them: ``c1`` answers
    two, fails the third -- the fourth and the fifth are not asked; ``c2``'s
    is. The failure is counted once: what was not asked did not fail."""
    *on_c1, finishing = payments(migrated_db, *[("c1", n) for n in range(5)], ("c2", 5))
    plan = script("c1")
    plan.expect("status", given=on_c1[0], returns=approved(on_c1[0]))
    plan.expect("status", given=on_c1[1], returns=approved(on_c1[1]))
    plan.expect("status", given=on_c1[2], raises=RuntimeError("down"))
    script("c2").expect("status", given=finishing, returns=approved(finishing))
    step(world)
    assert statuses(migrated_db, on_c1) == ["approved"] * 2 + ["pending"] * 3
    assert status_of(migrated_db, finishing) == "approved"
    assert world.connections.details()["c1"] == {"state": "healthy", "failures": 1}


def test_an_offered_connection_is_asked_again_the_next_step(
    world: World, migrated_db: str
) -> None:
    """No rest for an offered connection: its health says when it is down
    (``available()``); the next step asks it again.

    Changed by DM-393: the order it failed on last, not first."""
    on_c1 = payments(migrated_db, *[("c1", n) for n in range(3)])
    plan = script("c1")
    plan.expect("status", given=on_c1[0], raises=RuntimeError("down"))
    step(world)
    for ident in (*on_c1[1:], on_c1[0]):
        plan.expect("status", given=ident, returns=approved(ident))
    step(world, 30)
    assert statuses(migrated_db, on_c1) == ["approved"] * 3


def test_odd_orders_of_a_connection_down_are_not_probed(
    world: World, migrated_db: str
) -> None:
    """An odd answer, then a failure of the same connection in the step: the
    probe for the odd one is a call of a connection down -- not made; the
    odd order is left as it is, asked again later."""
    first, second = payments(migrated_db, ("c1", 0), ("c1", 1))
    plan = script("c1")
    plan.expect("status", given=first, returns=OrderOdd(payment_id=first))
    plan.expect("status", given=second, raises=RuntimeError("down"))
    step(world)
    assert statuses(migrated_db, [first, second]) == ["pending", "pending"]


def test_skipped_payments_are_asked_on_the_next_round(
    world: World, migrated_db: str
) -> None:
    """60 payments of ``c1`` -- more than ``BATCH`` (50): the first fails,
    the 49 after it in the batch are skipped; the cursor goes on to the ten
    after the batch, then the walk starts again and finds the 50 left. None
    is lost.

    Changed by DM-393: of the 50 left, the first is asked last."""
    on_c1 = payments(migrated_db, *[("c1", n) for n in range(60)])
    plan = script("c1")
    plan.expect("status", given=on_c1[0], raises=RuntimeError("down"))
    step(world)
    for ident in on_c1[50:]:
        plan.expect("status", given=ident, returns=approved(ident))
    step(world, 30)
    for ident in (*on_c1[1:50], on_c1[0]):
        plan.expect("status", given=ident, returns=approved(ident))
    step(world, 60)
    assert statuses(migrated_db, on_c1) == ["approved"] * 60
