"""The order a connection went down on is asked last (DM-393), and a refusal
of our key on a question of a payment started asks for a probe (DM-391).

DM-393. A step ends at the first failure, so an agent down gets one call a
step. Before, the next step began with the same order: one order the agent
always fails on was the only one ever asked -- on a finishing connection for
ever, on an offered one whenever a new payment took the counter back. Now it
goes behind the others; an agent down still gets one call a step.

DM-391. With no new payment nothing asked for a probe: a key the agent no
longer takes left the payments started waiting on a connection ``healthy``.

The agent is the strict fake: a call more, or in another order, is red. ``c1``
is offered, ``c2`` switched off with its secrets: finishing. Both rest or
wait less than ``STEP_S``, so each step here asks.
"""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from app.agents.interface import OrderOdd
from app.database import make_engine
from app.settle import settle
from tests import test_finishing
from tests.fakes import PATIENT_AGENTS, REPEATING_AGENTS, connection, script
from tests.test_agent_answers import FormError, Side, new, said
from tests.test_callback import facts
from tests.test_callback import verified as verdict
from tests.test_finishing import World
from tests.test_reconcile import approved
from tests.test_reconcile_fair import LATE, payments, status_of

STEP_S = 60
FAILURES = 3
HEALTHY = {"state": "healthy", "failures": 0}


class Timed(World):
    """The world of ``tests.test_finishing`` with one clock for the
    reconciliation and the boundary: seconds after ``LATE``."""

    def __init__(self, root: Path, url: str) -> None:
        config = {
            "c1": connection(failures=FAILURES, retry_s=STEP_S),
            "c2": connection(enabled=False, retry_s=STEP_S),
        }
        super().__init__(root, url, config, ["c1", "c2"], named=["c1"])
        self.connections._clock = lambda: (self.at - LATE).total_seconds()

    def steps(self, first: int, count: int = 1) -> None:
        for number in range(first, first + count):
            self.at = LATE + timedelta(seconds=number * STEP_S)
            asyncio.run(self.reconciler.step())

    def monitor(self, after_s: float) -> None:
        self.at = LATE + timedelta(seconds=after_s)
        asyncio.run(self.connections.probe_due())


@pytest.fixture
def world(tmp_path: Path, migrated_db: str) -> Iterator[Timed]:
    made = Timed(tmp_path / "set", migrated_db)
    yield made
    made.close()


def fails(on: str, order: uuid.UUID, http: int | None = 503) -> None:
    """The agent's answer nobody can use; ``None`` -- no answer at all."""
    if http is None:
        script(on).expect("status", given=order, hangs=True)
    else:
        script(on).expect("status", given=order, runs=said(http), raises=FormError("x"))


def answers(on: str, order: uuid.UUID, result: str = "approved") -> None:
    script(on).expect("status", given=order, returns=verdict(order, result))


def asked(on: str) -> list[object]:
    return [given for _, given in script(on).taken]


BOTH = pytest.mark.parametrize("on", ["c1", "c2"], ids=["offered", "finishing"])


# -- one order the agent always fails on (DM-393) ----------------------------------


@BOTH
@pytest.mark.parametrize("http", [500, 503, None, 429, 401, 403])
def test_one_order_failing_for_ever_does_not_hold_the_others(
    world: Timed, migrated_db: str, on: str, http: int | None
) -> None:
    """Three orders, the first failing always: the second and the third are
    asked by the next step and paid, the first after them and in every step
    since; it is closed by nothing."""
    bad, two, three = payments(migrated_db, (on, 0), (on, 1), (on, 2))
    fails(on, bad, http)
    world.steps(0)
    assert asked(on) == [bad]
    answers(on, two)
    answers(on, three)
    fails(on, bad, http)
    world.steps(1)
    assert [status_of(migrated_db, i) for i in (bad, two, three)] == [
        "pending",
        "approved",
        "approved",
    ]
    assert facts(migrated_db) == ["invoice.paid"] * 2
    fails(on, bad, http)
    world.steps(2)
    assert status_of(migrated_db, bad) == "pending"


@BOTH
def test_an_agent_down_gets_one_call_a_step_and_closes_nothing(
    world: Timed, migrated_db: str, on: str
) -> None:
    """5xx on everything: one call a step as before, of the next order each
    time, the first again once each has failed. An offered connection is
    unhealthy after as many steps as before and then not asked at all."""
    orders = payments(migrated_db, (on, 0), (on, 1), (on, 2), (on, 3))
    turns = [*orders, *orders[:2]] if on == "c2" else orders[:FAILURES]
    for number, order in enumerate(turns):
        fails(on, order)
        world.steps(number)
        assert asked(on) == turns[: number + 1]
    if on == "c1":
        world.steps(len(turns), 2)
        assert world.connections.details()[on] == {
            "state": "unhealthy",
            "failures": FAILURES,
        }
    assert {status_of(migrated_db, order) for order in orders} == {"pending"}
    assert facts(migrated_db) == []


@BOTH
def test_two_failing_orders_hold_the_others_two_steps_and_no_more(
    world: Timed, migrated_db: str, on: str
) -> None:
    """Each step puts one more to the end; of those put off, the one that
    failed last is the last."""
    a, b, good = payments(migrated_db, (on, 0), (on, 1), (on, 2))
    fails(on, a)
    world.steps(0)
    fails(on, b)
    world.steps(1)
    answers(on, good)
    fails(on, a)
    world.steps(2)
    assert status_of(migrated_db, good) == "approved"
    fails(on, b)
    world.steps(3)
    fails(on, a)
    world.steps(4)


@BOTH
def test_an_order_that_failed_once_has_its_place_again(
    world: Timed, migrated_db: str, on: str
) -> None:
    """Asked last by the next step, it answers: the step after it is in the
    order of the walk again."""
    one, two = payments(migrated_db, (on, 0), (on, 1))
    fails(on, one)
    world.steps(0)
    answers(on, two, "pending")
    answers(on, one, "pending")
    world.steps(1)
    answers(on, one, "pending")
    answers(on, two)
    world.steps(2)
    assert asked(on) == [one, two, one, one, two]


@BOTH
def test_an_answer_that_cannot_be_read_puts_nothing_off(
    world: Timed, migrated_db: str, on: str
) -> None:
    """DM-384: 404 takes no connection down, so its order keeps its place."""
    one, two = payments(migrated_db, (on, 0), (on, 1))
    for number in range(2):
        fails(on, one, 404)
        answers(on, two, "pending")
        world.steps(number)
    assert asked(on) == [one, two, one, two]


# -- behind the asks and the probe -------------------------------------------------


def _asks(url: str, on: str, orders: list[uuid.UUID]) -> None:
    """Unpaid ends, each with its ``control`` ask due at ``LATE``."""

    async def go() -> None:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                for order in orders:
                    at = LATE - timedelta(days=2)
                    ended = verdict(order, "declined")
                    assert await settle(conn, order, ended, on, 900, at) == "applied"
        finally:
            await engine.dispose()

    asyncio.run(go())


@BOTH
def test_a_payment_put_off_is_asked_after_the_asks(
    world: Timed, migrated_db: str, on: str
) -> None:
    """The only payment pending fails always, and a late payment waits in an
    ask: before, the ask was never reached."""
    bad, late = payments(migrated_db, (on, 0), (on, 1))
    _asks(migrated_db, on, [late])
    fails(on, bad)
    world.steps(0)
    assert status_of(migrated_db, late) == "declined"
    answers(on, late)
    fails(on, bad)
    world.steps(1)
    assert status_of(migrated_db, late) == "approved"


@BOTH
def test_a_failing_ask_does_not_hold_the_other_asks(
    world: Timed, migrated_db: str, on: str
) -> None:
    bad, late = payments(migrated_db, (on, 0), (on, 1))
    _asks(migrated_db, on, [bad, late])
    fails(on, bad)
    world.steps(0)
    answers(on, late)
    fails(on, bad)
    world.steps(1)
    assert status_of(migrated_db, late) == "approved"
    assert status_of(migrated_db, bad) == "declined"


@BOTH
def test_an_order_put_off_is_asked_after_the_probe_of_the_odd_ones(
    world: Timed, migrated_db: str, on: str
) -> None:
    """The odd order is told from a format changed, the failing one behind it
    or not; the agent is asked one probe a step."""
    bad, strange = payments(migrated_db, (on, 0), (on, 1))
    fails(on, bad)
    world.steps(0)
    script(on).expect("status", given=strange, returns=OrderOdd(payment_id=strange))
    script(on).expect("probe", returns=None)
    fails(on, bad)
    world.steps(1)
    assert world.reconciler._overdue == {strange: on}


@BOTH
def test_an_order_put_off_that_answers_oddly_costs_no_second_probe(
    world: Timed, migrated_db: str, on: str
) -> None:
    """Both odd: the agent answered as itself in this step already. Alone, the
    one put off has its probe in the same step."""
    first, second = payments(migrated_db, (on, 0), (on, 1))
    fails(on, first)
    world.steps(0)
    script(on).expect("status", given=second, returns=OrderOdd(payment_id=second))
    script(on).expect("probe", returns=None)
    script(on).expect("status", given=first, returns=OrderOdd(payment_id=first))
    world.steps(1)
    assert world.reconciler._overdue == {first: on, second: on}
    answers(on, first, "pending")
    fails(on, second)
    world.steps(2)
    script(on).expect("status", given=first, returns=verdict(first, "pending"))
    script(on).expect("status", given=second, returns=OrderOdd(payment_id=second))
    script(on).expect("probe", returns=None)
    world.steps(3)
    assert world.reconciler._overdue == {second: on}


@BOTH
def test_a_probe_not_in_form_leaves_the_orders_put_off_unasked(
    world: Timed, migrated_db: str, on: str
) -> None:
    """A failed probe is the connection down: one failure a step."""
    bad, strange = payments(migrated_db, (on, 0), (on, 1))
    fails(on, bad)
    world.steps(0)
    script(on).expect("status", given=strange, returns=OrderOdd(payment_id=strange))
    script(on).expect("probe", raises=FormError("x"))
    world.steps(1)
    assert script(on).problems() == []


# -- the memory of it --------------------------------------------------------------


def test_an_order_ended_by_a_callback_leaves_the_memory(
    world: Timed, migrated_db: str
) -> None:
    ended, waits = payments(migrated_db, ("c2", 0), ("c2", 1))
    fails("c2", ended)
    world.steps(0)
    assert world.reconciler._put_off == {ended: "c2"}

    async def paid() -> None:
        async with world.engine.begin() as conn:
            at = LATE + timedelta(seconds=1)
            assert (
                await settle(conn, ended, approved(ended), "c2", 900, at) == "applied"
            )

    asyncio.run(paid())
    fails("c2", waits)
    world.steps(1)
    assert world.reconciler._put_off == {waits: "c2"}
    assert facts(migrated_db) == ["invoice.paid"]


def test_an_order_of_an_unpaid_end_with_its_ask_open_stays(
    world: Timed, migrated_db: str
) -> None:
    """Still to be asked, so still put off: the ask is open."""
    [bad] = payments(migrated_db, ("c2", 0))
    _asks(migrated_db, "c2", [bad])
    fails("c2", bad)
    world.steps(0)
    assert world.reconciler._put_off == {bad: "c2"}


# -- an offered connection (fork 4 of the gate) ------------------------------------


def test_one_failing_order_does_not_hide_the_channel(
    world: Timed, migrated_db: str
) -> None:
    """Many steps past ``FAILURES``, another order answering in each: one
    failure is counted, never two in a row. Before, three steps hid the
    channel from everybody (TZ 10.8). The pair: the whole agent down, above."""
    bad, good = payments(migrated_db, ("c1", 0), ("c1", 1))
    fails("c1", bad)
    world.steps(0)
    for number in range(1, FAILURES + 3):
        answers("c1", good, "pending")
        fails("c1", bad)
        world.steps(number)
        assert world.connections.details()["c1"] == {"state": "healthy", "failures": 1}
    assert world.changes == 0


# -- the race of the line ----------------------------------------------------------


def test_a_callback_against_the_question_of_the_order_put_off(
    tmp_path: Path, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent's ``approved`` comes both ways at once: both wait for the
    invoice, held by the test, then go. One transition, one fact."""
    monkeypatch.setattr(test_finishing, "AGENTS", PATIENT_AGENTS)
    world = Timed(tmp_path / "patient", migrated_db)
    [order] = payments(migrated_db, ("c2", 0))
    fails("c2", order)
    world.steps(0)
    assert world.reconciler._put_off == {order: "c2"}
    world.at = LATE + timedelta(seconds=STEP_S)

    async def callback() -> str:
        async with world.engine.begin() as conn:
            return await settle(conn, order, approved(order), "c2", 900, world.at)

    async def go() -> str:
        came = asyncio.Event()

        async def answering() -> None:
            came.set()

        script("c2").expect(
            "status", given=order, runs=answering, returns=approved(order)
        )
        waits = text(
            "SELECT count(*) FROM pg_stat_activity WHERE datname ="
            " current_database() AND wait_event_type = 'Lock'"
        )
        async with world.engine.connect() as hold, world.engine.connect() as watch:
            await hold.execute(text("SELECT 1 FROM invoices FOR UPDATE"))
            step = asyncio.create_task(world.reconciler.step())
            await came.wait()
            call = asyncio.create_task(callback())
            for _ in range(500):
                waiting = (await watch.execute(waits)).scalar_one()
                await watch.rollback()
                if waiting == 2:
                    break
                await asyncio.sleep(0.01)
            else:
                raise AssertionError("the two did not come to the invoice")
            await hold.rollback()
            await step
            return await call

    try:
        assert asyncio.run(go()) in ("applied", "kept")
        assert status_of(migrated_db, order) == "approved"
        assert facts(migrated_db) == ["invoice.paid"]
        assert world.reconciler._put_off == {}
    finally:
        world.close()


# -- our key refused on a payment started (DM-391) ---------------------------------


@pytest.mark.parametrize("http", [401, 403])
def test_a_key_broken_with_no_new_payment_takes_the_connection_down_and_back(
    world: Timed, migrated_db: str, http: int
) -> None:
    """Every ``status`` refused, no creation. The refusals count nothing and
    move no window; the probe each marks meets the same and counts --
    ``FAILURES`` of them make it unhealthy, and no order is asked any more.
    The key taken again: the probe brings it back, the payment is finished."""
    [order] = payments(migrated_db, ("c1", 0))
    for count in range(FAILURES):
        fails("c1", order, http)
        world.steps(count)
        assert world.connections.details()["c1"] == {
            "state": "healthy",
            "failures": count,
        }
        world.monitor((count + 1) * STEP_S - 1)  # not before ``retry_s``
        script("c1").expect("probe", runs=said(http), raises=FormError("x"))
        world.monitor((count + 1) * STEP_S)
    down = {"state": "unhealthy", "failures": FAILURES}
    assert world.connections.details()["c1"] == down
    assert world.connections.out_of_form() == []
    world.steps(FAILURES)
    assert world.connections.details()["c1"] == down
    assert status_of(migrated_db, order) == "pending"
    script("c1").expect("probe", returns=None)
    world.monitor((FAILURES + 1) * STEP_S)
    assert world.connections.details()["c1"] == HEALTHY
    assert world.changes == 2
    answers("c1", order)
    world.steps(FAILURES + 1)
    assert status_of(migrated_db, order) == "approved"


def test_a_key_refused_on_an_ask_marks_a_probe(world: Timed, migrated_db: str) -> None:
    [late] = payments(migrated_db, ("c1", 0))
    _asks(migrated_db, "c1", [late])
    fails("c1", late, 401)
    world.steps(0)
    script("c1").expect("probe", runs=said(401), raises=FormError("x"))
    world.monitor(STEP_S)
    assert world.connections.details()["c1"] == {
        "state": "healthy",
        "failures": 1,
        "confirm": 1,
    }


@pytest.fixture
def side(tmp_path: Path) -> Iterator[Side]:
    """The boundary alone, of an agent that repeats a creation; its clock is
    ``at``."""
    made = Side(tmp_path / "side", REPEATING_AGENTS)
    yield made
    asyncio.run(made.client.aclose())


def monitor(side: Side, at: float) -> None:
    side.connections._clock = lambda: at
    asyncio.run(side.connections.probe_due())


def refused(side: Side, call: str, http: int, at: float = 0.0) -> None:
    side.connections._clock = lambda: at
    if call == "status":
        side.status(new()[0], http=http, raises=FormError("x"))
    else:
        side.repeat(new()[0], http=http, raises=FormError("x"))


@pytest.mark.parametrize("http", [401, 403])
@pytest.mark.parametrize("call", ["status", "repeat"])
def test_a_key_refused_marks_one_probe_from_the_first(
    side: Side, call: str, http: int
) -> None:
    """Fork 2 of the gate: ``repeat`` too -- an order with no id of the agent's
    is asked by it alone. More refusals move the mark nowhere; the probe in
    form takes it off, and nothing was counted."""
    refused(side, call, http)
    refused(side, call, http, at=50)
    monitor(side, 59)
    script("c1").expect("probe", returns=None)
    monitor(side, 60)
    assert script("c1").taken[-1][0] == "probe"
    monitor(side, 600)
    assert side.connections.details()["c1"] == HEALTHY


@pytest.mark.parametrize("http", [400, 402, 404, 429, 500])
@pytest.mark.parametrize("call", ["status", "repeat"])
def test_any_other_answer_marks_none(side: Side, call: str, http: int) -> None:
    refused(side, call, http)
    monitor(side, 600)  # the strict fake: no probe is planned
    counted = 1 if (call, http) == ("status", 500) else 0
    assert side.connections.details()["c1"] == {
        "state": "healthy",
        "failures": counted,
    }


def test_a_refusal_of_a_creation_and_of_a_status_are_one_probe(side: Side) -> None:
    side.connections._clock = lambda: 0.0
    side.create(new()[0], http=401, raises=FormError("x"))
    refused(side, "status", 401, at=30)
    script("c1").expect("probe", returns=None)
    monitor(side, 60)
    assert script("c1").taken[-1][0] == "probe"
    monitor(side, 600)
