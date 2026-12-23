"""The boundary of the adapters (DM-258): timeouts, the trap, the form of what
comes back, the health of a connection, trying again, the callback, the
sockets. Every adapter here is the strict fake of ``tests.fakes``: an
unplanned call fails the test in the fixture's teardown."""

import asyncio
import logging
import uuid
from collections.abc import Coroutine, Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from app.agents.boundary import (
    NOT_TAKEN,
    TIMEOUTS,
    ConnectionFailedError,
    Connections,
    NotSupportedError,
)
from app.agents.interface import (
    AgentType,
    CallbackRefused,
    PageAction,
    PaymentRequest,
    RawReply,
    RawRequest,
    Verified,
)
from app.agents.registry import Known
from app.configuration.loader import read_set, resolve
from tests.conftest import MARKER
from tests.fakes import (
    AGENTS,
    ANY,
    FAKE,
    channel,
    connection,
    profile,
    script,
    tariffs_of,
    write_set,
)

PAYMENT = uuid.UUID("00000000-0000-4000-8000-000000000001")
OTHER = uuid.UUID("00000000-0000-4000-8000-000000000002")
SECRETS = {"c1": {"key": f"{MARKER}-c1"}, "c2": {"key": f"{MARKER}-c2"}}
REQUEST = PaymentRequest(
    payment_id=PAYMENT,
    charge=50_750,
    currency="EUR",
    method="m-card",
    lang="en",
    item_name="Balance top-up",
    callback_url="https://velpay.example/v1/callback/c1",
    lifetime_s=900,
    created_at=datetime(2026, 12, 8, 10, 0, tzinfo=UTC),
)
ACTION = PageAction(kind="external", url="https://pay.fake-agent.example/pay/1")
APPROVED = Verified(
    payment_id=PAYMENT, result="approved", amount=50_750, currency="EUR"
)
RAW = RawRequest(headers={"x-sign": "s"}, body=b'{"id": 1}')
REPLY = RawReply(status=200, headers={"content-type": "text/plain"}, body=b"OK")
BOOM = RuntimeError(f"agent said {MARKER}")
QR_ON_C2 = channel(id="qr", kind="qr", method="m-qr", connection="c2")


class Clock:
    """A monotonic clock the test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Boundary:
    """``Connections`` of a package with ``c1`` (failures 3, retry 60 s) and
    the disabled ``c2``; ``changes`` counts the calls of ``on_change``."""

    def __init__(
        self, root: Path, agents: dict[str, Known] | None = None, failures: int = 3
    ) -> None:
        known = agents or AGENTS
        write_set(
            root,
            {
                "c1": connection(failures=failures, retry_s=60),
                "c2": connection(enabled=False),
            },
            {"p1": profile(channel(), QR_ON_C2)},
        )
        active = resolve(
            read_set(root, known), "p1", SECRETS, known, tariffs=tariffs_of(root)
        )
        self.clock = Clock()
        self.changes = 0
        self.client = httpx.AsyncClient()
        self.connections = Connections(
            active.connections,
            active.adapters,
            known,
            self.client,
            clock=self.clock,
            on_change=self.changed,
        )

    def changed(self) -> None:
        self.changes += 1


@pytest.fixture
def boundary(tmp_path: Path) -> Iterator[Boundary]:
    made = Boundary(tmp_path / "set")
    yield made
    asyncio.run(made.client.aclose())


def run[T](awaitable: Coroutine[object, object, T]) -> T:
    return asyncio.run(awaitable)


def fails(boundary: Boundary, times: int = 1) -> None:
    """``times`` failed ``status`` calls of ``c1``."""
    for _ in range(times):
        script("c1").expect("status", raises=BOOM)
        with pytest.raises(ConnectionFailedError):
            run(boundary.connections.status("c1", PAYMENT))


def succeeds(boundary: Boundary) -> None:
    script("c1").expect("status", given=PAYMENT, returns=APPROVED)
    assert run(boundary.connections.status("c1", PAYMENT)) == APPROVED


def events(caplog: pytest.LogCaptureFixture) -> list[tuple[str, dict[str, object]]]:
    """The lines of the connection, ``connection.health`` among them since
    DM-313: each change of the counter is its own line."""
    return [
        (r.event, r.ctx)  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "").startswith("connection.")
    ]


# -- a call that goes well ------------------------------------------------------


def test_a_call_in_form_comes_back(boundary: Boundary) -> None:
    script("c1").expect("create_payment", given=REQUEST, returns=ACTION)
    assert run(boundary.connections.create_payment("c1", REQUEST)) == ACTION
    assert boundary.connections.available() == {"c1"}


def test_an_embedded_action_comes_back(boundary: Boundary) -> None:
    embedded = PageAction(kind="embedded", params={"token": "t-1"})
    script("c1").expect("create_payment", returns=embedded)
    assert run(boundary.connections.create_payment("c1", REQUEST)) == embedded


def test_a_disabled_connection_has_no_adapter(tmp_path: Path) -> None:
    """Changed by DM-285: a disabled connection with its secrets is
    finishing and has an adapter (``tests/test_finishing.py``); the one with
    no adapter is now the disabled connection without its secrets -- the
    fixture gives ``c2`` its secrets, so this test builds its own."""
    write_set(
        tmp_path,
        {"c1": connection(), "c2": connection(enabled=False)},
        {"p1": profile(channel(), QR_ON_C2)},
    )
    given = {"c1": SECRETS["c1"]}
    active = resolve(
        read_set(tmp_path, AGENTS), "p1", given, AGENTS, tariffs=tariffs_of(tmp_path)
    )
    client = httpx.AsyncClient()
    connections = Connections(active.connections, active.adapters, AGENTS, client)
    with pytest.raises(ConnectionFailedError):
        run(connections.status("c2", PAYMENT))
    assert "c2" not in connections.available()
    run(client.aclose())


# -- the timeouts ---------------------------------------------------------------


def test_the_core_s_timeouts_by_kind_of_call() -> None:
    assert TIMEOUTS == {
        "create_payment": 10.0,
        "status": 10.0,
        "probe": 10.0,
        "parse_callback": 2.0,
        "callback_reply": 2.0,
        "repeat": 10.0,
    }


def test_an_agent_s_type_lowers_a_timeout_never_raises_it(tmp_path: Path) -> None:
    slow = AgentType(
        name=FAKE.name,
        params=FAKE.params,
        secrets=FAKE.secrets,
        methods=FAKE.methods,
        external_hosts=FAKE.external_hosts,
        factory=FAKE.factory,
        person_fields=FAKE.person_fields,
        dropped_fields=FAKE.dropped_fields,
        timeouts={"status": 60.0, "probe": 1.0},
    )
    made = Boundary(tmp_path / "set", {"fakeagent": Known(slow, frozenset())})
    limits = made.connections.limits("c1")
    asyncio.run(made.client.aclose())
    assert limits["status"] == 10.0
    assert limits["probe"] == 1.0
    assert limits["parse_callback"] == 2.0


def test_a_call_that_hangs_is_cut_at_its_timeout(
    boundary: Boundary, caplog: pytest.LogCaptureFixture
) -> None:
    script("c1").expect("status", hangs=True)
    with caplog.at_level(logging.WARNING), pytest.raises(ConnectionFailedError):
        run(boundary.connections.status("c1", PAYMENT))
    assert events(caplog) == [
        (
            "connection.error",
            {"connection": "c1", "call": "status", "error": "TimeoutError"},
        ),
        (
            "connection.health",
            {
                "connection": "c1",
                "call": "status",
                "error_class": "TimeoutError",
                "counted": True,
                "failures": 1,
                "allowed": 3,
            },
        ),
    ]
    assert boundary.connections.details()["c1"] == {"state": "healthy", "failures": 1}


def test_a_call_that_blocks_the_loop_is_thrown_away(
    boundary: Boundary, caplog: pytest.LogCaptureFixture
) -> None:
    """KNOWN CEILING: the standstill happens; its result is not taken."""
    script("c1").expect("status", returns=APPROVED, blocks_s=0.4)
    with caplog.at_level(logging.WARNING), pytest.raises(ConnectionFailedError):
        run(boundary.connections.status("c1", PAYMENT))
    assert events(caplog) == [
        (
            "connection.blocked",
            {"connection": "c1", "call": "status", "error": "blocked"},
        ),
        (
            "connection.health",
            {
                "connection": "c1",
                "call": "status",
                "error_class": "blocked",
                "counted": True,
                "failures": 1,
                "allowed": 3,
            },
        ),
    ]


# -- the trap -------------------------------------------------------------------


def test_an_exception_is_an_error_of_the_connection_without_its_text(
    boundary: Boundary, caplog: pytest.LogCaptureFixture
) -> None:
    script("c1").expect("create_payment", raises=BOOM)
    with caplog.at_level(logging.DEBUG), pytest.raises(ConnectionFailedError) as caught:
        run(boundary.connections.create_payment("c1", REQUEST))
    assert caught.value.__cause__ is None
    assert MARKER not in str(caught.value)
    assert events(caplog) == [
        (
            "connection.error",
            {"connection": "c1", "call": "create_payment", "error": "RuntimeError"},
        ),
        (
            "connection.health",
            {
                "connection": "c1",
                "call": "create_payment",
                "error_class": "RuntimeError",
                "counted": True,
                "failures": 1,
                "allowed": 3,
            },
        ),
    ]
    assert not any(MARKER in r.getMessage() for r in caplog.records)
    assert not any(MARKER in str(vars(r)) for r in caplog.records)


def test_a_cancellation_is_not_an_adapter_s_error(boundary: Boundary) -> None:
    script("c1").expect("status", raises=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        run(boundary.connections.status("c1", PAYMENT))
    assert boundary.connections.details()["c1"] == {"state": "healthy", "failures": 0}


# -- the form of what comes back -------------------------------------------------


@pytest.mark.parametrize(
    "returned",
    [
        None,
        {"kind": "external", "url": "https://pay.fake-agent.example/pay/1"},
        PageAction(kind="external", url="http://pay.fake-agent.example/pay/1"),
        PageAction(kind="external", url=None),
        PageAction(
            kind="external", url="https://pay.fake-agent.example", params={"x": 1}
        ),
        PageAction(kind="embedded"),
        PageAction(
            kind="embedded", params={"x": 1}, url="https://pay.fake-agent.example"
        ),
        PageAction(kind="other", url="https://pay.fake-agent.example"),  # type: ignore[arg-type]
    ],
)
def test_a_page_action_out_of_form_is_an_error(
    boundary: Boundary, returned: object
) -> None:
    script("c1").expect("create_payment", returns=returned)
    with pytest.raises(ConnectionFailedError):
        run(boundary.connections.create_payment("c1", REQUEST))
    assert boundary.connections.details()["c1"] == {"state": "healthy", "failures": 1}


@pytest.mark.parametrize(
    "returned",
    [
        Verified(payment_id=PAYMENT, result="paid", amount=1, currency="EUR"),  # type: ignore[arg-type]
        Verified(payment_id=PAYMENT, result="approved", amount=0, currency="EUR"),
        Verified(payment_id=PAYMENT, result="approved", amount=-1, currency="EUR"),
        Verified(payment_id=PAYMENT, result="approved", amount=1.0, currency="EUR"),  # type: ignore[arg-type]
        Verified(payment_id=PAYMENT, result="approved", amount=True, currency="EUR"),
        Verified(payment_id=PAYMENT, result="approved", amount=1, currency="XTS"),
        Verified(payment_id=PAYMENT, result="approved", amount=1, currency="eur"),
        Verified(payment_id=OTHER, result="approved", amount=1, currency="EUR"),
        Verified(payment_id=str(PAYMENT), result="approved", amount=1, currency="EUR"),  # type: ignore[arg-type]
    ],
)
def test_a_verdict_out_of_form_is_an_error(
    boundary: Boundary, returned: object
) -> None:
    script("c1").expect("status", returns=returned)
    with pytest.raises(ConnectionFailedError):
        run(boundary.connections.status("c1", PAYMENT))


@pytest.mark.parametrize(
    "result", ["approved", "declined", "cancelled", "expired", "pending", "failed"]
)
def test_every_result_of_the_interface_is_in_form(
    boundary: Boundary, result: str
) -> None:
    verdict = Verified(payment_id=PAYMENT, result=result, amount=1, currency="EUR")  # type: ignore[arg-type]
    script("c1").expect("status", returns=verdict)
    assert run(boundary.connections.status("c1", PAYMENT)) == verdict


# -- the health of a connection --------------------------------------------------


def test_n_errors_in_a_row_make_it_unhealthy(boundary: Boundary) -> None:
    fails(boundary, 2)
    assert boundary.connections.available() == {"c1"}
    assert boundary.changes == 0
    fails(boundary)
    assert boundary.connections.available() == frozenset()
    assert boundary.connections.details()["c1"] == {"state": "unhealthy", "failures": 3}
    assert boundary.changes == 1


def test_one_failure_allowed_takes_it_down_at_once(tmp_path: Path) -> None:
    made = Boundary(tmp_path / "set", failures=1)
    script("c1").expect("status", raises=BOOM)
    with pytest.raises(ConnectionFailedError):
        run(made.connections.status("c1", PAYMENT))
    asyncio.run(made.client.aclose())
    assert made.connections.available() == frozenset()


def test_a_success_counts_back_to_zero(boundary: Boundary) -> None:
    fails(boundary, 2)
    succeeds(boundary)
    assert boundary.connections.details()["c1"] == {"state": "healthy", "failures": 0}
    fails(boundary, 2)
    assert boundary.connections.available() == {"c1"}


def test_on_change_only_when_the_set_changes(boundary: Boundary) -> None:
    fails(boundary, 6)
    assert boundary.changes == 1
    boundary.clock.now += 60
    script("c1").expect("probe")
    run(boundary.connections.probe_due())
    assert boundary.changes == 2
    succeeds(boundary)
    assert boundary.changes == 2


def test_details_name_each_connection_without_a_secret(boundary: Boundary) -> None:
    fails(boundary)
    details = boundary.connections.details()
    assert details == {
        "c1": {"state": "healthy", "failures": 1},
        "c2": {"state": "disabled", "failures": 0},
    }
    assert MARKER not in str(details)


# -- trying again ---------------------------------------------------------------


def test_no_probe_before_retry_s(boundary: Boundary) -> None:
    fails(boundary, 3)
    boundary.clock.now += 59
    run(boundary.connections.probe_due())  # the strict fake: no call planned
    assert boundary.connections.available() == frozenset()


def test_no_probe_of_a_healthy_connection(boundary: Boundary) -> None:
    fails(boundary, 2)
    boundary.clock.now += 3600
    run(boundary.connections.probe_due())


def test_a_probe_that_goes_well_brings_it_back(boundary: Boundary) -> None:
    fails(boundary, 3)
    boundary.clock.now += 60
    script("c1").expect("probe")
    run(boundary.connections.probe_due())
    assert boundary.connections.available() == {"c1"}
    assert boundary.connections.details()["c1"] == {"state": "healthy", "failures": 0}


def test_a_failed_probe_waits_retry_s_again(boundary: Boundary) -> None:
    fails(boundary, 3)
    boundary.clock.now += 60
    script("c1").expect("probe", raises=BOOM)
    run(boundary.connections.probe_due())
    assert boundary.connections.available() == frozenset()
    boundary.clock.now += 59
    run(boundary.connections.probe_due())  # not yet: the strict fake has no call
    boundary.clock.now += 1
    script("c1").expect("probe")
    run(boundary.connections.probe_due())
    assert boundary.connections.available() == {"c1"}
    assert boundary.changes == 2


def test_a_probe_out_of_form_is_a_failure(boundary: Boundary) -> None:
    fails(boundary, 3)
    boundary.clock.now += 60
    script("c1").expect("probe", returns="ok")
    run(boundary.connections.probe_due())
    assert boundary.connections.available() == frozenset()


def test_the_monitor_probes_on_its_own(boundary: Boundary) -> None:
    fails(boundary, 3)
    boundary.clock.now += 60
    script("c1").expect("probe")

    async def a_while() -> None:
        task = asyncio.create_task(boundary.connections.monitor(every_s=0.01))
        await asyncio.sleep(0.1)
        task.cancel()

    run(a_while())
    assert boundary.connections.available() == {"c1"}


# -- the callback ---------------------------------------------------------------


def test_a_verified_callback_comes_back(boundary: Boundary) -> None:
    script("c1").expect("parse_callback", given=RAW, returns=APPROVED)
    assert run(boundary.connections.parse_callback("c1", RAW)) == APPROVED


def test_an_unconfirmed_callback_is_not_the_connection_s_error(
    boundary: Boundary,
) -> None:
    """A forged request must not take a merchant down.

    Changed by DM-278: the reason ``signature`` is ``unconfirmed`` -- any
    request without a signature that holds, whatever its body."""
    refused = CallbackRefused(reason="unconfirmed")
    for _ in range(5):
        script("c1").expect("parse_callback", returns=refused)
        assert run(boundary.connections.parse_callback("c1", RAW)) == refused
    assert boundary.connections.details()["c1"] == {"state": "healthy", "failures": 0}


def test_a_refused_form_is_not_counted(boundary: Boundary) -> None:
    """Changed by DM-314 (TZ 10.8): a signed callback not of the agent's form
    was the connection's error; it counts no more -- the agent does not send
    it again on our 503, the reconciliation finishes the payment."""
    refused = CallbackRefused(reason="form")
    for _ in range(5):
        script("c1").expect("parse_callback", returns=refused)
        assert run(boundary.connections.parse_callback("c1", RAW)) == refused
    assert boundary.connections.available() == frozenset({"c1"})
    assert boundary.connections.details()["c1"] == {"state": "healthy", "failures": 0}


@pytest.mark.parametrize("how", [{"raises": BOOM}, {"hangs": True}, {"returns": None}])
def test_a_broken_parse_is_refused_and_not_counted(
    boundary: Boundary, how: dict[str, object]
) -> None:
    """Changed by DM-314 (TZ 10.8): a parse not finished -- by its timeout
    too -- is no call of the agent: refused, never counted."""
    script("c1").expect("parse_callback", **how)
    with pytest.raises(ConnectionFailedError):
        run(boundary.connections.parse_callback("c1", RAW))
    assert boundary.connections.details()["c1"] == {"state": "healthy", "failures": 0}


def test_the_adapter_s_reply_goes_out(boundary: Boundary) -> None:
    script("c1").expect("callback_reply", given=APPROVED, returns=REPLY)
    assert run(boundary.connections.callback_reply("c1", APPROVED)) == REPLY


@pytest.mark.parametrize(
    "how",
    [
        {"raises": BOOM},
        {"hangs": True},
        {"returns": None},
        {"returns": RawReply(status=200, headers={}, body="OK")},  # type: ignore[arg-type]
        {"returns": RawReply(status=700, headers={}, body=b"")},
        {"returns": RawReply(status=200, headers={"a": 1}, body=b"")},  # type: ignore[dict-item]
    ],
)
def test_a_broken_reply_is_answered_by_the_core_with_503(
    boundary: Boundary, how: dict[str, object]
) -> None:
    """Not counted since DM-314: a reply not made is no call of the agent."""
    script("c1").expect("callback_reply", given=ANY, **how)
    assert run(boundary.connections.callback_reply("c1", APPROVED)) == NOT_TAKEN
    assert RawReply(status=503, headers={}, body=b"") == NOT_TAKEN
    assert boundary.connections.details()["c1"] == {"state": "healthy", "failures": 0}


# -- the sockets ----------------------------------------------------------------


@pytest.mark.parametrize("socket", ["refund", "capture"])
def test_a_socket_is_not_supported_before_the_adapter(
    boundary: Boundary, socket: str
) -> None:
    with pytest.raises(NotSupportedError):
        run(getattr(boundary.connections, socket)("c1", PAYMENT))
    assert boundary.connections.details()["c1"] == {"state": "healthy", "failures": 0}
