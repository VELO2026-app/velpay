"""A connection switched off finishes the payments started on it (DM-285).

The switch (``enabled: false``, or a connection no longer named by the
profile: TZ 10.10) stops new payments; the started ones are finished while
the connection's secrets are given: its callbacks are taken and settled, the
reconciliation asks its payments, its health is not kept and changes nothing
offered. A connection with no adapter -- secrets taken away, or gone from the
package -- finishes nothing: its started payments are ``stranded``, counted
in ``/health`` and logged.

Changed by DM-332: started is ``created`` or ``pending``, or an ask open (a
payment at an unpaid end velpay must still ask its agent of); ``/health``
tells the age of the oldest (``stranded_oldest_s``); none of them is closed
by a term -- the first step of a process that has the adapter again asks
them. Changed by DM-334: the rest of a finishing connection lives in the
memory of the process -- one call at the first step after each start, a
known limit, measured here with two reconcilers, one after the other.

Each "X is not" goes with its "Y is": the same setting, one fact changed.
"""

import asyncio
import logging
import uuid
from collections.abc import Collection, Coroutine, Iterator, Mapping
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Protocol

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from app import reconcile
from app.agents.boundary import ConnectionFailedError, Connections, Stranded
from app.agents.interface import CallbackRefused, OrderOdd, PageAction, RawRequest
from app.configuration.loader import read_set, resolve
from app.database import make_engine
from app.reconcile import STRANDED_LOG_S, Reconciler
from app.state import PageState
from tests.conftest import MARKER, query_scalar
from tests.fakes import (
    AGENTS,
    channel,
    connection,
    profile,
    script,
    tariffs_of,
    write_set,
)
from tests.test_boundary import REQUEST
from tests.test_callback import REPLY, attempt, call, facts, verified
from tests.test_invoice_page import CARD, token
from tests.test_payment_page import pay
from tests.test_profile import app_on
from tests.test_reconcile import approved, due
from tests.test_settle import LATER, apply, make

CARD2 = {**CARD, "id": "card2", "connection": "c2"}
ACTION = PageAction(kind="external", url="https://pay.fake-agent.example/p")


def secrets(*idents: str) -> dict[str, object]:
    return {ident: {"key": f"{MARKER}-{ident}"} for ident in idents}


@pytest.fixture(autouse=True)
def no_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app's own reconciliation is not under test in the app: it would
    ask the agent while a test plans the calls. ``World`` runs its steps."""

    async def idle(self: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("app.reconcile.Reconciler.run", idle)


def paid_on_c1(root: Path, url: str) -> uuid.UUID:
    """An attempt started on ``c1`` while it is enabled: ``pending``."""
    with app_on(url, root, [CARD], {"c1": connection()}) as client:
        return attempt(client)


def switched_off(url: str, root: Path, without: Collection[str] = ()) -> TestClient:
    """The instance again, ``c1`` switched off, ``c2`` enabled."""
    return app_on(
        url,
        root,
        [CARD, CARD2],
        {"c1": connection(enabled=False), "c2": connection()},
        without=without,
    )


# -- the start ----------------------------------------------------------------


def _package(root: Path) -> Path:
    return write_set(
        root,
        {
            "c1": connection(),
            "c2": connection(enabled=False),
            "c3": connection(),
        },
        {
            "p1": profile(channel(), channel(id="qr", connection="c2")),
            "p2": profile(channel(connection="c3")),
        },
    )


def test_a_switched_off_connection_with_its_secrets_is_finishing(
    tmp_path: Path,
) -> None:
    """Y is: ``c2`` off with its entry, ``c3`` of another profile with its
    entry -- each an adapter, finishing; ``c1`` offered. X is not:
    ``tests/test_configuration.py`` -- off without an entry, no adapter."""
    active = resolve(
        read_set(_package(tmp_path), AGENTS),
        "p1",
        secrets("c1", "c2", "c3"),
        AGENTS,
        tariffs=tariffs_of(tmp_path),
    )
    assert sorted(active.adapters) == ["c1", "c2", "c3"]
    assert sorted(active.finishing) == ["c2", "c3"]
    assert sorted(active.connections) == ["c1", "c2"]
    assert active.package == {"c1", "c2", "c3"}


def test_a_finishing_connection_without_its_secrets_needs_none(
    tmp_path: Path,
) -> None:
    active = resolve(
        read_set(_package(tmp_path), AGENTS),
        "p1",
        secrets("c1"),
        AGENTS,
        tariffs=tariffs_of(tmp_path),
    )
    assert sorted(active.adapters) == ["c1"]
    assert dict(active.finishing) == {}


@pytest.mark.parametrize("ident", ["c2", "c3"])
def test_secrets_of_a_wrong_form_are_malformed_for_any_connection(
    tmp_path: Path, ident: str
) -> None:
    """Off or not named by the profile, an entry given is checked as an
    enabled one's: never an adapter with half a secret. Changed by DM-327
    (was: a refused start): ``malformed``, the start goes on. Changed by
    DM-409: a field not of the form is not named."""
    given = {**secrets("c1", "c2", "c3"), ident: {"nokey": MARKER}}
    active = resolve(
        read_set(_package(tmp_path), AGENTS),
        "p1",
        given,
        AGENTS,
        tariffs=tariffs_of(tmp_path),
    )
    assert ident not in active.adapters
    assert active.secrets.malformed == {
        ident: ["key: missing", "(a field not of the form): extra_forbidden"]
    }
    assert MARKER not in str(active.secrets)


# -- the boundary ---------------------------------------------------------------


class Boundary:
    """``Connections`` of ``c1`` (offered unless ``off``, failures 1) and
    ``c2`` (off, failures 1), both with their secrets; ``changes`` counts the
    calls of ``on_change``."""

    def __init__(self, root: Path, off: bool = False) -> None:
        write_set(
            root,
            {
                "c1": connection(enabled=not off, failures=1),
                "c2": connection(enabled=False, failures=1),
            },
            {"p1": profile(channel(), channel(id="qr", connection="c2"))},
        )
        active = resolve(
            read_set(root, AGENTS),
            "p1",
            secrets("c1", "c2"),
            AGENTS,
            tariffs=tariffs_of(root),
        )
        self.changes = 0
        self.client = httpx.AsyncClient()
        self.connections = Connections(
            active.connections,
            active.adapters,
            AGENTS,
            self.client,
            finishing=active.finishing,
            package=active.package,
            on_change=self.changed,
        )

    def changed(self) -> None:
        self.changes += 1

    def run[T](self, awaitable: Coroutine[object, object, T]) -> T:
        return asyncio.run(awaitable)


@pytest.fixture
def boundary(tmp_path: Path) -> Iterator[Boundary]:
    made = Boundary(tmp_path / "set")
    yield made
    asyncio.run(made.client.aclose())


PAYMENT = uuid.UUID("00000000-0000-4000-8000-000000000001")


def test_a_finishing_connection_is_never_available(boundary: Boundary) -> None:
    assert boundary.connections.available() == {"c1"}
    assert boundary.connections.finishing() == {"c2"}


def test_a_finishing_connection_s_hosts_are_no_page_s(tmp_path: Path) -> None:
    """X is not: both off -- no host for a page. Y is: ``c1`` on -- its
    agent's."""
    off = Boundary(tmp_path / "off", off=True)
    on = Boundary(tmp_path / "on")
    try:
        assert off.connections.hosts() == frozenset()
        assert on.connections.hosts() == {
            "pay.fake-agent.example",
            "qr.fake-agent.example",
        }
    finally:
        asyncio.run(off.client.aclose())
        asyncio.run(on.client.aclose())


def test_a_finishing_connection_creates_no_payment(boundary: Boundary) -> None:
    """X is not: ``c2`` -- refused before its adapter (the strict fake has no
    call planned). Y is: ``c1`` -- the action."""
    with pytest.raises(ConnectionFailedError):
        boundary.run(boundary.connections.create_payment("c2", REQUEST))
    script("c1").expect("create_payment", given=REQUEST, returns=ACTION)
    assert boundary.run(boundary.connections.create_payment("c1", REQUEST)) == ACTION


def test_a_finishing_connection_answers_its_status(boundary: Boundary) -> None:
    verdict = approved(PAYMENT)
    script("c2").expect("status", given=PAYMENT, returns=verdict)
    assert boundary.run(boundary.connections.status("c2", PAYMENT)) == verdict


def test_the_health_of_a_finishing_connection_is_not_kept(
    boundary: Boundary, caplog: pytest.LogCaptureFixture
) -> None:
    """X is not: ``c2`` fails three times with ``failures: 1`` -- logged
    each time, counted never, no ``on_change``, never probed. Y is: ``c1``
    fails once -- down, one ``on_change``."""
    for _ in range(3):
        script("c2").expect("status", raises=RuntimeError("down"))
    with caplog.at_level(logging.WARNING, logger="app.agents.boundary"):
        for _ in range(3):
            with pytest.raises(ConnectionFailedError):
                boundary.run(boundary.connections.status("c2", PAYMENT))
    errors = [
        r.ctx["connection"]  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == "connection.error"
    ]
    assert errors == ["c2", "c2", "c2"]
    assert boundary.changes == 0
    assert boundary.connections.details() == {
        "c1": {"state": "healthy", "failures": 0},
        "c2": {"state": "disabled", "failures": 0},
    }
    boundary.run(boundary.connections.probe_due())  # nothing planned
    script("c1").expect("status", raises=RuntimeError("down"))
    with pytest.raises(ConnectionFailedError):
        boundary.run(boundary.connections.status("c1", PAYMENT))
    assert boundary.changes == 1
    assert boundary.connections.available() == frozenset()


def test_a_refusal_of_form_of_a_finishing_connection_is_not_counted(
    boundary: Boundary,
) -> None:
    """X is not: ``c2``'s callback not of the form -- no error counted. Y is:
    ``c1``'s probe not of the form -- one error, and down (``failures: 1``).
    Changed by DM-314: a callback not of the form counts for no connection
    (``tests/test_health_rule.py``) -- the pair is the probe's."""
    raw = RawRequest(headers={}, body=b"{}")
    script("c2").expect("parse_callback", returns=CallbackRefused(reason="form"))
    refused = boundary.run(boundary.connections.parse_callback("c2", raw))
    assert refused == CallbackRefused(reason="form")
    script("c1").expect("probe", raises=RuntimeError("not of the form"))
    assert boundary.run(boundary.connections.odd_is_the_order("c1")) is False
    assert boundary.connections.details() == {
        "c1": {"state": "unhealthy", "failures": 1},
        "c2": {"state": "disabled", "failures": 0},
    }
    assert boundary.changes == 1


# -- the callback ---------------------------------------------------------------


def test_a_callback_of_a_switched_off_connection_is_settled(
    tmp_path: Path, migrated_db: str
) -> None:
    """Paid, switched off, the callback ``approved``: ``invoice.paid`` and
    the adapter's reply. A second time -- taken, nothing written (REPEAT)."""
    root = tmp_path / "set"
    ident = paid_on_c1(root, migrated_db)
    with switched_off(migrated_db, root) as client:
        for _ in range(2):
            verdict = verified(ident)
            script("c1").expect("parse_callback", returns=verdict).expect(
                "callback_reply", given=verdict, returns=REPLY
            )
            assert call(client, "c1") == (200, b"accept")
    assert facts(migrated_db) == ["invoice.paid"]
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "approved"


def test_a_callback_of_a_connection_with_no_adapter_is_not_taken(
    tmp_path: Path, migrated_db: str
) -> None:
    """The pair of the one above: ``c1``'s secrets taken away -- 503, no
    adapter called, nothing written."""
    root = tmp_path / "set"
    paid_on_c1(root, migrated_db)
    with switched_off(migrated_db, root, without=["c1"]) as client:
        assert call(client, "c1") == (503, b"")
    assert facts(migrated_db) == []
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "pending"


def test_a_callback_without_its_signature_is_not_taken_when_switched_off(
    tmp_path: Path, migrated_db: str
) -> None:
    root = tmp_path / "set"
    paid_on_c1(root, migrated_db)
    with switched_off(migrated_db, root) as client:
        script("c1").expect(
            "parse_callback", returns=CallbackRefused(reason="unconfirmed")
        )
        assert call(client, "c1") == (503, b"")
    assert facts(migrated_db) == []


def test_a_callback_of_a_connection_the_profile_no_longer_names_is_settled(
    tmp_path: Path, migrated_db: str
) -> None:
    """``c1`` left out of the profile, its secrets kept: settled."""
    root = tmp_path / "set"
    ident = paid_on_c1(root, migrated_db)
    with app_on(
        migrated_db, root, [CARD2], {"c1": connection(), "c2": connection()}
    ) as client:
        verdict = verified(ident)
        script("c1").expect("parse_callback", returns=verdict).expect(
            "callback_reply", given=verdict, returns=REPLY
        )
        assert call(client, "c1") == (200, b"accept")
    assert facts(migrated_db) == ["invoice.paid"]


# -- new payments -----------------------------------------------------------------


def test_a_switched_off_connection_takes_no_new_payment(
    tmp_path: Path, migrated_db: str
) -> None:
    """X is not: ``card`` of ``c1`` off -- ``no_method``, no call of its
    adapter. Y is: ``card2`` of ``c2`` -- an attempt."""
    with switched_off(migrated_db, tmp_path / "set") as client:
        assert pay(client, token(), "card") == (422, {"code": "no_method"})
        script("c2").expect("create_payment", returns=ACTION)
        status, _ = pay(client, token(), "card2")
        assert status == 200
    assert query_scalar(migrated_db, "SELECT connection FROM payments") == "c2"


def test_only_a_switched_off_connection_is_no_method_for_the_invoice(
    tmp_path: Path, migrated_db: str
) -> None:
    with app_on(
        migrated_db, tmp_path / "set", [CARD], {"c1": connection(enabled=False)}
    ) as client:
        response = client.post("/v1/page/invoice", json={"token": token()})
        assert (response.status_code, response.json()) == (
            422,
            {"code": "no_method"},
        )


# -- the health in the app ----------------------------------------------------------


def _stranded_in_health(client: TestClient) -> object:
    """``/health.details.connections`` once the first step has counted."""
    portal = client.portal
    assert portal is not None
    page = client.app.app.state.page  # type: ignore[attr-defined]
    assert isinstance(page, PageState)
    reconciler = Reconciler(page.engine, page.connections, page.active, page.clock)
    portal.call(reconciler.step)
    return client.get("/health").json()["details"]["connections"]


def test_health_tells_payments_stranded_on_a_connection_still_in_the_package(
    tmp_path: Path, migrated_db: str
) -> None:
    """``c1`` out of the profile, in the package, no secrets: ``disabled``.
    Changed by DM-332: the age of the oldest is told -- started at ``NOW``
    of the app's clock, 0 s."""
    root = tmp_path / "set"
    paid_on_c1(root, migrated_db)
    with app_on(
        migrated_db,
        root,
        [CARD2],
        {"c1": connection(), "c2": connection()},
        without=["c1"],
    ) as client:
        assert client.get("/health").json()["details"]["connections"] == {
            "c2": {"state": "healthy", "failures": 0}
        }
        assert _stranded_in_health(client) == {
            "c1": {
                "state": "disabled",
                "failures": 0,
                "stranded": 1,
                "stranded_oldest_s": 0,
            },
            "c2": {"state": "healthy", "failures": 0},
        }


def test_health_tells_payments_stranded_on_a_connection_gone_from_the_package(
    tmp_path: Path, migrated_db: str
) -> None:
    """Changed by DM-332: the age of the oldest, 0 s, as above."""
    root = tmp_path / "set"
    paid_on_c1(root, migrated_db)
    with app_on(migrated_db, root, [CARD2], {"c2": connection()}) as client:
        assert _stranded_in_health(client) == {
            "c1": {
                "state": "absent",
                "failures": 0,
                "stranded": 1,
                "stranded_oldest_s": 0,
            },
            "c2": {"state": "healthy", "failures": 0},
        }


# -- the reconciliation -----------------------------------------------------------


class World:
    """A reconciler over ``connections`` with the secrets of ``given``; the
    profile names ``named``; ``c1``'s payment of ``tests.test_settle``."""

    def __init__(
        self,
        root: Path,
        url: str,
        connections: Mapping[str, dict[str, object]],
        given: Collection[str],
        named: Collection[str] = ("c2",),
    ) -> None:
        channels = [channel(id=f"ch-{ident}", connection=ident) for ident in named]
        write_set(root, dict(connections), {"p1": profile(*channels)})
        self.active = resolve(
            read_set(root, AGENTS),
            "p1",
            secrets(*given),
            AGENTS,
            tariffs=tariffs_of(root),
        )
        self.client = httpx.AsyncClient()
        self.changes = 0
        self.connections = Connections(
            self.active.connections,
            self.active.adapters,
            AGENTS,
            self.client,
            finishing=self.active.finishing,
            package=self.active.package,
            on_change=self.changed,
        )
        self.engine: AsyncEngine = make_engine(url)
        self.at = due()
        self.reconciler = Reconciler(
            self.engine, self.connections, self.active, lambda: self.at
        )

    def changed(self) -> None:
        self.changes += 1

    def step(self, at: timedelta = timedelta()) -> None:
        """One step of the one reconciler, at ``due() + at``."""
        self.at = due() + at
        asyncio.run(self.reconciler.step())

    def stranded(self) -> dict[str, Stranded]:
        """What the next step counts as stranded (and logs, if due)."""
        return asyncio.run(self.reconciler.stranded())

    def close(self) -> None:
        asyncio.run(self.client.aclose())
        asyncio.run(self.engine.dispose())


class Worlds(Protocol):
    def __call__(
        self,
        connections: Mapping[str, dict[str, object]],
        given: Collection[str],
        named: Collection[str] = ("c2",),
    ) -> World: ...


@pytest.fixture
def worlds(tmp_path: Path, migrated_db: str) -> Iterator[Worlds]:
    made: list[World] = []

    def world(
        connections: Mapping[str, dict[str, object]],
        given: Collection[str],
        named: Collection[str] = ("c2",),
    ) -> World:
        found = World(
            tmp_path / f"set{len(made)}", migrated_db, connections, given, named
        )
        made.append(found)
        return found

    yield world
    for each in made:
        each.close()


OFF = {"c1": connection(enabled=False, failures=1), "c2": connection()}


def test_the_reconciliation_finishes_a_pending_payment_of_a_switched_off_one(
    worlds: Worlds, migrated_db: str
) -> None:
    """Y is: ``c1`` off with its secrets -- asked, ``approved``, paid."""
    ident = make(migrated_db)
    world = worlds(OFF, ["c1", "c2"], ["c1", "c2"])
    script("c1").expect("status", given=ident, returns=approved(ident))
    world.step()
    assert world.stranded() == {}
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "approved"
    assert facts(migrated_db) == ["invoice.paid"]
    assert world.changes == 0


def test_the_reconciliation_cannot_finish_without_an_adapter(
    worlds: Worlds, migrated_db: str
) -> None:
    """X is not: ``c1`` off, its secrets taken away -- not asked (nothing
    planned), stranded, ``/health`` tells it. Changed by DM-332: with the
    age of the oldest -- created at ``AT``, the step at ``due()``: 61 s."""
    make(migrated_db)
    world = worlds(OFF, ["c2"], ["c1", "c2"])
    world.step()
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "pending"
    assert world.connections.details() == {
        "c1": {
            "state": "disabled",
            "failures": 0,
            "stranded": 1,
            "stranded_oldest_s": 61,
        },
        "c2": {"state": "healthy", "failures": 0},
    }


def test_a_connection_the_profile_no_longer_names_is_finished(
    worlds: Worlds, migrated_db: str
) -> None:
    ident = make(migrated_db)
    world = worlds({"c1": connection(), "c2": connection()}, ["c1", "c2"])
    script("c1").expect("status", given=ident, returns=approved(ident))
    world.step()
    assert facts(migrated_db) == ["invoice.paid"]
    assert world.connections.details() == {
        "c1": {"state": "disabled", "failures": 0},
        "c2": {"state": "healthy", "failures": 0},
    }


def test_a_connection_gone_from_the_package_is_absent_and_stranded(
    worlds: Worlds, migrated_db: str
) -> None:
    """Changed by DM-332: with the age of the oldest, 61 s."""
    make(migrated_db)
    world = worlds({"c2": connection()}, ["c2"])
    world.step()
    assert world.connections.details() == {
        "c1": {
            "state": "absent",
            "failures": 0,
            "stranded": 1,
            "stranded_oldest_s": 61,
        },
        "c2": {"state": "healthy", "failures": 0},
    }


def test_nothing_stranded_tells_nothing(
    worlds: Worlds, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """EMPTINESS: off, no secrets, no payment started -- no ``stranded``, no
    log."""
    world = worlds(OFF, ["c2"], ["c1", "c2"])
    with caplog.at_level(logging.ERROR, logger="app.reconcile"):
        world.step()
    assert world.connections.details() == {
        "c1": {"state": "disabled", "failures": 0},
        "c2": {"state": "healthy", "failures": 0},
    }
    assert [r for r in caplog.records if getattr(r, "event", "")] == []


def test_a_failing_finishing_connection_is_asked_again(
    worlds: Worlds, migrated_db: str
) -> None:
    """``c1`` off with ``failures: 1`` fails a step: no health is kept, a
    step after its ``health.retry_s`` asks it again and finishes the
    payment. Changed by DM-290: the step 30 s later is within the rest of
    the connection (``retry_s`` 60), so it asks nothing of ``c1``
    (``tests/test_reconcile_down.py`` has the rest itself)."""
    ident = make(migrated_db)
    world = worlds(OFF, ["c1", "c2"], ["c1", "c2"])
    plan = script("c1")
    plan.expect("status", given=ident, raises=RuntimeError("down"))
    world.step()
    world.step(timedelta(seconds=30))
    plan.expect("status", given=ident, returns=approved(ident))
    world.step(timedelta(seconds=60))
    assert facts(migrated_db) == ["invoice.paid"]
    assert world.changes == 0


def test_an_odd_order_of_a_finishing_connection_past_its_term_is_counted(
    worlds: Worlds, migrated_db: str
) -> None:
    """Y is: the probe in form -- the order past its term is ``odd`` in
    ``/health``. Changed by DM-314: it ended (DM-282); an odd answer closes
    no payment -- it stays ``pending`` and is asked on."""
    ident = make(migrated_db)
    world = worlds(OFF, ["c1", "c2"], ["c1", "c2"])
    script("c1").expect("status", given=ident, returns=OrderOdd(payment_id=ident))
    script("c1").expect("probe", returns=None)
    world.step(timedelta(days=1))
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "pending"
    assert world.connections.details()["c1"] == {
        "state": "disabled",
        "failures": 0,
        "odd": 1,
    }


def test_an_odd_order_of_a_finishing_connection_waits_for_a_probe_in_form(
    worlds: Worlds, migrated_db: str
) -> None:
    """X is not: the probe not in form -- nothing ends, nothing counted."""
    ident = make(migrated_db)
    world = worlds(OFF, ["c1", "c2"], ["c1", "c2"])
    script("c1").expect("status", given=ident, returns=OrderOdd(payment_id=ident))
    script("c1").expect("probe", raises=RuntimeError("not of the form"))
    world.step(timedelta(days=1))
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "pending"
    assert world.connections.details()["c1"] == {"state": "disabled", "failures": 0}
    assert world.changes == 0


def test_stranded_payments_are_logged_once_an_hour(
    worlds: Worlds,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first step logs; the next within ``STRANDED_LOG_S`` does not; the
    one after it does again. Changed by DM-332: the line tells the age of
    the oldest by the clock of the reconciliation (61 s at ``due()``)."""
    assert STRANDED_LOG_S == 3600
    moment = [1000.0]  # whole seconds: the edge of the hour exact in floats
    monkeypatch.setattr(reconcile, "time", SimpleNamespace(monotonic=lambda: moment[0]))
    make(migrated_db)
    world = worlds(OFF, ["c2"], ["c1", "c2"])
    with caplog.at_level(logging.ERROR, logger="app.reconcile"):
        world.step()
        moment[0] += STRANDED_LOG_S - 1
        world.step()
        moment[0] += 1
        world.step()
    found = [
        (r.levelno, r.ctx)  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == "reconcile.stranded"
    ]
    assert found == [
        (logging.ERROR, {"connection": "c1", "payments": 1, "oldest_s": 61}),
        (logging.ERROR, {"connection": "c1", "payments": 1, "oldest_s": 61}),
    ]


# -- stranded: what is in, no term, the adapter back (DM-332) -----------------------


def open_asks(url: str) -> object:
    return query_scalar(url, "SELECT count(*) FROM payment_asks WHERE ended_at IS NULL")


def _stranded_of(world: World) -> object:
    entry = world.connections.details()["c1"]
    assert isinstance(entry, dict)
    return {k: v for k, v in entry.items() if k.startswith("stranded")}


def test_a_stranded_payment_past_every_term_is_not_closed(
    worlds: Worlds, migrated_db: str
) -> None:
    """No adapter for ``c1``: 1100 days on -- past the attempt's term (900 s)
    and the invoice's ``exp`` (three years from ``IAT``). The invoice
    expires, the payment stays ``pending`` and stranded, its age told:
    61 s + 1100 days. No call of ``c1`` (the strict fake: none planned)."""
    make(migrated_db)
    world = worlds(OFF, ["c2"], ["c1", "c2"])
    later = timedelta(days=1100)
    world.step(later)
    assert query_scalar(migrated_db, "SELECT status FROM invoices") == "expired"
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "pending"
    assert _stranded_of(world) == {
        "stranded": 1,
        "stranded_oldest_s": 61 + int(later.total_seconds()),
    }
    world.step(later + timedelta(seconds=30))
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "pending"


def test_an_unpaid_end_with_an_ask_open_without_an_adapter_is_stranded(
    worlds: Worlds, migrated_db: str
) -> None:
    """The dispatcher's test of DM-332: ``declined``, its ``control`` ask
    open, no key of ``c1`` -- stranded: the agent must still be asked."""
    ident = make(migrated_db)
    assert apply(migrated_db, ident, verified(ident, "declined")) == "applied"
    assert open_asks(migrated_db) == 1
    world = worlds(OFF, ["c2"], ["c1", "c2"])
    world.step()
    assert _stranded_of(world) == {"stranded": 1, "stranded_oldest_s": 61}


def test_a_paid_end_without_an_adapter_is_not_stranded(
    worlds: Worlds, migrated_db: str
) -> None:
    """Y is not: ``approved`` -- every ask of it ended, nothing to ask."""
    ident = make(migrated_db)
    assert apply(migrated_db, ident, verified(ident)) == "applied"
    world = worlds(OFF, ["c2"], ["c1", "c2"])
    world.step()
    assert _stranded_of(world) == {}


def test_a_declined_payment_with_its_asks_ended_is_not_stranded(
    worlds: Worlds, migrated_db: str
) -> None:
    """Y is not: ``declined`` and its ask ended by the agent's ``declined``
    asked after the ask was opened (at ``LATER``) -- nothing open, nothing
    to ask."""
    ident = make(migrated_db)
    assert apply(migrated_db, ident, verified(ident, "declined")) == "applied"
    ended = apply(
        migrated_db,
        ident,
        verified(ident, "declined"),
        at=LATER + timedelta(minutes=2),
        asked_at=LATER + timedelta(minutes=1),
    )
    assert ended == "kept"
    assert open_asks(migrated_db) == 0
    world = worlds(OFF, ["c2"], ["c1", "c2"])
    world.step()
    assert _stranded_of(world) == {}


BACK = {
    "finishing": (OFF, ["c1", "c2"]),
    "offered": ({"c1": connection(), "c2": connection()}, ["c1", "c2"]),
}
"""The start that gives ``c1`` its adapter again: switched off with its key
(finishing), or enabled and named (offered)."""


@pytest.mark.parametrize("back", sorted(BACK))
def test_the_first_step_with_the_adapter_back_finishes_a_stranded_payment(
    worlds: Worlds, migrated_db: str, back: str
) -> None:
    """A process without the key of ``c1``: stranded. The next process has
    it: its first step asks the agent -- ``approved``, paid, nothing
    stranded."""
    ident = make(migrated_db)
    before = worlds(OFF, ["c2"], ["c1", "c2"])
    before.step()
    assert _stranded_of(before) == {"stranded": 1, "stranded_oldest_s": 61}
    connections, given = BACK[back]
    after = worlds(connections, given, ["c1", "c2"])
    script("c1").expect("status", given=ident, returns=approved(ident))
    after.step(timedelta(seconds=30))
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "approved"
    assert facts(migrated_db) == ["invoice.paid"]
    assert _stranded_of(after) == {}


@pytest.mark.parametrize("back", sorted(BACK))
def test_the_first_step_with_the_adapter_back_asks_an_ask_left_open(
    worlds: Worlds, migrated_db: str, back: str
) -> None:
    """``declined`` with its ``control`` ask open, stranded; the next
    process has the key: its first step asks the ask (the agent: still
    ``declined``) -- the ask ends, nothing stranded."""
    ident = make(migrated_db)
    assert apply(migrated_db, ident, verified(ident, "declined")) == "applied"
    before = worlds(OFF, ["c2"], ["c1", "c2"])
    before.step()
    assert _stranded_of(before) == {"stranded": 1, "stranded_oldest_s": 61}
    connections, given = BACK[back]
    after = worlds(connections, given, ["c1", "c2"])
    plan = script("c1")
    plan.expect("status", given=ident, returns=verified(ident, "declined"))
    after.step(timedelta(hours=1))
    assert plan.taken == [("status", ident)]
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "declined"
    assert open_asks(migrated_db) == 0
    assert _stranded_of(after) == {}


# -- the rest of a finishing connection and a restart (DM-334) -----------------------


def test_the_rest_does_not_outlive_the_process(
    worlds: Worlds, migrated_db: str
) -> None:
    """A known limit: ``c1`` off with its key, its agent down
    (``retry_s`` 60). The first process: one call at ``due()``, none at
    + 30 s. A second process at + 30 s -- within the first's rest: one call
    again (the rest was in the memory of the first), none at + 89 s, the
    payment finished at + 90 s."""
    ident = make(migrated_db)
    plan = script("c1")
    first = worlds(OFF, ["c1", "c2"], ["c1", "c2"])
    plan.expect("status", given=ident, raises=RuntimeError("down"))
    first.step()
    first.step(timedelta(seconds=30))
    assert plan.taken == [("status", ident)]
    second = worlds(OFF, ["c1", "c2"], ["c1", "c2"])
    plan.expect("status", given=ident, raises=RuntimeError("down"))
    second.step(timedelta(seconds=30))
    assert len(plan.taken) == 2
    second.step(timedelta(seconds=89))
    assert len(plan.taken) == 2
    plan.expect("status", given=ident, returns=approved(ident))
    second.step(timedelta(seconds=90))
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "approved"
