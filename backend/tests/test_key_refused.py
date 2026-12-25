"""The alarm of a key the agent refuses while the probe passes (DM-399).

A key with one right missing: 401 or 403 on ``status``, ``repeat`` or
``create_payment``, and a probe in form -- the connection is healthy, and
before nothing told that its payments wait or do not open. The rule: a
refusal, a probe begun after it that passed, a refusal more -- the alarm; it
goes when no order is marked. Each "no alarm" goes with the one fact changed
that raises it.

First the boundary alone (``Side``: ``c1`` offered, ``c2`` finishing), then
the reconciliation over the database (``Timed``), then the app. The agents are
the strict fakes: a probe more, or a question more, is red.
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.agents.boundary import KeyRefusals
from app.agents.interface import (
    CallbackRefused,
    Ordered,
    OrderOdd,
    OrderRefusedError,
    PageAction,
    Unknown,
)
from app.database import make_engine
from app.reconcile import Reconciler
from app.settle import settle
from tests.fakes import REPEATING_AGENTS, script
from tests.test_agent_answers import HEALTHY, FormError, Side, new, said
from tests.test_callback import facts
from tests.test_callback import verified as verdict
from tests.test_invoice_page import CHANNELS, make_app, token
from tests.test_payment_page import pay
from tests.test_put_off import STEP_S, Timed, answers, fails
from tests.test_put_off import _asks as ends_with_asks_due
from tests.test_put_off import world as world
from tests.test_reconcile_fair import payments, status_of

RETRY_S = 60
"""``health.retry_s`` of the fakes' connections."""
PAGE = PageAction(
    kind="external", url="https://pay.fake-agent.example/pay/1", agent_order="o-1"
)
CALLS = ("status", "repeat", "create_payment")
EVENT = "connection.key"
Lines = Callable[[], list[dict[str, object]]]


@pytest.fixture
def side(tmp_path: Path) -> Iterator[Side]:
    made = Side(tmp_path / "side", REPEATING_AGENTS)
    at(made, 0)
    yield made
    asyncio.run(made.client.aclose())


@pytest.fixture
def lines(caplog: pytest.LogCaptureFixture) -> Lines:
    caplog.set_level(logging.DEBUG, logger="app.agents.boundary")

    def found() -> list[dict[str, object]]:
        mine = [
            r for r in caplog.records if getattr(r, "event", "") == "connection.key"
        ]
        assert {r.levelno for r in mine} <= {logging.ERROR}
        return [r.ctx for r in mine]  # type: ignore[attr-defined]

    return found


def at(side: Side, seconds: float) -> None:
    side.connections._clock = lambda: seconds


def refuse(
    side: Side, order: uuid.UUID, call: str = "status", http: int = 403, on: str = "c1"
) -> None:
    if call == "status":
        side.status(order, on, http, raises=FormError("x"))
    elif call == "repeat":
        side.repeat(order, http, raises=FormError("x"))
    else:
        side.create(order, http, raises=FormError("x"))


def probe(side: Side, http: int = 404, on: str = "c1", passes: bool = True) -> None:
    """One probe, by the odd answers' way: no clock in it."""
    how: dict[str, object] = {"returns": None} if passes else {"raises": FormError("x")}
    script(on).expect("probe", runs=said(http), **how)
    assert asyncio.run(side.connections.odd_is_the_order(on)) is passes


def alarm(side: Side) -> list[str]:
    return side.connections.key_refused()


# -- the raise ---------------------------------------------------------------------


@pytest.mark.parametrize("http", [401, 403])
@pytest.mark.parametrize("call", CALLS)
def test_a_refusal_on_each_side_of_a_probe_passed_raises_the_alarm(
    side: Side, lines: Lines, call: str, http: int
) -> None:
    """One order waiting is enough; the monitor's own probe is the one between
    them. The health, the windows and what is offered do not move."""
    [order] = new()
    refuse(side, order, call, http)
    assert alarm(side) == []
    script("c1").expect("probe", returns=None)
    at(side, RETRY_S)
    asyncio.run(side.connections.probe_due())
    assert alarm(side) == []
    refuse(side, order, call, http)
    assert alarm(side) == ["c1"]
    refuse(side, order, call, http)
    assert lines() == [
        {
            "connection": "c1",
            "call": call,
            "http_status": http,
            "state": "raised",
            "refused": 1,
        }
    ]
    assert side.connections.details()["c1"] == HEALTHY
    assert side.connections.out_of_form() == []
    assert side.changes == 0


@pytest.mark.parametrize("second", CALLS)
@pytest.mark.parametrize("first", CALLS)
def test_the_three_calls_are_one_chain_of_any_orders(
    side: Side, lines: Lines, first: str, second: str
) -> None:
    one, two = new(2)
    refuse(side, one, first)
    probe(side)
    refuse(side, two, second)
    assert alarm(side) == ["c1"]
    [line] = lines()
    assert (line["call"], line["refused"]) == (second, 2)


def test_an_order_refused_on_two_calls_is_one_order(side: Side, lines: Lines) -> None:
    [order] = new()
    refuse(side, order, "create_payment")
    probe(side)
    refuse(side, order)
    assert [line["refused"] for line in lines()] == [1]


@pytest.mark.parametrize("call", CALLS)
def test_refusals_with_no_probe_passed_between_are_no_alarm(
    side: Side, call: str
) -> None:
    """However many and however long: not known yet that the probe passes."""
    for number, order in enumerate(new(20)):
        at(side, number * RETRY_S)
        refuse(side, order, call)
    assert alarm(side) == []
    probe(side)
    refuse(side, new()[0], call)
    assert alarm(side) == ["c1"]


def test_a_probe_passed_with_nothing_refused_before_it_says_nothing(
    side: Side,
) -> None:
    [order] = new()
    probe(side)
    refuse(side, order)
    refuse(side, order)
    assert alarm(side) == []


@pytest.mark.parametrize("http", [401, 503])
def test_a_probe_that_failed_breaks_the_chain(side: Side, http: int) -> None:
    """The refusals before it are of a key refused whole, or of nobody knows
    what: the next probe passed does not speak of them."""
    [order] = new()
    refuse(side, order)
    refuse(side, new()[0], "create_payment")
    probe(side, http, passes=False)
    probe(side)
    refuse(side, order)
    assert alarm(side) == []
    probe(side)
    refuse(side, order)
    assert alarm(side) == ["c1"]


def test_a_403_the_agent_s_data_reads_as_no_such_order_is_no_refusal(
    side: Side,
) -> None:
    """A type may name any 4xx its "no such order" (``not_found``): an answer
    the adapter read is no failure, whatever its status."""
    [order] = new()
    side.status(order, http=403, returns=Unknown(payment_id=order))
    probe(side)
    side.status(order, http=403, returns=Unknown(payment_id=order))
    assert alarm(side) == []


def test_a_probe_that_failed_does_not_take_the_alarm_off(side: Side) -> None:
    [order] = new()
    refuse(side, order)
    probe(side)
    refuse(side, order)
    probe(side, 401, passes=False)
    side.ended(new()[0])
    assert alarm(side) == ["c1"]
    side.ended(order)
    assert alarm(side) == []


def during_a_probe(side: Side, does: Callable[[], Awaitable[None]]) -> None:
    """A probe that passes, ``does`` while it is under way."""

    async def under_way() -> None:
        await does()
        await said(404)()

    script("c1").expect("probe", runs=under_way, returns=None)
    assert asyncio.run(side.connections.odd_is_the_order("c1"))


def test_a_refusal_during_a_probe_is_not_what_it_passed_over(side: Side) -> None:
    """The race of the monitor and the reconciliation: the probe began before
    the refusal, so it says nothing of the key at the refusal."""
    [order] = new()

    async def refused() -> None:
        script("c1").expect(
            "status", given=order, runs=said(403), raises=FormError("x")
        )
        with pytest.raises(Exception, match="status failed"):
            await side.connections.status("c1", order)

    during_a_probe(side, refused)
    refuse(side, order)
    assert alarm(side) == []
    probe(side)
    refuse(side, order)
    assert alarm(side) == ["c1"]


def test_an_order_answered_during_a_probe_leaves_nothing_passed_over(
    side: Side,
) -> None:
    """Marked before the probe, answered while it runs, another refused then:
    the one mark left is not of before the probe."""
    before, then = new(2)
    refuse(side, before)

    async def moved() -> None:
        script("c1").expect(
            "status", given=before, runs=said(200), returns=verdict(before, "approved")
        )
        await side.connections.status("c1", before)
        script("c1").expect("status", given=then, runs=said(403), raises=FormError("x"))
        with pytest.raises(Exception, match="status failed"):
            await side.connections.status("c1", then)

    during_a_probe(side, moved)
    refuse(side, then)
    assert alarm(side) == []


# -- the clearing: ``status`` and ``repeat`` ---------------------------------------


def _answer(side: Side, order: uuid.UUID, kind: str) -> None:
    odd, unknown = OrderOdd(payment_id=order), Unknown(payment_id=order)
    match kind:
        case "approved" | "pending" | "expired":
            side.ended(order, kind)
        case "unknown":
            side.status(order, http=404, returns=unknown)
        case "odd":
            side.status(order, returns=odd)
        case "unread":
            side.status(order, http=400, raises=FormError("x"))
        case "ordered":
            side.repeat(order, returns=Ordered(payment_id=order, agent_order="o-2"))
        case "repeat_unknown":
            side.repeat(order, http=400, returns=unknown)
        case _:
            raise AssertionError(kind)


@pytest.mark.parametrize(
    "kind",
    [
        "approved",
        "pending",
        "expired",
        "unknown",
        "odd",
        "unread",
        "ordered",
        "repeat_unknown",
    ],
)
def test_an_answer_not_of_our_key_takes_the_mark_of_its_order_off(
    side: Side, lines: Lines, kind: str
) -> None:
    [order] = new()
    refuse(side, order)
    probe(side)
    refuse(side, order, http=401)
    assert alarm(side) == ["c1"]
    _answer(side, order, kind)
    assert alarm(side) == []
    assert lines()[1:] == [
        {
            "connection": "c1",
            "call": "status",
            "http_status": 401,
            "state": "cleared",
            "refused": 0,
        }
    ]
    refuse(side, order)  # the chain begins anew
    assert alarm(side) == []


@pytest.mark.parametrize("http", [429, 500, 503])
def test_an_answer_that_says_nothing_of_the_key_leaves_the_mark(
    side: Side, http: int
) -> None:
    [order] = new()
    refuse(side, order)
    probe(side)
    side.status(order, http=http, raises=FormError("x"))
    refuse(side, order)
    assert alarm(side) == ["c1"]
    side.status(order, http=http, raises=FormError("x"))
    assert alarm(side) == ["c1"]


def test_no_answer_at_all_leaves_the_mark(side: Side) -> None:
    [order] = new()
    refuse(side, order)
    probe(side)
    refuse(side, order)
    script("c1").expect("status", given=order, raises=TimeoutError())
    with pytest.raises(Exception, match="status failed"):
        asyncio.run(side.connections.status("c1", order))
    assert alarm(side) == ["c1"]


def test_the_answers_of_other_orders_take_nothing_off(side: Side, lines: Lines) -> None:
    """An order nobody paid is answered to a key that may not read a payment:
    however many, the paid ones wait."""
    one, two = new(2)
    refuse(side, one)
    probe(side)
    refuse(side, two)
    for other in new(10):
        side.ended(other, "expired")
    assert alarm(side) == ["c1"]
    side.ended(one)
    assert alarm(side) == ["c1"]
    side.ended(two)
    assert alarm(side) == []
    assert [line["refused"] for line in lines()] == [2, 0]


def test_a_callback_neither_marks_nor_takes_off(side: Side) -> None:
    [order] = new()
    side.callback(CallbackRefused(reason="form", payment_id=order))
    probe(side)
    refuse(side, order)
    assert alarm(side) == []
    probe(side)
    refuse(side, order)
    side.callback(verdict(order, "approved"))
    assert alarm(side) == ["c1"]


# -- the clearing: a creation ------------------------------------------------------


def _creation_alarm(side: Side) -> list[uuid.UUID]:
    one, two = new(2)
    refuse(side, one, "create_payment")
    probe(side)
    refuse(side, two, "create_payment")
    assert alarm(side) == ["c1"]
    return [one, two]


def test_a_creation_of_any_order_takes_the_marks_of_creation_off(
    side: Side, lines: Lines
) -> None:
    _creation_alarm(side)
    side.create(new()[0], returns=PAGE)
    assert alarm(side) == []
    assert [(line["state"], line["refused"]) for line in lines()] == [
        ("raised", 2),
        ("cleared", 0),
    ]


def test_nothing_but_a_creation_takes_the_marks_of_creation_off(side: Side) -> None:
    """The agent's answers to ``status``, a creation repeated -- maybe an old
    answer -- a refusal by the order's data, an answer of no known form, 5xx,
    and an order there is nothing to ask of."""
    orders = _creation_alarm(side)
    for order in orders:
        side.ended(order)
        side.repeat(order, returns=Ordered(payment_id=order, agent_order="o-2"))
    side.create(new()[0], http=400, raises=OrderRefusedError("x"))
    side.create(new()[0], http=200, raises=FormError("x"))
    side.create(new()[0], http=503, raises=FormError("x"))
    side.connections.asked_no_more(orders)
    assert alarm(side) == ["c1"]


def test_a_creation_takes_no_other_mark_off(side: Side) -> None:
    [order] = new()
    refuse(side, order)
    probe(side)
    refuse(side, new()[0], "create_payment")
    side.create(new()[0], returns=PAGE)
    assert alarm(side) == ["c1"]
    side.ended(order)
    assert alarm(side) == []


def test_the_creations_refused_are_remembered_to_a_bound() -> None:
    key, orders = KeyRefusals(), new(1003)
    for order in orders:
        key.refused("create_payment", order, 403, 0.0)
    assert list(key.creations) == orders[3:]
    assert key.count() == 1000


# -- a finishing connection --------------------------------------------------------


def test_a_finishing_connection_has_its_retry_s_for_the_probe(
    side: Side, lines: Lines
) -> None:
    """Nobody probes it, and it has no health: a key refused whole raises the
    alarm too. The offered one beside it, with no probe passed, raises none."""
    [order] = new()
    for on in ("c1", "c2"):
        refuse(side, order, http=401, on=on)
    at(side, RETRY_S - 1)
    for on in ("c1", "c2"):
        refuse(side, order, http=401, on=on)
    assert alarm(side) == []
    at(side, RETRY_S)
    for on in ("c1", "c2"):
        refuse(side, order, http=401, on=on)
    assert alarm(side) == ["c2"]
    side.ended(order, on="c2")
    assert alarm(side) == []
    assert [(x["connection"], x["state"]) for x in lines()] == [
        ("c2", "raised"),
        ("c2", "cleared"),
    ]


def test_a_finishing_connection_let_go_takes_its_alarm_off(
    side: Side, lines: Lines
) -> None:
    [order] = new()
    refuse(side, order, on="c2")
    at(side, RETRY_S)
    refuse(side, order, on="c2")
    assert alarm(side) == ["c2"]
    side.connections.let_go("c2")
    assert alarm(side) == []
    assert [line["state"] for line in lines()] == ["raised", "cleared"]


# -- the reconciliation ------------------------------------------------------------


def passes(world: Timed, after_s: float) -> None:
    script("c1").expect("probe", runs=said(404), returns=None)
    world.monitor(after_s)


def raised(world: Timed, order: uuid.UUID, http: int = 403) -> None:
    fails("c1", order, http)
    world.steps(0)
    passes(world, STEP_S)
    fails("c1", order, http)
    world.steps(1)
    assert world.connections.key_refused() == ["c1"]


def answered(on: str, order: uuid.UUID, result: str = "approved") -> None:
    script(on).expect(
        "status", given=order, runs=said(200), returns=verdict(order, result)
    )


def test_a_key_with_no_right_to_the_status_is_an_alarm_until_it_has_it(
    world: Timed, migrated_db: str
) -> None:
    """The card: one order waits, 403 each step, the probe passes. Before:
    ``healthy`` and nothing told. The right given back, the order is paid."""
    [order] = payments(migrated_db, ("c1", 0))
    raised(world, order)
    assert world.connections.details()["c1"] == HEALTHY
    assert status_of(migrated_db, order) == "pending"
    assert facts(migrated_db) == []
    passes(world, 2 * STEP_S)
    answered("c1", order)
    world.steps(2)
    assert world.connections.key_refused() == []
    assert status_of(migrated_db, order) == "approved"
    assert facts(migrated_db) == ["invoice.paid"]


def test_a_key_refused_whole_is_the_health_s(world: Timed, migrated_db: str) -> None:
    """401 on everything: the probe fails, the connection is ``unhealthy`` as
    since DM-391, and this alarm is never raised."""
    [order] = payments(migrated_db, ("c1", 0))
    for number in range(3):
        fails("c1", order, 401)
        world.steps(number)
        script("c1").expect("probe", runs=said(401), raises=FormError("x"))
        world.monitor((number + 1) * STEP_S)
        assert world.connections.key_refused() == []
    assert world.connections.details()["c1"] == {"state": "unhealthy", "failures": 3}


def test_a_finishing_connection_refused_whole_is_an_alarm(
    world: Timed, migrated_db: str
) -> None:
    [order] = payments(migrated_db, ("c2", 0))
    fails("c2", order, 401)
    world.steps(0)
    assert world.connections.key_refused() == []
    fails("c2", order, 401)
    world.steps(1)
    assert world.connections.key_refused() == ["c2"]
    answered("c2", order)
    world.steps(2)
    assert world.connections.key_refused() == []


def ended_by_a_callback(world: Timed, order: uuid.UUID, result: str) -> None:
    async def go() -> None:
        async with world.engine.begin() as conn:
            found = verdict(order, result)
            assert await settle(conn, order, found, "c1", 900, world.at) == "applied"

    asyncio.run(go())


@pytest.mark.parametrize("result", ["approved", "declined"])
def test_an_order_with_nothing_to_ask_leaves_the_alarm(
    world: Timed, migrated_db: str, result: str
) -> None:
    """Ended by a callback: a paid one is asked no more, an unpaid one only
    when its ``control`` ask is due -- nothing of it waits now."""
    [order] = payments(migrated_db, ("c1", 0))
    raised(world, order)
    ended_by_a_callback(world, order, result)
    world.steps(2)  # the strict fake: nobody is asked
    assert world.connections.key_refused() == []


def test_a_late_payment_whose_ask_is_due_holds_the_alarm(
    world: Timed, migrated_db: str
) -> None:
    """The payment is at its unpaid end, its ask due: it waits as any."""
    [late] = payments(migrated_db, ("c1", 0))
    ends_with_asks_due(migrated_db, "c1", [late])
    raised(world, late)
    assert status_of(migrated_db, late) == "declined"
    answers("c1", late)
    script("c1").expected[-1].runs = said(200)
    world.steps(2)
    assert world.connections.key_refused() == []
    assert status_of(migrated_db, late) == "approved"


# -- in the app --------------------------------------------------------------------


@pytest.fixture
def client(
    tmp_path: Path, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """The app with neither of its tasks: the test runs their steps."""

    async def idle(self: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("app.reconcile.Reconciler.run", idle)
    monkeypatch.setattr("app.agents.boundary.Connections.monitor", idle)
    with TestClient(make_app(tmp_path / "set", migrated_db, CHANNELS)) as made:
        yield made


def test_a_key_with_no_right_to_create_is_a_warning_of_health(
    client: TestClient, migrated_db: str
) -> None:
    """The creation refused ends its payment at once, and the step of velpay's
    own work comes before the probe: the mark stays. The line says no value of
    the key; ``status`` ok, ``/ready`` 200. A payment opened -- no line."""
    page = client.app.app.state.page  # type: ignore[attr-defined]

    def pays(http: int, **how: object) -> tuple[int, object]:
        script("c1").expect("create_payment", runs=said(http), **how)
        return pay(client, token())

    async def own_step() -> None:
        engine = make_engine(migrated_db)
        try:
            await Reconciler(engine, page.connections, page.active, page.clock).step()
            async with engine.connect() as conn:
                found = await conn.execute(text("SELECT status FROM payments"))
                assert set(found.scalars()) == {"failed"}
        finally:
            await engine.dispose()

    unavailable = (422, {"code": "agent_unavailable"})
    assert pays(403, raises=FormError("x")) == unavailable
    asyncio.run(own_step())
    script("c1").expect("probe", runs=said(404), returns=None)
    assert asyncio.run(page.connections.odd_is_the_order("c1"))
    assert "warnings" not in client.get("/health").json()
    assert pays(403, raises=FormError("x")) == unavailable
    body = client.get("/health").json()
    assert body["warnings"] == [
        'The agent refuses the key of connection "c1", so payments on it may not'
        " open or may wait without a result. Check this key and its rights at the"
        " agent."
    ]
    assert (body["status"], client.get("/ready").status_code) == ("ok", 200)
    assert body["details"]["connections"]["c1"] == HEALTHY
    assert pays(200, returns=PAGE)[0] == 200
    assert "warnings" not in client.get("/health").json()


def test_a_window_of_creation_out_of_form_has_its_own_line(
    client: TestClient,
) -> None:
    for _ in range(3):
        script("c1").expect("create_payment", runs=said(200), raises=FormError("x"))
        pay(client, token())
    assert client.get("/health").json()["warnings"] == [
        'The agent of connection "c1" answers new payments in a form velpay does'
        " not know, so payments on it may not open. Report it to the velpay team."
    ]
