"""The log sees each call of an agent and each change of a counter of health
(DM-313; TZ 10.13, 13.11 v0.14).

Every call through the boundary is one line ``agent.call``: the connection,
the call, the order, the HTTP status, the agent's status and code, the
verdict, the kind of an error. Every change of a counter is a line
``connection.health``; an answer not counted on purpose is one too, with its
reason; healthy <-> unhealthy is ``connection.state``. On the test server a
line of a call holds the raw body; on any other only the fields of
``ALLOWED``. No secret anywhere.

The agent is the strict fake. Its network is a mock transport of the core's
client, so the hook of the boundary sees a real HTTP answer; its status and
code it gives by ``note``, as an adapter does from a signed answer (the
adapter of the first agent: its own tests). The expected lines are written
out as the log holds them.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Callable, Coroutine, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents.boundary import ALLOWED, ConnectionFailedError, Connections
from app.agents.interface import (
    TRACE,
    CallbackRefused,
    OrderOdd,
    PageAction,
    PaymentRequest,
    RawReply,
    RawRequest,
    Unknown,
    Verified,
    note,
)
from app.configuration.loader import read_set, resolve
from primer_report import JsonFormatter
from tests.conftest import MARKER, TEST_ENV, client_for
from tests.fakes import AGENTS, channel, connection, profile, script, write_set
from tests.test_boundary import QR_ON_C2, SECRETS
from tests.test_callback import attempt, verified
from tests.test_invoice_page import CHANNELS, make_app

PAYMENT = uuid.UUID("00000000-0000-4000-8000-000000000001")
AGENT_URL = "https://agent.example/api"
ANSWER = b'{"said": "done", "person": "someone@example.test"}'
"""The agent's answer of the fake: a field of a person in it, as an agent's
answer may carry one -- the test server's log keeps it, no other does."""
APPROVED = Verified(
    payment_id=PAYMENT, result="approved", amount=50_750, currency="EUR"
)
REQUEST = PaymentRequest(
    payment_id=PAYMENT,
    charge=50_750,
    currency="EUR",
    method="m-card",
    lang="en",
    item_name="Top-up",
    callback_url="https://pay.instance.test/v1/callback/c1",
    lifetime_s=900,
)
CALLBACK = RawRequest(headers={}, body=b'{"from": "the agent", "card": "4111****1111"}')


class Log:
    """``Connections`` of ``c1`` (failures 3) and the finishing ``c2``, over
    a client whose transport answers ``ANSWER``; ``raw`` -- the test server."""

    def __init__(self, root: Path, raw: bool) -> None:
        write_set(
            root,
            {"c1": connection(failures=3), "c2": connection(enabled=False)},
            {"p1": profile(channel(), QR_ON_C2)},
        )
        active = resolve(read_set(root, AGENTS), "p1", SECRETS, AGENTS)
        self.client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, content=ANSWER))
        )
        self.connections = Connections(
            active.connections,
            active.adapters,
            AGENTS,
            self.client,
            finishing=active.finishing,
            raw=raw,
        )

    def asks(
        self, status: str | None = None, code: str | None = None
    ) -> Callable[[], Coroutine[object, object, None]]:
        """What the fake does inside its call: one request to its agent, and
        the agent's words by ``note`` when given."""

        async def run() -> None:
            await self.client.post(AGENT_URL, json={"q": 1})
            if status is not None and code is not None:
                note(status, code)

        return run


@pytest.fixture(params=[True, False], ids=["test server", "production"])
def log(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Log]:
    made = Log(tmp_path / "set", raw=request.param)
    yield made
    asyncio.run(made.client.aclose())


@pytest.fixture
def test_server(tmp_path: Path) -> Iterator[Log]:
    made = Log(tmp_path / "set", raw=True)
    yield made
    asyncio.run(made.client.aclose())


@pytest.fixture
def production(tmp_path: Path) -> Iterator[Log]:
    made = Log(tmp_path / "set", raw=False)
    yield made
    asyncio.run(made.client.aclose())


def run[T](awaitable: Coroutine[object, object, T]) -> T:
    return asyncio.run(awaitable)


def lines(caplog: pytest.LogCaptureFixture, event: str) -> list[dict[str, object]]:
    return [
        r.ctx  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == event
    ]


def line(**fields: object) -> dict[str, object]:
    """A line ``agent.call`` with every field of a call, ``None`` unless
    given."""
    base: dict[str, object] = {
        "connection": "c1",
        "call": None,
        "order": None,
        "http_status": None,
        "agent_status": None,
        "reason_code": None,
        "verdict": None,
        "error_class": None,
    }
    return {**base, **fields}


# -- one line per call ---------------------------------------------------------------

ORDER = str(PAYMENT)


def test_each_call_writes_one_line_with_its_status_and_code(
    production: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """Every call and every verdict of the grid of the gate: one line each,
    in the order made, the agent's status and code where it gave them."""
    c = production.connections
    plan = script("c1")
    plan.expect(
        "create_payment",
        returns=PageAction(kind="external", url="https://pay.fake-agent.example/p"),
        runs=production.asks(),
    )
    plan.expect("status", returns=APPROVED, runs=production.asks("Done", "100"))
    plan.expect(
        "status", returns=Unknown(payment_id=PAYMENT), runs=production.asks("No", "7")
    )
    plan.expect(
        "status", returns=OrderOdd(payment_id=PAYMENT), runs=production.asks("Odd", "8")
    )
    plan.expect("status", raises=RuntimeError("x"), runs=production.asks())
    plan.expect("probe", returns=None, runs=production.asks())
    plan.expect("parse_callback", returns=APPROVED)
    plan.expect("parse_callback", returns=CallbackRefused(reason="unconfirmed"))
    plan.expect("callback_reply", returns=RawReply(status=200, headers={}, body=b""))
    with caplog.at_level(logging.INFO):
        run(c.create_payment("c1", REQUEST))
        run(c.status("c1", PAYMENT))
        run(c.status("c1", PAYMENT))
        run(c.status("c1", PAYMENT))
        with pytest.raises(ConnectionFailedError):
            run(c.status("c1", PAYMENT))
        assert run(c.odd_is_the_order("c1")) is True
        run(c.parse_callback("c1", CALLBACK))
        run(c.parse_callback("c1", CALLBACK))
        run(c.callback_reply("c1", APPROVED))
    assert lines(caplog, "agent.call") == [
        line(
            call="create_payment", order=ORDER, http_status=200, verdict="page:external"
        ),
        line(
            call="status",
            order=ORDER,
            http_status=200,
            agent_status="Done",
            reason_code="100",
            verdict="verified:approved",
            amount=50_750,
            currency="EUR",
        ),
        line(
            call="status",
            order=ORDER,
            http_status=200,
            agent_status="No",
            reason_code="7",
            verdict="unknown",
        ),
        line(
            call="status",
            order=ORDER,
            http_status=200,
            agent_status="Odd",
            reason_code="8",
            verdict="order_odd",
        ),
        line(
            call="status",
            order=ORDER,
            http_status=200,
            verdict="error",
            error_class="RuntimeError",
        ),
        line(call="probe", http_status=200, verdict="ok"),
        line(
            call="parse_callback",
            verdict="verified:approved",
            amount=50_750,
            currency="EUR",
        ),
        line(call="parse_callback", verdict="refused:unconfirmed"),
        line(call="callback_reply", order=ORDER, verdict="reply"),
    ]


def test_the_reconciliation_s_question_has_its_line(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The question the stand could not see (DM-313): the reconciliation
    asks an open order -- its line says what came back."""
    from tests.test_reconcile_fair import World, payments

    [ident] = payments(migrated_db, ("c1", 0))
    world = World(tmp_path / "set", migrated_db)
    try:
        script("c1").expect("status", returns=OrderOdd(payment_id=ident))
        script("c1").expect("probe", returns=None)
        with caplog.at_level(logging.INFO):
            world.step()
    finally:
        asyncio.run(world.client.aclose())
        asyncio.run(world.engine.dispose())
    calls = lines(caplog, "agent.call")
    assert [(c["call"], c["order"], c["verdict"]) for c in calls] == [
        ("status", str(ident), "order_odd"),
        ("probe", None, "ok"),
    ]
    assert lines(caplog, "connection.health") == [
        {
            "connection": "c1",
            "call": "status",
            "verdict": "order_odd",
            "counted": False,
            "reason": "order_odd",
        }
    ]


# -- the counter ---------------------------------------------------------------------


def test_every_change_of_the_counter_is_a_line(
    production: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """Three errors (allowed 3): three lines, the third turns the connection
    unhealthy -- a line of its own; a success resets the counter -- a line --
    and turns it healthy -- another. A success at 0 changes nothing: no line."""
    c = production.connections
    for _ in range(3):
        script("c1").expect("status", raises=RuntimeError("x"))
    script("c1").expect("probe", returns=None)
    script("c1").expect("status", returns=APPROVED)
    with caplog.at_level(logging.INFO):
        for _ in range(3):
            with pytest.raises(ConnectionFailedError):
                run(c.status("c1", PAYMENT))
        assert run(c.odd_is_the_order("c1")) is True
        run(c.status("c1", PAYMENT))
    counted = [
        {
            "connection": "c1",
            "call": "status",
            "error_class": "RuntimeError",
            "counted": True,
            "failures": n,
            "allowed": 3,
        }
        for n in (1, 2, 3)
    ]
    reset = {
        "connection": "c1",
        "call": "probe",
        "counted": True,
        "reason": "reset",
        "failures": 0,
        "allowed": 3,
    }
    assert lines(caplog, "connection.health") == [*counted, reset]
    assert lines(caplog, "connection.state") == [
        {"connection": "c1", "state": "unhealthy", "failures": 3},
        {"connection": "c1", "state": "healthy", "failures": 0},
    ]


def test_what_is_not_counted_says_why(
    production: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """An unconfirmed callback (DM-287), an odd answer of one order (DM-281),
    a failure of a finishing connection (DM-285): each a line ``counted:
    false`` with its reason -- the defence seen working."""
    c = production.connections
    script("c1").expect("parse_callback", returns=CallbackRefused(reason="unconfirmed"))
    script("c1").expect("status", returns=OrderOdd(payment_id=PAYMENT))
    script("c2").expect("status", raises=RuntimeError("x"))
    with caplog.at_level(logging.INFO):
        run(c.parse_callback("c1", CALLBACK))
        run(c.status("c1", PAYMENT))
        with pytest.raises(ConnectionFailedError):
            run(c.status("c2", PAYMENT))
    assert lines(caplog, "connection.health") == [
        {
            "connection": "c1",
            "call": "parse_callback",
            "verdict": "refused:unconfirmed",
            "counted": False,
            "reason": "unconfirmed",
        },
        {
            "connection": "c1",
            "call": "status",
            "verdict": "order_odd",
            "counted": False,
            "reason": "order_odd",
        },
        {
            "connection": "c2",
            "call": "status",
            "verdict": "RuntimeError",
            "counted": False,
            "reason": "finishing",
        },
    ]
    assert c.details()["c1"] == {"state": "healthy", "failures": 0}


# -- the trace of a call -------------------------------------------------------------


def test_a_call_without_note_carries_nothing_of_the_one_before(
    production: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """The trace is set and reset by the boundary for each call: a status
    and a code noted by one call are not the next one's."""
    c = production.connections
    script("c1").expect("status", returns=APPROVED, runs=production.asks("Done", "1"))
    script("c1").expect("status", returns=APPROVED)
    with caplog.at_level(logging.INFO):
        run(c.status("c1", PAYMENT))
        run(c.status("c1", PAYMENT))
    first, second = lines(caplog, "agent.call")
    assert (first["agent_status"], first["reason_code"], first["http_status"]) == (
        "Done",
        "1",
        200,
    )
    assert (second["agent_status"], second["reason_code"], second["http_status"]) == (
        None,
        None,
        None,
    )


def test_two_calls_at_once_keep_their_traces_apart(
    production: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """``c1`` notes, then waits while ``c2`` notes and ends: each line holds
    its own call's words."""
    c = production.connections
    other = uuid.UUID("00000000-0000-4000-8000-000000000002")

    async def slow() -> None:
        note("One", "1")
        await asyncio.sleep(0.05)

    async def quick() -> None:
        note("Two", "2")

    script("c1").expect("status", returns=APPROVED, runs=slow)
    script("c2").expect(
        "status",
        returns=Verified(payment_id=other, result="declined", amount=1, currency="EUR"),
        runs=quick,
    )

    async def both() -> None:
        await asyncio.gather(c.status("c1", PAYMENT), c.status("c2", other))

    with caplog.at_level(logging.INFO):
        run(both())
    found = {
        str(x["connection"]): (x["agent_status"], x["reason_code"])
        for x in lines(caplog, "agent.call")
    }
    assert found == {"c1": ("One", "1"), "c2": ("Two", "2")}


# -- the test server and production --------------------------------------------------


def test_the_test_server_logs_the_raw_bodies(
    test_server: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """The agent's answer whole, and a callback's body as it came -- the
    person's fields in them too: no person is on a test server."""
    c = test_server.connections
    script("c1").expect("status", returns=APPROVED, runs=test_server.asks())
    script("c1").expect("parse_callback", returns=APPROVED)
    with caplog.at_level(logging.INFO):
        run(c.status("c1", PAYMENT))
        run(c.parse_callback("c1", CALLBACK))
    status, callback = lines(caplog, "agent.call")
    assert status["raw"] == ANSWER.decode()
    assert callback["raw"] == CALLBACK.body.decode()


def test_a_body_not_of_utf_8_is_kept_with_replacement(
    test_server: Log, caplog: pytest.LogCaptureFixture
) -> None:
    script("c1").expect("parse_callback", returns=CallbackRefused(reason="unconfirmed"))
    with caplog.at_level(logging.INFO):
        run(test_server.connections.parse_callback("c1", RawRequest({}, b"a\xffb")))
    [found] = lines(caplog, "agent.call")
    assert found["raw"] == "a�b"


def test_production_logs_no_raw_body(
    production: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """The pair: the same calls on production -- no ``raw``, nothing of the
    person's fields anywhere in the log."""
    c = production.connections
    script("c1").expect("status", returns=APPROVED, runs=production.asks())
    script("c1").expect("parse_callback", returns=APPROVED)
    with caplog.at_level(logging.DEBUG):
        run(c.status("c1", PAYMENT))
        run(c.parse_callback("c1", CALLBACK))
    found = lines(caplog, "agent.call")
    assert len(found) == 2
    assert all("raw" not in each for each in found)
    text = "\n".join(str(vars(r)) for r in caplog.records)
    assert "someone@example.test" not in text
    assert "4111****1111" not in text


def test_production_never_reads_a_body(production: Log) -> None:
    """The first guard: on production the trace never holds a body -- not
    the agent's answer, not a callback's -- so the list of the line (the
    second guard) has nothing of it to drop."""
    seen: list[object] = []

    async def looks() -> None:
        await production.asks()()
        trace = TRACE.get()
        assert trace is not None
        seen.append((trace.keep_raw, trace.raw, trace.http_status))

    async def looks_at_callback() -> None:
        trace = TRACE.get()
        assert trace is not None
        seen.append((trace.keep_raw, trace.raw))

    script("c1").expect("status", returns=APPROVED, runs=looks)
    script("c1").expect("parse_callback", returns=APPROVED, runs=looks_at_callback)
    run(production.connections.status("c1", PAYMENT))
    run(production.connections.parse_callback("c1", CALLBACK))
    assert seen == [(False, None, 200), (False, None)]


def test_the_list_takes_off_a_field_no_line_has_yet(
    production: Log, test_server: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """The second guard alone: a field off the list -- one a later change
    might add -- never reaches production's log; the test server's keeps it."""
    fields: dict[str, object] = {"connection": "c1", "raw": "b", "card": "4111"}
    with caplog.at_level(logging.INFO):
        production.connections._line(logging.INFO, "agent.call", dict(fields))  # type: ignore[arg-type]
        test_server.connections._line(logging.INFO, "agent.call", dict(fields))  # type: ignore[arg-type]
    assert lines(caplog, "agent.call") == [{"connection": "c1"}, fields]


def test_production_logs_the_allowed_fields_alone(
    log: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """Every line of the boundary on production holds the fields of
    ``ALLOWED`` alone; the test server's adds ``raw`` and nothing else."""
    c = log.connections
    # Changed by DM-314: an error after the agent's answer below 5xx counts
    # no more -- the error that counts here has no answer, the agent's words
    # come with the odd one.
    script("c1").expect("status", raises=RuntimeError("x"))
    script("c1").expect(
        "status", returns=OrderOdd(payment_id=PAYMENT), runs=log.asks("S", "1")
    )
    script("c1").expect("parse_callback", returns=APPROVED)
    with caplog.at_level(logging.INFO):
        with pytest.raises(ConnectionFailedError):
            run(c.status("c1", PAYMENT))
        run(c.status("c1", PAYMENT))
        run(c.parse_callback("c1", CALLBACK))
    ours = [
        r.ctx  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") in ("agent.call", "connection.health")
    ]
    assert len(ours) == 6
    extra = set().union(*(set(each) for each in ours)) - ALLOWED
    assert extra == ({"raw"} if log.connections._raw else set())


@pytest.mark.parametrize(
    ("role", "raw"),
    [("test", True), ("preview", False), ("prod", False), ("Test", False)],
)
def test_a_role_not_test_is_production(
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    role: str,
    raw: bool,
) -> None:
    """Only the literal ``test`` keeps raw bodies: ``preview``, ``prod`` or
    any other word -- production's rules."""
    app = make_app(tmp_path / "set", migrated_db, CHANNELS, role=role)
    for client in client_for(app):
        with caplog.at_level(logging.INFO):
            attempt(client)
    [found] = lines(caplog, "agent.call")
    assert ("raw" in found) is raw


# -- no secret -----------------------------------------------------------------------


def neutral(client: TestClient) -> int:
    """A callback with no field of a person: the test server's log keeps
    the body, and the marker of the tests stands for secrets alone here."""
    response = client.post("/v1/callback/c1", content=b'{"neutral": 1}')
    return int(response.status_code)


@pytest.mark.parametrize("role", ["test", "prod"])
def test_no_secret_in_the_log_on_either_server(
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
) -> None:
    """The keys of the environment and the connection's secret carry the
    marker (tests/conftest.py); every call of the app on either server, the
    whole log as ``JsonFormatter`` writes it: no marker anywhere."""
    monkeypatch.setenv("PRIMER_RELEASE", TEST_ENV["PRIMER_RELEASE"])
    formatter = JsonFormatter("velpay")
    app = make_app(tmp_path / "set", migrated_db, CHANNELS, role=role)
    with caplog.at_level(logging.DEBUG):
        for client in client_for(app):
            ident = attempt(client)
            script("c1").expect("parse_callback", returns=verified(ident)).expect(
                "callback_reply",
                returns=RawReply(status=200, headers={}, body=b"accept"),
            )
            assert neutral(client) == 200
            script("c1").expect(
                "parse_callback", returns=CallbackRefused(reason="unconfirmed")
            )
            assert neutral(client) == 503
    written = "\n".join(formatter.format(r) for r in caplog.records)
    assert len(written) > 0
    assert json.loads(written.splitlines()[0])["service"] == "velpay"
    assert "agent.call" in written
    assert MARKER not in written
