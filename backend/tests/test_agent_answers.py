"""The alarm of an agent that answers in a form velpay does not know (DM-384):
two windows of the last orders of a connection, what enters them and what does
not, the raise and the clearing, the line of each change -- and nothing else
of the connection moved. The agents are the strict fakes; the HTTP status of
an answer is set as the core's client does (``said``)."""

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import httpx
import pytest

from app.agents.boundary import ConnectionFailedError, Connections, Window
from app.agents.interface import (
    TRACE,
    CallbackRefused,
    NotAsked,
    NotOurs,
    Ordered,
    OrderOdd,
    OrderRefusedError,
    PageAction,
    PaymentRequest,
    RawReply,
    RawRequest,
    Unknown,
    Verified,
)
from app.agents.registry import Known
from app.configuration.loader import read_set, resolve
from app.main import create_app
from tests.agent_data import KEY, write_agent, zz_connection
from tests.conftest import MARKER, TEST_ENV, client_for, make_settings, package_tariffs
from tests.fakes import (
    AGENTS,
    REPEATING_AGENTS,
    channel,
    connection,
    profile,
    script,
    tariffs_of,
    write_set,
)
from tests.test_boundary import REQUEST
from tests.test_reconcile_clock import World, asked
from tests.test_reconcile_clock import same as same
from tests.test_reconcile_fair import payments, status_of, verdict

HEALTHY = {"state": "healthy", "failures": 0}
EVENT = "connection.answers"


class FormError(Exception):
    """What an adapter raises over an answer it cannot read."""


def said(status: int) -> Callable[[], Awaitable[None]]:
    async def seen() -> None:
        trace = TRACE.get()
        assert trace is not None
        trace.http_status = status

    return seen


class Side:
    """``c1`` offered and ``c2`` finishing, behind one boundary."""

    def __init__(self, root: Path, known: dict[str, Known]) -> None:
        kind = {"type": next(iter(known))}
        write_set(
            root,
            {
                "c1": {**connection(), **kind},
                "c2": {**connection(enabled=False), **kind},
            },
            {"p1": profile(channel(), channel(id="qr", kind="qr", connection="c2"))},
        )
        secrets = {ident: {"key": f"{MARKER}-{ident}"} for ident in ("c1", "c2")}
        active = resolve(
            read_set(root, known), "p1", secrets, known, tariffs=tariffs_of(root)
        )
        self.changes = 0
        self.client = httpx.AsyncClient()
        self.connections = Connections(
            active.connections,
            active.adapters,
            known,
            self.client,
            finishing=active.finishing,
            package=active.package,
            on_change=self.changed,
        )

    def changed(self) -> None:
        self.changes += 1

    # -- one call each ---------------------------------------------------------

    def status(
        self, order: uuid.UUID, on: str = "c1", http: int = 200, **how: object
    ) -> None:
        script(on).expect("status", given=order, runs=said(http), **how)
        try:
            asyncio.run(self.connections.status(on, order))
        except ConnectionFailedError:
            assert "returns" not in how or not isinstance(how["returns"], Verified)

    def odd(self, order: uuid.UUID, on: str = "c1") -> None:
        self.status(order, on, returns=OrderOdd(payment_id=order))

    def ended(self, order: uuid.UUID, result: str = "approved", on: str = "c1") -> None:
        self.status(order, on, returns=verdict(order, result))

    def create(self, order: uuid.UUID, http: int = 200, **how: object) -> None:
        script("c1").expect("create_payment", runs=said(http), **how)
        request = PaymentRequest(**{**vars(REQUEST), "payment_id": order})
        try:
            asyncio.run(self.connections.create_payment("c1", request))
        except ConnectionFailedError:
            assert how != {"returns": PAGE}

    def repeat(self, order: uuid.UUID, http: int = 200, **how: object) -> None:
        script("c1").expect("repeat", runs=said(http), **how)
        request = PaymentRequest(**{**vars(REQUEST), "payment_id": order})
        try:
            asyncio.run(self.connections.repeat("c1", request))
        except ConnectionFailedError:
            assert "raises" in how

    def callback(self, found: object, on: str = "c1") -> None:
        script(on).expect("parse_callback", returns=found)
        asyncio.run(
            self.connections.parse_callback(on, RawRequest(headers={}, body=b"{}"))
        )

    def alarm(self) -> list[str]:
        return self.connections.out_of_form()


PAGE = PageAction(kind="external", url="https://pay.fake-agent.example/pay/1")
ELSEWHERE = PageAction(kind="external", url="https://elsewhere.example/pay/1")
BAD_ID = PageAction(
    kind="external", url="https://pay.fake-agent.example/pay/1", agent_order="a b"
)


def new(count: int = 1) -> list[uuid.UUID]:
    return [uuid.uuid4() for _ in range(count)]


@pytest.fixture
def side(tmp_path: Path) -> Iterator[Side]:
    made = Side(tmp_path / "set", AGENTS)
    yield made
    asyncio.run(made.client.aclose())


@pytest.fixture
def repeating(tmp_path: Path) -> Iterator[Side]:
    made = Side(tmp_path / "set", REPEATING_AGENTS)
    yield made
    asyncio.run(made.client.aclose())


@pytest.fixture
def lines(caplog: pytest.LogCaptureFixture) -> Callable[[], list[dict[str, object]]]:
    caplog.set_level(logging.DEBUG, logger="app.agents.boundary")

    def found() -> list[dict[str, object]]:
        mine = [r for r in caplog.records if getattr(r, "event", "") == EVENT]
        assert {r.levelno for r in mine} <= {logging.ERROR}
        return [r.ctx for r in mine]  # type: ignore[attr-defined]

    return found


Lines = Callable[[], list[dict[str, object]]]


# -- the window --------------------------------------------------------------------


def test_three_orders_out_of_form_raise_the_alarm_two_do_not(
    side: Side, lines: Lines
) -> None:
    for order in new(2):
        side.odd(order)
    assert (side.alarm(), lines()) == ([], [])
    side.odd(new()[0])
    assert side.alarm() == ["c1"]
    assert lines() == [
        {
            "connection": "c1",
            "call": "status",
            "state": "raised",
            "out_of_form": 3,
            "answers": 3,
            "share": 100,
        }
    ]


def test_three_of_the_last_six_raise_it_and_a_seventh_order_pushes_the_first(
    side: Side, lines: Lines
) -> None:
    for order in new(4):
        side.ended(order)
    for order in new(2):
        side.odd(order)
    assert side.alarm() == []
    side.odd(new()[0])
    assert side.alarm() == ["c1"]
    [line] = lines()
    assert (line["out_of_form"], line["answers"], line["share"]) == (3, 6, 50)


def test_two_of_six_among_many_are_no_alarm(side: Side) -> None:
    """Every third order strange: two in any six."""
    for _ in range(6):
        side.odd(new()[0])
        for order in new(2):
            side.ended(order)
        assert side.alarm() == []


def test_one_strange_order_asked_a_hundred_times_is_no_alarm(
    side: Side, lines: Lines
) -> None:
    [order] = new()
    for _ in range(100):
        side.odd(order)
    assert (side.alarm(), lines()) == ([], [])


def test_strange_orders_asked_for_ever_do_not_come_back_as_new(side: Side) -> None:
    """Three strange orders long ago, never closed, asked every step: six
    good ones since have pushed them out, and they stay out."""
    strange = new(3)
    side.odd(strange[0])
    side.ended(new()[0])
    side.odd(strange[1])
    for order in new(4):
        side.ended(order)
    assert side.alarm() == []
    side.odd(strange[2])
    for _ in range(5):
        for order in strange:
            side.odd(order)
        assert side.alarm() == []


def test_an_order_keeps_the_place_it_first_came_at(side: Side) -> None:
    """The first order, asked again last, is still the first to go."""
    [first] = new()
    side.odd(first)
    for order in new(5):
        side.ended(order)
    side.odd(first)
    for order in new(2):
        side.odd(order)
    assert side.alarm() == []


def test_the_orders_out_of_a_window_are_remembered_to_a_bound() -> None:
    window = Window()
    orders = new(1010)
    for order in orders:
        window.answered(order, False)
    assert (len(window.orders), len(window.passed)) == (6, 1000)
    window.answered(orders[4], True)  # still remembered: seen, it goes last
    assert window.count() == 0
    window.answered(new()[0], False)
    assert orders[4] in window.passed
    assert orders[5] not in window.passed
    window.answered(orders[0], True)  # forgotten: an order as any
    assert window.count() == 1


def test_the_alarm_is_cleared_at_one_and_stays_at_two(side: Side, lines: Lines) -> None:
    orders = new(3)
    for order in orders:
        side.odd(order)
    side.ended(orders[0])
    assert side.alarm() == ["c1"]
    side.odd(orders[0])  # back to three: raised already, no line more
    side.ended(orders[0])
    assert (side.alarm(), len(lines())) == (["c1"], 1)
    side.ended(orders[1], "declined")
    assert side.alarm() == []
    assert lines()[1:] == [
        {
            "connection": "c1",
            "call": "status",
            "state": "cleared",
            "out_of_form": 1,
            "answers": 3,
            "share": 33,
        }
    ]
    side.odd(orders[1])  # two again: not raised by it
    assert (side.alarm(), len(lines())) == ([], 2)


@pytest.mark.parametrize("answer", ["unknown", "pending"])
def test_an_answer_understood_that_is_no_end_takes_the_mark_off(
    side: Side, lines: Lines, answer: str
) -> None:
    """The agent put right says "no such order", or that the person is not
    done: without it the alarm would stay for ever."""
    orders = new(3)
    for order in orders:
        side.odd(order)
    for order in orders:
        found = Unknown(payment_id=order) if answer == "unknown" else None
        side.status(order, returns=found or verdict(order, "pending"))
    assert side.alarm() == []
    assert [line["state"] for line in lines()] == ["raised", "cleared"]


def test_forms_opened_and_left_do_not_hide_the_alarm(side: Side) -> None:
    """Whoever opens forms makes any number of ``pending`` and ``Unknown``:
    none takes a place."""
    for order in new(3):
        side.odd(order)
        for left in new(6):
            side.status(left, returns=verdict(left, "pending"))
            side.status(left, returns=Unknown(payment_id=left))
    assert side.alarm() == ["c1"]


# -- what enters it ----------------------------------------------------------------


@pytest.mark.parametrize("http", [200, 302, 400, 404, 410, 422])
def test_an_answer_that_cannot_be_read_is_out_of_form(side: Side, http: int) -> None:
    for order in new(3):
        side.status(order, http=http, raises=FormError("x"))
    assert side.alarm() == ["c1"]
    assert side.connections.details()["c1"] == HEALTHY


@pytest.mark.parametrize(
    ("http", "error"),
    [
        (401, FormError("x")),
        (403, FormError("x")),
        (429, FormError("x")),
        (500, FormError("x")),
        (503, FormError("x")),
        (200, TimeoutError()),
        (200, httpx.ReadError("cut")),
    ],
)
def test_a_failure_of_the_call_is_not_the_agent_s_form(
    side: Side, http: int, error: Exception
) -> None:
    for order in new(4):
        side.status(order, http=http, raises=error)
    assert side.alarm() == []


def test_a_call_with_no_answer_is_not_the_agent_s_form(side: Side) -> None:
    for order in new(3):
        script("c1").expect("status", given=order, raises=FormError("x"))
        with pytest.raises(ConnectionFailedError):
            asyncio.run(side.connections.status("c1", order))
    assert side.alarm() == []
    assert side.connections.details()["c1"] == {"state": "unhealthy", "failures": 3}


def test_an_adapter_s_answer_not_in_form_is_out_of_form(side: Side) -> None:
    for order in new(3):
        side.status(order, returns=None)
    assert side.alarm() == ["c1"]


@pytest.mark.parametrize("action", [ELSEWHERE, BAD_ID], ids=["off_host", "agent_order"])
def test_creations_out_of_form_raise_the_alarm(
    side: Side, lines: Lines, action: PageAction
) -> None:
    for order in new(3):
        side.create(order, returns=action)
    assert side.alarm() == ["c1"]
    [line] = lines()
    assert (line["call"], line["state"]) == ("create_payment", "raised")
    for order in new(5):
        side.create(order, returns=PAGE)
    assert side.alarm() == []


def test_a_refusal_of_a_creation_is_not_the_agent_s_form(side: Side) -> None:
    """The agent's word of one order: a person can make it (TZ 10.8).

    Changed by DM-392: the adapter says so by ``OrderRefusedError``; any other
    answer with no action is not of the agent's form
    (``tests/test_agent_refusal.py``)."""
    for order in new(6):
        side.create(order, raises=OrderRefusedError())
    assert side.alarm() == []


def test_creations_in_form_do_not_hide_a_broken_status(side: Side) -> None:
    for order in new(3):
        side.odd(order)
        for made in new(6):
            side.create(made, returns=PAGE)
    assert side.alarm() == ["c1"]


def test_a_broken_creation_is_not_hidden_by_the_ends(side: Side) -> None:
    for order in new(3):
        side.create(order, returns=ELSEWHERE)
        for paid in new(6):
            side.ended(paid)
    assert side.alarm() == ["c1"]


def test_a_repeat_is_of_the_window_of_creation(repeating: Side, lines: Lines) -> None:
    orders = new(3)
    for order in orders:
        repeating.repeat(order, returns=Unknown(payment_id=order))
        repeating.repeat(order, raises=FormError("x"), http=400)
    assert repeating.alarm() == []
    for order in orders:
        repeating.repeat(order, returns=OrderOdd(payment_id=order))
    for order in new(6):
        repeating.repeat(order, returns=Unknown(payment_id=order))
    assert repeating.alarm() == ["c1"]
    for order in orders:
        repeating.repeat(order, returns=Ordered(payment_id=order, agent_order="a1"))
    assert repeating.alarm() == []
    assert [line["call"] for line in lines()] == ["create_payment"] * 2


def test_an_agent_not_asked_is_neither(repeating: Side) -> None:
    for order in new(3):
        repeating.status(order, returns=NotAsked(payment_id=order))
    assert repeating.alarm() == []
    orders = new(3)
    for order in orders:
        repeating.odd(order)
    for order in [*orders, *new(6)]:
        repeating.status(order, returns=NotAsked(payment_id=order))
    assert repeating.alarm() == ["c1"]


def test_a_probe_is_of_no_window(side: Side) -> None:
    """In form it would hide the odd answers it follows; out of form the
    health counts it."""
    for order in new(3):
        side.odd(order)
        script("c1").expect("probe", runs=said(200), returns=None)
        assert asyncio.run(side.connections.odd_is_the_order("c1")) is True
    assert side.alarm() == ["c1"]


def test_a_failed_probe_is_the_health_s(side: Side) -> None:
    for _ in range(3):
        script("c1").expect("probe", runs=said(404), raises=FormError("x"))
        assert asyncio.run(side.connections.odd_is_the_order("c1")) is False
    assert side.alarm() == []
    assert side.connections.details()["c1"] == {"state": "unhealthy", "failures": 3}


# -- a callback --------------------------------------------------------------------


@pytest.mark.parametrize(
    "found",
    [
        CallbackRefused(reason="unconfirmed"),
        CallbackRefused(reason="form"),
        NotOurs(reference="x"),
    ],
    ids=["unconfirmed", "form of no payment", "not ours"],
)
def test_a_stream_of_callbacks_nobody_confirms_is_no_alarm(
    side: Side, lines: Lines, found: object
) -> None:
    """From outside the alarm is neither raised nor taken off."""
    for _ in range(1000):
        side.callback(found)
    assert (side.alarm(), lines()) == ([], [])
    for order in new(3):
        side.odd(order)
    for _ in range(20):
        side.callback(found)
    assert side.alarm() == ["c1"]


def test_signed_callbacks_out_of_form_raise_it_by_their_orders(side: Side) -> None:
    [order] = new()
    for _ in range(100):
        side.callback(CallbackRefused(reason="form", payment_id=order))
    assert side.alarm() == []
    for other in new(2):
        side.callback(CallbackRefused(reason="form", payment_id=other))
    assert side.alarm() == ["c1"]


def test_a_callback_and_a_status_of_one_order_are_one_order(side: Side) -> None:
    orders = new(3)
    for order in orders[:2]:
        side.callback(CallbackRefused(reason="form", payment_id=order))
        side.odd(order)
    assert side.alarm() == []
    side.odd(orders[2])
    assert side.alarm() == ["c1"]
    side.callback(verdict(orders[0], "approved"))
    side.callback(verdict(orders[1], "pending"))
    assert side.alarm() == []


@pytest.mark.parametrize(
    "found",
    [
        CallbackRefused(reason="unconfirmed", payment_id=uuid.uuid4()),
        CallbackRefused(reason="form", payment_id="x"),  # type: ignore[arg-type]
    ],
)
def test_a_refusal_of_another_form_is_the_adapter_s_failure(
    side: Side, found: object
) -> None:
    with pytest.raises(ConnectionFailedError):
        side.callback(found)
    assert side.alarm() == []


# -- nothing else moves ------------------------------------------------------------


def test_the_alarm_moves_nothing_of_the_connection(side: Side) -> None:
    for order in new(6):
        side.odd(order)
        side.create(order, returns=ELSEWHERE)
    assert side.alarm() == ["c1"]
    assert side.connections.details()["c1"] == HEALTHY
    assert side.connections.available() == {"c1"}
    assert side.changes == 0


def test_each_connection_has_its_own_windows_a_finishing_one_too(
    side: Side, lines: Lines
) -> None:
    for order in new(2):
        side.odd(order)
        side.odd(uuid.uuid4(), on="c2")
    assert side.alarm() == []
    side.odd(uuid.uuid4(), on="c2")
    assert side.alarm() == ["c2"]
    side.odd(uuid.uuid4())
    assert side.alarm() == ["c1", "c2"]
    side.connections.let_go("c2")
    assert side.alarm() == ["c1"]
    assert lines()[-1] == {
        "connection": "c2",
        "call": "status",
        "state": "cleared",
        "out_of_form": 0,
        "answers": 0,
        "share": 0,
    }


# -- the reconciliation ------------------------------------------------------------


def cannot_read(order: uuid.UUID, http: int, times: int = 1) -> None:
    for _ in range(times):
        script("c1").expect(
            "status", given=order, runs=said(http), raises=FormError("x")
        )


@pytest.mark.parametrize("http", [200, 400, 404])
def test_an_answer_that_cannot_be_read_does_not_hold_the_others(
    same: World, migrated_db: str, http: int
) -> None:
    """Measured before DM-384: the first order alone was asked, every step.
    Now it is left, and the paid one behind it is paid; asked again after."""
    first, second = payments(migrated_db, ("c1", 0), ("c1", 1))
    cannot_read(first, http)
    script("c1").expect("status", given=second, returns=verdict(second, "approved"))
    same.step(100)
    assert status_of(migrated_db, second) == "approved"
    assert status_of(migrated_db, first) == "pending"
    script("c1").expect("status", given=first, returns=verdict(first, "approved"))
    same.step(130)
    assert status_of(migrated_db, first) == "approved"


@pytest.mark.parametrize("http", [401, 403, 429, 500, 503])
def test_our_key_too_many_calls_and_5xx_hold_the_step_as_before(
    same: World, migrated_db: str, http: int
) -> None:
    """The gate of DM-384, condition 2: 401 and 403 are our key -- the step of
    the connection stops at its first, no window is moved. The step itself
    asks no ``probe`` (the strict fake would refuse one).

    Changed by DM-393: the next step begins with another order; and by
    DM-391: 401 and 403 mark the connection for a probe of the monitor, which
    does not run here (``tests/test_put_off.py``)."""
    first, second, _ = payments(migrated_db, ("c1", 0), ("c1", 1), ("c1", 2))
    cannot_read(first, http)
    cannot_read(second, http)
    same.step(100)
    same.step(130)
    assert asked("c1") == [first, second]
    assert same.connections.out_of_form() == []


def test_a_whole_agent_that_cannot_be_read_raises_the_alarm_in_one_step(
    same: World, migrated_db: str
) -> None:
    """The address of the API gone: every order 404. No payment is closed,
    the health does not move; the agent back, one step clears it."""
    orders = payments(migrated_db, *(("c1", n) for n in range(4)))
    for order in orders:
        cannot_read(order, 404)
    same.step(100)
    assert same.connections.out_of_form() == ["c1"]
    assert same.connections.details()["c1"] == HEALTHY
    assert {status_of(migrated_db, o) for o in orders} == {"pending"}
    for order in orders:
        script("c1").expect("status", given=order, returns=verdict(order, "approved"))
    same.step(130)
    assert same.connections.out_of_form() == []
    assert {status_of(migrated_db, o) for o in orders} == {"approved"}


def test_an_ask_that_cannot_be_read_does_not_hold_the_others(
    same: World, migrated_db: str
) -> None:
    first, second = payments(migrated_db, ("c1", 0), ("c1", 1))
    for order in (first, second):
        script("c1").expect("status", given=order, returns=verdict(order, "declined"))
    same.step(100)
    cannot_read(first, 404)
    script("c1").expect("status", given=second, returns=verdict(second, "approved"))
    same.step(86_400)
    assert status_of(migrated_db, second) == "approved"
    script("c1").expect("status", given=first, returns=verdict(first, "declined"))
    same.step(86_430)


@pytest.mark.parametrize(("http", "alarm"), [(404, []), (410, ["c1"])])
def test_the_http_status_the_data_names_not_found_is_unknown(
    tmp_path: Path, http: int, alarm: list[str]
) -> None:
    """The gate of DM-384, condition 1, on an agent given by data whose "no
    such order" is 404 (``tests.agent_data``): ``Unknown``, no window moved --
    and any other status is an answer that cannot be read."""
    root = write_set(tmp_path, {"c1": zz_connection()}, {"p1": profile(channel())})
    config = read_set(write_agent(root), {})
    active = resolve(
        config, "p1", {"c1": {"zzkey": KEY}}, config.agents, tariffs=tariffs_of(root)
    )

    async def go() -> list[str]:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(http))
        ) as client:
            made = Connections(
                active.connections, active.adapters, config.agents, client
            )
            for order in new(3):
                try:
                    found = await made.status("c1", order)
                except ConnectionFailedError as failed:
                    assert (http, failed.unread) == (410, True)
                else:
                    assert (http, found) == (404, Unknown(payment_id=order))
            assert made.details()["c1"] == HEALTHY
            return made.out_of_form()

    assert asyncio.run(go()) == alarm


# -- in the app --------------------------------------------------------------------


def test_the_alarm_is_a_warning_of_health_and_goes_with_it(
    tmp_path: Path, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three signed callbacks out of form through the app: the line of the
    connection, ``status`` ok, ``/ready`` 200, the refusal of the callback as
    it was, no fact; two of the orders put right -- no ``warnings``.

    Changed by DM-399: the text is of the window of the outcome."""

    async def idle(self: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("app.reconcile.Reconciler.run", idle)
    root = write_set(tmp_path, {"c1": connection()}, {"p1": profile(channel())})
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps({"c1": {"key": f"{MARKER}-c1"}}),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
        }
    )
    orders = new(3)
    for client in client_for(create_app(settings, migrated_db, AGENTS)):
        for order in orders:
            script("c1").expect(
                "parse_callback",
                returns=CallbackRefused(reason="form", payment_id=order),
            )
            assert client.post("/v1/callback/c1", content=b"{}").status_code == 503
        body = client.get("/health").json()
        assert body["warnings"] == [
            'The agent of connection "c1" answers about payments in a form velpay'
            " does not know, so payments on it may wait without a result. Report it"
            " to the velpay team."
        ]
        assert (body["status"], client.get("/ready").status_code) == ("ok", 200)
        assert body["details"]["connections"]["c1"] == HEALTHY
        for order in orders[:2]:
            script("c1").expect("parse_callback", returns=verdict(order, "approved"))
            script("c1").expect(
                "callback_reply", returns=RawReply(status=200, headers={}, body=b"OK")
            )
            assert client.post("/v1/callback/c1", content=b"{}").status_code == 200
        assert "warnings" not in client.get("/health").json()
