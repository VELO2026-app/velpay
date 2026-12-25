"""An answer to a creation with no action (DM-392): the agent's refusal of one
order, which velpay's data tells, is news of nothing; any other is not of the
agent's form and is watched by the window of the creation (DM-384) -- an
agent that renamed the address of its page answers every creation so. The
agents are the strict fakes; the form of the rows is of
``tests/agents/bricks/test_refusal.py``."""

import asyncio
import logging
import uuid
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from app.agents.boundary import ConnectionFailedError
from app.agents.interface import OrderRefusedError, PaymentRequest
from tests.fakes import AGENTS, script
from tests.test_agent_answers import (
    ELSEWHERE,
    HEALTHY,
    PAGE,
    FormError,
    Side,
    new,
    said,
)
from tests.test_boundary import REQUEST

RETRY_S = 60.0
"""``health.retry_s`` of ``tests.fakes.connection``."""


@pytest.fixture
def side(tmp_path: Path) -> Iterator[Side]:
    made = Side(tmp_path / "set", AGENTS)
    yield made
    asyncio.run(made.client.aclose())


def reasons(caplog: pytest.LogCaptureFixture) -> list[tuple[int, object]]:
    return [
        (r.levelno, r.ctx.get("reason"))  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == "connection.health"
    ]


def unknown(side: Side, order: uuid.UUID, http: int = 200) -> None:
    side.create(order, http=http, raises=FormError("x"))


# -- the window --------------------------------------------------------------------


@pytest.mark.parametrize("http", [200, 201, 302, 400, 402, 404, 409, 422, 499])
def test_every_creation_of_no_known_form_is_the_alarm_at_the_third(
    side: Side, http: int
) -> None:
    for order in new(2):
        unknown(side, order, http)
    assert side.alarm() == []
    unknown(side, new()[0], http)
    assert side.alarm() == ["c1"]
    assert side.connections.details()["c1"] == HEALTHY
    assert side.connections.available() == {"c1"}
    assert side.changes == 0


@pytest.mark.parametrize("http", [200, 400, 404])
def test_refusals_of_orders_are_no_alarm_however_many(side: Side, http: int) -> None:
    for order in new(20):
        side.create(order, http=http, raises=OrderRefusedError())
    assert side.alarm() == []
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
        (200, httpx.ReadTimeout("slow")),
        (404, httpx.RemoteProtocolError("cut")),
    ],
)
def test_our_key_our_pace_and_no_whole_answer_are_not_the_agent_s_form(
    side: Side, http: int, error: Exception
) -> None:
    for order in new(4):
        side.create(order, http=http, raises=error)
    assert side.alarm() == []


def test_one_answer_of_no_known_form_among_good_ones_is_no_alarm(side: Side) -> None:
    for _ in range(3):
        unknown(side, new()[0])
        for order in new(5):
            side.create(order, returns=PAGE)
        assert side.alarm() == []


def test_refusals_between_them_hide_nothing(side: Side) -> None:
    """A person makes refusals at will: they push no order out."""
    for order in new(3):
        unknown(side, order)
        for refused in new(6):
            side.create(refused, raises=OrderRefusedError())
    assert side.alarm() == ["c1"]


def test_refusals_do_not_take_the_alarm_off(side: Side) -> None:
    for order in new(3):
        unknown(side, order)
    for order in new(6):
        side.create(order, raises=OrderRefusedError())
    assert side.alarm() == ["c1"]
    for order in new(5):
        side.create(order, returns=PAGE)
    assert side.alarm() == []


def test_one_order_asked_again_and_again_is_one(side: Side) -> None:
    [order] = new()
    for _ in range(50):
        unknown(side, order)
    assert side.alarm() == []


def test_a_page_off_the_host_and_an_answer_of_no_form_are_one_window(
    side: Side,
) -> None:
    unknown(side, new()[0])
    unknown(side, new()[0], 400)
    side.create(new()[0], returns=ELSEWHERE)
    assert side.alarm() == ["c1"]


# -- the counter and the line ------------------------------------------------------


@pytest.mark.parametrize(
    ("http", "error", "reason"),
    [
        (200, OrderRefusedError(), "order_answer"),
        (400, OrderRefusedError(), "order_answer"),
        (200, FormError("x"), "not_in_form"),
        (400, KeyError("x"), "not_in_form"),
        (401, FormError("x"), "order_answer"),
        (403, FormError("x"), "order_answer"),
        (200, httpx.ReadError("cut"), "order_answer"),
        (429, OrderRefusedError(), "rate_limited"),
        (429, FormError("x"), "rate_limited"),
    ],
)
def test_nothing_of_it_is_counted_and_the_line_names_why(
    side: Side,
    caplog: pytest.LogCaptureFixture,
    http: int,
    error: Exception,
    reason: str,
) -> None:
    caplog.set_level(logging.DEBUG, logger="app.agents.boundary")
    for order in new(5):
        side.create(order, http=http, raises=error)
    assert side.connections.details()["c1"] == HEALTHY
    assert reasons(caplog) == [(logging.INFO, reason)] * 5


def test_a_refusal_with_a_5xx_or_with_no_answer_is_counted_as_any(side: Side) -> None:
    """The adapter's word moves no error of the agent's side out of the
    counter: the HTTP status decides that (TZ 10.8)."""
    side.create(new()[0], http=500, raises=OrderRefusedError())
    script("c1").expect("create_payment", raises=OrderRefusedError())
    request = PaymentRequest(**{**vars(REQUEST), "payment_id": new()[0]})
    with pytest.raises(ConnectionFailedError):
        asyncio.run(side.connections.create_payment("c1", request))
    assert side.connections.details()["c1"] == {"state": "healthy", "failures": 2}


# -- the probe ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("http", "error", "probes"),
    [
        (200, OrderRefusedError(), 1),
        (200, FormError("x"), 1),
        (400, FormError("x"), 1),
        (401, FormError("x"), 1),
        (403, FormError("x"), 1),
        (200, httpx.ReadError("cut"), 1),
        (429, FormError("x"), 0),
    ],
)
def test_whatever_the_agent_refused_by_asks_one_probe_a_retry_s(
    side: Side,
    monkeypatch: pytest.MonkeyPatch,
    http: int,
    error: Exception,
    probes: int,
) -> None:
    """It may be our key: the probe, and it alone, tells. The strict fake
    refuses one probe more than planned."""
    at = 1000.0
    monkeypatch.setattr(side.connections, "_clock", lambda: at)
    for order in new(5):
        side.create(order, http=http, raises=error)
    at += RETRY_S - 1
    asyncio.run(side.connections.probe_due())
    for _ in range(probes):
        script("c1").expect("probe", runs=said(200), returns=None)
    at += 1
    asyncio.run(side.connections.probe_due())
    at += RETRY_S * 10
    asyncio.run(side.connections.probe_due())
    assert side.connections.details()["c1"] == HEALTHY
