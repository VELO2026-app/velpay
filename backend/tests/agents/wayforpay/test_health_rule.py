"""What moves the counter of health (TZ 10.8, DM-314) -- the real adapter
behind the real boundary, the agent a ``MockTransport``.

Only what nobody outside can make happen counts: no answer at all (a
timeout, a break), an answer of 5xx to our call, a probe not of the form.
The agent's answer of one order below 5xx (``order_answer``), an address of
the page off the agent's hosts (``off_host``), 429 on any call
(``rate_limited``), a parse not finished -- none counts; each has its line
``connection.health`` with ``counted: false`` and the reason.

A refusal of an order on Purchase may be our own key typed wrong: it marks
the connection for one probe, at least ``retry_s`` after the mark (the
gate of DM-314, fork 5): a wrong key is caught by the probe's rule, and a stream
of refusals gets at most one probe a ``retry_s``.
"""

import asyncio
import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from app.agents import boundary as boundary_module
from app.agents.boundary import ConnectionFailedError, Connections
from app.agents.bricks import adapter as module
from app.configuration.loader import read_set, resolve
from tests.agents.wayforpay.test_adapter import (
    KEY,
    NOW,
    PAGE,
    PAYMENT,
    _dumps,
    agent_set,
    callback,
    found,
    not_found,
    params,
    raw,
    request,
)
from tests.fakes import tariffs_of

PURCHASE_URL = "https://secure.wayforpay.com/pay?behavior=offline"
API_URL = "https://api.wayforpay.com/api"

FAILURES = 3
RETRY_S = 30.0
Answer = Callable[[httpx.Request], httpx.Response]

REASONS = {
    "order_answer",
    "not_in_form",
    "off_host",
    "rate_limited",
    "form",
    "unconfirmed",
    "unfinished_parse",
    "reply",
    "order_odd",
    "blocked_unconfirmed",
    "finishing",
}
"""Every reason a line ``counted: false`` may name (the boundary's docstring)."""


def refusal(_: httpx.Request) -> httpx.Response:
    """The agent's refusal of an order on Purchase: 200, no address, a code of
    ``create.refused`` (DM-392; it was 1113, the code of our key)."""
    return httpx.Response(200, json={"reason": "Invalid Amount", "reasonCode": 1130})


def unsigned(_: httpx.Request) -> httpx.Response:
    """A key the agent does not know: its refusal on Check Status, unsigned,
    and the same on Purchase -- no refusal of an order (DM-392)."""
    return httpx.Response(200, json={"reason": "Invalid signature", "reasonCode": 1113})


def signed_not_found(request: httpx.Request) -> httpx.Response:
    """The probe's answer with the right key: "not found" of the order asked."""
    asked = json.loads(request.content)["orderReference"]
    return httpx.Response(200, content=_dumps(not_found(asked)).encode())


def status_of(code: int) -> Answer:
    return lambda _: httpx.Response(code, json={"reason": "x"})


class Agent:
    """The agent: one answer for Purchase, one for Check Status; every
    request it got, by its address."""

    def __init__(self) -> None:
        self.purchase: Answer | None = None
        self.check: Answer | None = None
        self.sent: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.sent.append(url)
        answer = self.purchase if url == PURCHASE_URL else self.check
        if answer is None or url not in (PURCHASE_URL, API_URL):
            pytest.fail(f"no call to the agent was planned: {url}")
        return answer(request)

    def probes(self) -> int:
        return self.sent.count(API_URL)


class World:
    def __init__(self, connections: Connections, agent: Agent) -> None:
        self.connections = connections
        self.agent = agent
        self.t = 0.0

    def health(self) -> object:
        return self.connections.details()["c1"]

    def purchase(self) -> None:
        with pytest.raises(ConnectionFailedError):
            asyncio.run(self.connections.create_payment("c1", request()))

    def status(self) -> None:
        with pytest.raises(ConnectionFailedError):
            asyncio.run(self.connections.status("c1", PAYMENT))

    def probe_due(self, at: float) -> None:
        self.t = at
        asyncio.run(self.connections.probe_due())


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "now", lambda: NOW)


def build(tmp_path: Path) -> tuple[World, httpx.AsyncClient]:
    """The world of one connection ``c1``, its clock ``World.t``."""
    root = agent_set(
        tmp_path / "set",
        {
            "c1": {
                "type": "wayforpay",
                "enabled": True,
                "params": params(),
                "health": {"failures": FAILURES, "retry_s": int(RETRY_S)},
                "attempt": {"lifetime_s": 900, "per_minute": 60},
                "reconcile": {"first_s": 60, "every_s": 30},
            }
        },
        {
            "p1": {
                "currency": "UAH",
                "channels": [
                    {
                        "id": "card",
                        "kind": "card",
                        "direction": "topup",
                        "connection": "c1",
                        "method": "card",
                        "limits": {"min": 100, "max": None},
                        "fee": {"percent": "0", "fixed": 0, "payer": "person"},
                    }
                ],
            }
        },
    )
    config = read_set(root, {})
    known = config.agents
    active = resolve(
        config,
        "p1",
        {"c1": {"merchantSecretKey": KEY}},
        known,
        tariffs=tariffs_of(root),
    )
    agent = Agent()
    client = httpx.AsyncClient(transport=httpx.MockTransport(agent))
    made: World | None = None

    def clock() -> float:
        assert made is not None
        return made.t

    connections = Connections(
        active.connections,
        active.adapters,
        known,
        client,
        clock=clock,
        on_change=lambda: None,
    )
    made = World(connections, agent)
    return made, client


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made, client = build(tmp_path)
    yield made
    asyncio.run(client.aclose())


def health_lines(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    return [
        r.ctx  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == "connection.health"
    ]


HEALTHY = {"state": "healthy", "failures": 0}


# -- counted -------------------------------------------------------------------------


@pytest.mark.parametrize("code", [500, 502])
def test_a_5xx_of_purchase_is_counted(world: World, code: int) -> None:
    world.agent.purchase = status_of(code)
    for _ in range(FAILURES):
        world.purchase()
    assert world.health() == {"state": "unhealthy", "failures": FAILURES}


@pytest.mark.parametrize(
    "error", [httpx.ReadTimeout("slow"), httpx.ConnectError("gone")], ids=type
)
def test_a_timeout_of_purchase_without_an_answer_is_counted(
    world: World, error: Exception
) -> None:
    def broken(_: httpx.Request) -> httpx.Response:
        raise error

    world.agent.purchase = broken
    world.purchase()
    assert world.health() == {"state": "healthy", "failures": 1}


@pytest.mark.parametrize("code", [500, 503])
def test_a_5xx_of_check_status_is_counted(world: World, code: int) -> None:
    world.agent.check = status_of(code)
    world.status()
    assert world.health() == {"state": "healthy", "failures": 1}


@pytest.mark.parametrize(
    "answer",
    [
        lambda _: httpx.Response(200, content=_dumps(found()).encode()),
        status_of(403),
        unsigned,
    ],
    ids=["an order found", "a 403", "unsigned"],
)
def test_a_probe_out_of_form_still_counts(world: World, answer: Answer) -> None:
    """The probe's order is the adapter's: nobody outside moves it."""
    world.agent.check = answer
    assert asyncio.run(world.connections.odd_is_the_order("c1")) is False
    assert world.health() == {"state": "healthy", "failures": 1}


# -- not counted ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (refusal, "order_answer"),
        (unsigned, "not_in_form"),
        (status_of(400), "not_in_form"),
        (status_of(403), "order_answer"),
        (status_of(404), "not_in_form"),
        (status_of(499), "not_in_form"),
    ],
    ids=["a refusal", "1113", "400", "403", "404", "499"],
)
def test_an_answer_of_purchase_below_5xx_is_not_counted(
    world: World, answer: Answer, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Changed by DM-392: the reason tells a refusal of the order, or of our
    key, from an answer the agent's data does not know."""
    world.agent.purchase = answer
    with caplog.at_level(logging.INFO, logger="app.agents.boundary"):
        for _ in range(FAILURES + 2):
            world.purchase()
    assert world.health() == HEALTHY
    assert {line["reason"] for line in health_lines(caplog)} == {reason}


@pytest.mark.parametrize(
    "answer",
    [
        status_of(400),
        status_of(404),
        lambda _: httpx.Response(200, content=b"not json"),
        lambda _: httpx.Response(200, json=[]),
    ],
    ids=["400", "404", "not JSON", "not an object"],
)
def test_a_4xx_of_check_status_is_not_counted(world: World, answer: Answer) -> None:
    """A strange answer of the reconciliation (TZ 10.8): not counted, still
    a failure of the call -- the payment stays in the reconciliation. It
    asks no probe: the answer is of the order, not of our key.

    Changed by DM-391: 403 was here, "it asks no probe" of it too. It is the
    agent's word of our key, and asks for one: the test below."""
    world.agent.check = answer
    for _ in range(FAILURES + 2):
        world.status()
    assert world.health() == HEALTHY
    world.probe_due(RETRY_S * 10)
    assert world.agent.probes() == FAILURES + 2  # the statuses alone


@pytest.mark.parametrize("code", [401, 403])
def test_our_key_refused_by_check_status_asks_one_probe_a_retry_s(
    world: World, code: int
) -> None:
    """DM-391: the server of the agent refuses our key, no new payment. The
    answers count nothing, however many; the probe they mark meets the same
    and counts."""
    world.agent.check = status_of(code)
    for _ in range(FAILURES + 2):
        world.status()
    assert world.health() == HEALTHY
    world.probe_due(RETRY_S - 1)
    assert world.agent.probes() == FAILURES + 2  # the statuses alone
    world.probe_due(RETRY_S)
    world.probe_due(RETRY_S * 10)
    assert world.agent.probes() == FAILURES + 3
    assert world.health() == {"state": "healthy", "failures": 1}


@pytest.mark.parametrize("call", ["purchase", "status", "probe"])
def test_a_429_is_not_counted_on_any_call(world: World, call: str) -> None:
    world.agent.purchase = world.agent.check = status_of(429)
    for _ in range(FAILURES + 2):
        if call == "purchase":
            world.purchase()
        elif call == "status":
            world.status()
        else:
            assert asyncio.run(world.connections.odd_is_the_order("c1")) is False
    assert world.health() == HEALTHY


def test_a_429_of_the_probe_is_not_counted(world: World) -> None:
    """The probe of an unhealthy connection meets 429: not counted -- it does
    not keep the connection down longer, nor brings it back."""
    world.agent.check = status_of(500)
    for _ in range(FAILURES):
        world.status()
    assert world.health() == {"state": "unhealthy", "failures": FAILURES}
    world.agent.check = status_of(429)
    world.probe_due(RETRY_S)
    assert world.health() == {"state": "unhealthy", "failures": FAILURES}


def test_a_page_off_the_agent_s_host_is_refused_and_not_counted(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    """Fork 2 of the gate: the address never reaches the page; not counted, its
    line an error -- somebody must look; it asks no probe."""
    world.agent.purchase = lambda _: httpx.Response(
        200, json={"url": "https://evil.example/page?vkh=1"}
    )
    with caplog.at_level(logging.INFO, logger="app.agents.boundary"):
        for _ in range(FAILURES + 2):
            world.purchase()
    assert world.health() == HEALTHY
    lines = [
        r for r in caplog.records if getattr(r, "event", "") == "connection.health"
    ]
    assert {r.ctx["reason"] for r in lines} == {"off_host"}  # type: ignore[attr-defined]
    assert {r.levelno for r in lines} == {logging.ERROR}
    world.probe_due(RETRY_S * 10)
    assert world.agent.probes() == 0


def test_a_timeout_of_a_callback_parse_is_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TZ 10.8: a parse not finished -- by its timeout too -- never counts,
    a signed callback or not."""
    monkeypatch.setitem(boundary_module.TIMEOUTS, "parse_callback", 0.01)
    slow = module.Agent.parse_callback

    async def sleeping(self: module.Agent, request: object) -> object:
        await asyncio.sleep(0.05)
        return await slow(self, request)  # type: ignore[arg-type]

    monkeypatch.setattr(module.Agent, "parse_callback", sleeping)
    made, client = build(tmp_path)
    try:
        for _ in range(FAILURES + 2):
            with pytest.raises(ConnectionFailedError):
                asyncio.run(made.connections.parse_callback("c1", raw(callback())))
        assert made.health() == HEALTHY
    finally:
        asyncio.run(client.aclose())


def test_every_not_counted_line_names_its_reason(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    world.agent.purchase = refusal
    world.agent.check = status_of(429)
    with caplog.at_level(logging.INFO, logger="app.agents.boundary"):
        world.purchase()
        world.status()
        asyncio.run(
            world.connections.parse_callback(
                "c1", raw(callback(transactionStatus="SomethingNew"))
            )
        )
        asyncio.run(world.connections.parse_callback("c1", raw(b"{}")))
    lines = [line for line in health_lines(caplog) if line["counted"] is False]
    assert [line["reason"] for line in lines] == [
        "order_answer",
        "rate_limited",
        "form",
        "unconfirmed",
    ]
    assert all(line["reason"] in REASONS for line in lines)


# -- a refusal asks a probe (fork 5) -------------------------------------------------


def test_a_wrong_key_takes_the_connection_down_by_the_probe(world: World) -> None:
    """Our key typed wrong: the agent refuses every Purchase and answers
    Check Status unsigned. The refusals count nothing; each marks a probe,
    the probe is not of the form and counts -- ``FAILURES`` of them, one a
    ``retry_s``, take the connection down. Since DM-392 1113 is no refusal of
    an order: ``not_in_form`` marks the probe the same."""
    world.agent.purchase = unsigned
    world.agent.check = unsigned
    for step in range(1, FAILURES + 1):
        world.purchase()
        assert world.health() == {"state": "healthy", "failures": step - 1}
        world.probe_due(world.t + RETRY_S - 1)
        assert world.agent.probes() == step - 1  # not before ``retry_s``
        world.probe_due(world.t + 1)
        assert world.agent.probes() == step
    assert world.health() == {"state": "unhealthy", "failures": FAILURES}
    assert world.connections.available() == frozenset()


def test_a_stream_of_refusals_gets_one_probe_a_retry_s(world: World) -> None:
    """The right key: a refusal every second for three ``retry_s`` -- at
    most one probe a ``retry_s``, each in form; the channel stays. The
    probes: at 30 (the mark of 0), at 61 (the mark of 31, the first refusal
    after the probe); the mark of 62 is not due by 90."""
    world.agent.purchase = refusal
    world.agent.check = signed_not_found
    seconds = int(RETRY_S) * 3
    for second in range(seconds + 1):
        world.t = float(second)
        world.purchase()
        world.probe_due(float(second))
    assert world.agent.probes() == 2
    assert world.health() == HEALTHY
    assert world.connections.available() == frozenset({"c1"})


def test_the_probe_takes_the_mark_off(world: World) -> None:
    """One refusal, one probe: no refusal after it, no probe after it."""
    world.agent.purchase = refusal
    world.agent.check = signed_not_found
    world.purchase()
    world.probe_due(RETRY_S)
    world.probe_due(RETRY_S * 10)
    assert world.agent.probes() == 1


def test_a_purchase_in_form_asks_no_probe(world: World) -> None:
    world.agent.purchase = lambda _: httpx.Response(200, json={"url": PAGE})
    asyncio.run(world.connections.create_payment("c1", request()))
    world.probe_due(RETRY_S * 10)
    assert world.agent.probes() == 0
