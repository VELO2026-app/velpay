"""The keys of the connections: only for the profile of the instance, an
extra key explicitly and loudly (DM-327; TZ 10.4 v0.20).

A key is taken by a connection the profile names and by one with payments
started on it -- ``created``, ``pending`` or an ask open (DM-285, DM-319);
the first step of the reconciliation lets go of every other, and of one
whose last payment ended while the process ran. An extra key -- of a
connection the profile does not name, with nothing started -- is a line
``error`` at every start and ``details.secrets`` of ``/health``; a key of a
switched-off connection the profile names is none (TZ 10.10). A key
missing, of a wrong form, or the whole variable not readable takes down its
connection alone: the start goes on, ``/ready`` stays green. No value of a
key anywhere: every key here carries the marker of the tests.

Each "X is not" goes with its "Y is": the same setting, one fact changed.
"""

import asyncio
import json
import logging
import os
import uuid
from collections.abc import Iterator, Mapping
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.boundary import Connections
from app.configuration.loader import ActiveProfile, read_set, resolve
from app.connection_secrets import read
from app.database import make_engine
from app.ledger import open_ask, transition
from app.main import create_app
from app.reconcile import Reconciler
from primer_report import JsonFormatter
from tests.conftest import MARKER, TEST_ENV, client_for, make_settings, package_tariffs
from tests.fakes import AGENTS, channel, connection, profile, tariffs_of, write_set
from tests.test_reconcile import due
from tests.test_settle import make

NO_ALARM = {
    "unreadable": False,
    "extra": [],
    "unnamed": 0,
    "missing": [],
    "malformed": [],
}


def key(ident: str) -> dict[str, str]:
    """A key of the fake agent, its value marked."""
    return {"key": f"{MARKER}-{ident}"}


@pytest.fixture(autouse=True)
def no_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app's own reconciliation is not under test in the app; ``World``
    runs the step that lets keys go. The release is in the environment for
    the formatter of the log (``everything_written``)."""
    monkeypatch.setenv("PRIMER_RELEASE", TEST_ENV["PRIMER_RELEASE"])

    async def idle(self: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("app.reconcile.Reconciler.run", idle)


def secrets_lines(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str, object]]:
    return [
        (r.levelname, getattr(r, "event", ""), getattr(r, "ctx", None))
        for r in caplog.records
        if getattr(r, "event", "").startswith("secrets.")
    ]


def everything_written(caplog: pytest.LogCaptureFixture) -> str:
    """The log as the formatter writes it, every record whole."""
    formatter = JsonFormatter("velpay")
    return "\n".join(formatter.format(r) for r in caplog.records)


# -- the reading -------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["", "[not, json", "[]", '"a string"', "42", "null", "[" * 100_000, "{"],
    ids=["empty", "not json", "a list", "a string", "a number", "null", "deep", "cut"],
)
def test_a_text_not_of_an_object_is_unreadable(text: str) -> None:
    """Empty -- the variable not given at all (app.config) -- or not JSON of
    an object: no entry, ``unreadable``."""
    found = read(text)
    assert found.unreadable is True
    assert dict(found.entries) == {}


def test_an_object_is_read_entry_by_entry_of_any_form() -> None:
    """The pair: an object -- every entry kept, whatever its form, for the
    loader to judge connection by connection."""
    text = json.dumps({"c1": key("c1"), "c2": "s", "c3": [1]})
    found = read(text)
    assert found.unreadable is False
    assert dict(found.entries) == {"c1": key("c1"), "c2": "s", "c3": [1]}


# -- the start of the app ----------------------------------------------------------


def app_of(
    root: Path,
    url: str,
    values: Mapping[str, str],
) -> Iterator[TestClient]:
    """The app over a package of ``c1``, enabled and named by the profile."""
    write_set(root, {"c1": connection()}, {"p1": profile(channel())})
    settings = make_settings(
        {
            **values,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
        }
    )
    yield from client_for(create_app(settings, url, AGENTS))


def test_the_keys_of_the_profile_alone_are_no_alarm(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Y is: exactly the keys of the profile -- ``c1`` healthy, every field
    of ``details.secrets`` empty, no line of the secrets."""
    values = {**TEST_ENV, "VELPAY_CONNECTION_SECRETS": json.dumps({"c1": key("c1")})}
    with caplog.at_level(logging.INFO):
        for client in app_of(tmp_path, migrated_db, values):
            body = client.get("/health").json()
            ready = client.get("/ready").status_code
    assert body["details"]["secrets"] == NO_ALARM
    assert body["details"]["connections"] == {"c1": {"state": "healthy", "failures": 0}}
    assert ready == 200
    assert secrets_lines(caplog) == []


@pytest.mark.parametrize(
    "given",
    [None, "", "[not, json", f'["{MARKER}-list"]', "null"],
    ids=["no variable", "empty", "not json", "a list", "null"],
)
def test_secrets_not_readable_start_and_say_so(
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    given: str | None,
) -> None:
    """No variable at all, or a text that is not JSON of an object: the app
    starts and serves, ``/ready`` green; no key -- ``c1`` is ``no_secret``,
    ``missing``; ``unreadable`` in ``details.secrets`` and a line ``error``
    of each; nothing of the text anywhere."""
    values = {k: v for k, v in TEST_ENV.items() if k != "VELPAY_CONNECTION_SECRETS"}
    if given is not None:
        values["VELPAY_CONNECTION_SECRETS"] = given
    with caplog.at_level(logging.INFO):
        for client in app_of(tmp_path, migrated_db, values):
            body = client.get("/health").json()
            ready = client.get("/ready").status_code
    assert body["details"]["secrets"] == {
        "unreadable": True,
        "extra": [],
        "unnamed": 0,
        "missing": ["c1"],
        "malformed": [],
    }
    assert body["details"]["connections"] == {
        "c1": {"state": "no_secret", "failures": 0}
    }
    assert ready == 200
    assert body["status"] == "ok"
    assert secrets_lines(caplog) == [
        ("ERROR", "secrets.unreadable", {}),
        ("ERROR", "secrets.missing", {"connection": "c1"}),
    ]
    assert MARKER not in json.dumps(body)
    assert MARKER not in everything_written(caplog)


def test_an_extra_key_is_said_loudly_and_never_shown(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A key of a connection not in the package: never read -- a line
    ``error`` and ``details.secrets.unnamed`` with the number of such, its
    value nowhere; ``c1`` works, ``/ready`` green: a fault of security, not of
    payment. Changed by DM-409 (was: named by its name): what stands there for
    a name may itself be a secret."""
    given = {"c1": key("c1"), "zz": key("zz")}
    values = {**TEST_ENV, "VELPAY_CONNECTION_SECRETS": json.dumps(given)}
    with caplog.at_level(logging.INFO):
        for client in app_of(tmp_path, migrated_db, values):
            body = client.get("/health").json()
            ready = client.get("/ready").status_code
    assert body["details"]["secrets"] == {**NO_ALARM, "unnamed": 1}
    assert body["details"]["connections"] == {"c1": {"state": "healthy", "failures": 0}}
    assert ready == 200
    assert secrets_lines(caplog) == [("ERROR", "secrets.extra_unnamed", {"count": 1})]
    assert "zz" not in json.dumps(body)
    assert "zz" not in everything_written(caplog)
    assert MARKER not in json.dumps(body)
    assert MARKER not in everything_written(caplog)


@pytest.mark.parametrize(
    ("entry", "problems"),
    [
        (f"{MARKER}-s", ["(the entry): not an object of strings"]),
        (5, ["(the entry): not an object of strings"]),
        ({"key": {"in": f"{MARKER}-o"}}, ["(the entry): not an object of strings"]),
        ([f"{MARKER}-l"], ["(the entry): not an object of strings"]),
        (
            {"nokey": f"{MARKER}-n"},
            ["key: missing", "(a field not of the form): extra_forbidden"],
        ),
    ],
    ids=["a string", "a number", "an object not of strings", "a list", "schema"],
)
def test_a_key_of_a_wrong_form_takes_down_its_connection_alone(
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    entry: object,
    problems: list[str],
) -> None:
    """``c1`` of a wrong form gets no adapter -- ``no_secret``,
    ``malformed``, a line ``error`` with the path and the kind of each
    problem; ``c2`` works; nothing of the value anywhere."""
    write_set(
        tmp_path,
        {"c1": connection(), "c2": connection()},
        {"p1": profile(channel(), channel(id="qr", connection="c2"))},
    )
    given = {"c1": entry, "c2": key("c2")}
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(tmp_path),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(tmp_path),
            "VELPAY_CONNECTION_SECRETS": json.dumps(given),
        }
    )
    with caplog.at_level(logging.INFO):
        for client in client_for(create_app(settings, migrated_db, AGENTS)):
            body = client.get("/health").json()
            ready = client.get("/ready").status_code
    assert body["details"]["secrets"] == {**NO_ALARM, "malformed": ["c1"]}
    assert body["details"]["connections"] == {
        "c1": {"state": "no_secret", "failures": 0},
        "c2": {"state": "healthy", "failures": 0},
    }
    assert ready == 200
    assert secrets_lines(caplog) == [
        ("ERROR", "secrets.malformed", {"connection": "c1", "problems": problems})
    ]
    assert MARKER not in json.dumps(body)
    assert MARKER not in everything_written(caplog)


def test_the_variable_leaves_the_environment_of_the_process(
    tmp_path: Path, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read once, ``VELPAY_CONNECTION_SECRETS`` is no more in ``os.environ``:
    no child process inherits it, no dump of the environment shows it; the
    keys live in the adapters. The pair: it was there before the factory."""
    text = json.dumps({"c1": key("c1")})
    monkeypatch.setenv("VELPAY_CONNECTION_SECRETS", text)
    values = {**TEST_ENV, "VELPAY_CONNECTION_SECRETS": text}
    assert os.environ["VELPAY_CONNECTION_SECRETS"] == text
    for client in app_of(tmp_path, migrated_db, values):
        assert client.get("/health").json()["details"]["secrets"] == NO_ALARM
        assert "VELPAY_CONNECTION_SECRETS" not in os.environ
    assert not any(MARKER in value for value in os.environ.values())


# -- the keys let go by the reconciliation -----------------------------------------

PACKAGE = {
    "c0": connection(),
    "c1": connection(),
    "c3": connection(enabled=False),
}
"""``c0`` enabled and named by the profile; ``c1`` in the package, not named
-- the payments of ``tests.test_settle.make`` are its; ``c3`` named,
switched off."""


class World:
    """The start of one process: the profile, the boundary and the
    reconciliation over the database, the keys of ``given``."""

    def __init__(self, root: Path, url: str, given: Mapping[str, object]) -> None:
        write_set(
            root,
            dict(PACKAGE),
            {
                "p1": profile(
                    channel(connection="c0"), channel(id="qr", connection="c3")
                )
            },
        )
        self.active: ActiveProfile = resolve(
            read_set(root, AGENTS), "p1", given, AGENTS, tariffs=tariffs_of(root)
        )
        self.client = httpx.AsyncClient()
        self.connections = Connections(
            self.active.connections,
            self.active.adapters,
            AGENTS,
            self.client,
            finishing=self.active.finishing,
            package=self.active.package,
        )
        self.engine: AsyncEngine = make_engine(url)
        self.reconciler = Reconciler(
            self.engine, self.connections, self.active, lambda: due()
        )

    def start(self) -> None:
        """The lines of the start, as ``app.main.take_profile`` writes them."""
        self.active.secrets.log()

    def let_go(self) -> list[str]:
        return asyncio.run(self.reconciler.let_go())

    def step(self) -> None:
        asyncio.run(self.reconciler.step())

    def close(self) -> None:
        asyncio.run(self.client.aclose())
        asyncio.run(self.engine.dispose())


ALL = {"c0": key("c0"), "c1": key("c1"), "c3": key("c3")}


@pytest.fixture
def worlds(tmp_path: Path, migrated_db: str) -> Iterator[list[World]]:
    made: list[World] = []
    yield made
    for each in made:
        each.close()


def world(
    made: list[World], tmp_path: Path, url: str, given: Mapping[str, object] = ALL
) -> World:
    found = World(tmp_path / f"set{len(made)}", url, given)
    made.append(found)
    return found


def test_keys_with_nothing_started_are_let_go_at_the_first_step(
    worlds: list[World],
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No payment anywhere: ``c1`` (not named) and ``c3`` (named, switched
    off) leave the memory at the first step -- the boundary and the profile
    hold neither adapter nor key; ``c1`` is ``extra`` with a line ``error``,
    ``c3`` is no alarm (TZ 10.10). Until then both are finishing, nothing
    said."""
    w = world(worlds, tmp_path, migrated_db)
    assert w.connections.finishing() == {"c1", "c3"}
    assert w.active.secrets.details() == NO_ALARM
    with caplog.at_level(logging.INFO):
        w.start()
        assert secrets_lines(caplog) == []
        assert w.let_go() == ["c1", "c3"]
    assert w.connections.finishing() == frozenset()
    assert sorted(w.active.adapters) == ["c0"]
    assert dict(w.active.finishing) == {}
    assert w.active.secrets.details() == {**NO_ALARM, "extra": ["c1"]}
    assert secrets_lines(caplog) == [("ERROR", "secrets.extra", {"connection": "c1"})]
    assert w.connections.details() == {
        "c0": {"state": "healthy", "failures": 0},
        "c3": {"state": "disabled", "failures": 0},
    }
    assert MARKER not in everything_written(caplog)
    assert w.connections.available() == {"c0"}


def test_letting_go_again_says_nothing_new(
    worlds: list[World],
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Twin REPEAT within one process: the next step finds nothing to let go
    and writes no second line; the alarm stays."""
    w = world(worlds, tmp_path, migrated_db)
    w.let_go()
    caplog.clear()
    with caplog.at_level(logging.INFO):
        assert w.let_go() == []
        w.step()
    assert secrets_lines(caplog) == []
    assert w.active.secrets.details()["extra"] == ["c1"]


def test_a_restart_with_the_same_passport_says_it_again(
    worlds: list[World],
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Twin REPEAT across starts: the state is built again from the passport
    -- a second process with the same keys says the extra key again; while
    the key is in the passport the alarm does not go out."""
    with caplog.at_level(logging.INFO):
        for _ in range(2):
            w = world(worlds, tmp_path, migrated_db)
            w.start()
            w.step()
            assert w.active.secrets.details()["extra"] == ["c1"]
    assert secrets_lines(caplog) == [
        ("ERROR", "secrets.extra", {"connection": "c1"}),
        ("ERROR", "secrets.extra", {"connection": "c1"}),
    ]


@pytest.mark.parametrize("status", ["created", "pending"])
def test_a_key_with_a_payment_started_is_kept(
    worlds: list[World], tmp_path: Path, migrated_db: str, status: str
) -> None:
    """Y is: a payment ``created`` or ``pending`` on ``c1`` -- its key is
    kept, finishing (DM-285), no alarm; ``c3`` with nothing is let go."""
    make(migrated_db, status)
    w = world(worlds, tmp_path, migrated_db)
    assert w.let_go() == ["c3"]
    assert w.connections.finishing() == {"c1"}
    assert sorted(w.active.adapters) == ["c0", "c1"]
    assert w.active.secrets.details() == NO_ALARM


def _ask(url: str, payment_id: uuid.UUID) -> None:
    async def go() -> None:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                await open_ask(
                    conn,
                    payment_id=payment_id,
                    kind="control",
                    due_at=due() + timedelta(days=1),
                    at=due(),
                )
        finally:
            await engine.dispose()

    asyncio.run(go())


def test_a_key_with_an_ask_open_is_kept(
    worlds: list[World], tmp_path: Path, migrated_db: str
) -> None:
    """A payment at an unpaid end with an ask open (DM-319): the agent is
    still to be asked -- the key is kept. The pair: the same payment with
    no ask is let go (``test_a_key_is_let_go_when_its_last_payment_ends``)."""
    payment = make(migrated_db, "declined")
    _ask(migrated_db, payment)
    w = world(worlds, tmp_path, migrated_db)
    w.let_go()
    assert w.connections.finishing() == {"c1"}
    assert w.active.secrets.details() == NO_ALARM


def test_a_key_is_let_go_when_its_last_payment_ends(
    worlds: list[World],
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """While the process runs: ``c1`` kept for its pending payment; the
    payment ends (declined, no ask) -- the next step lets go of the key with
    no restart, ``extra`` and its line then."""
    payment = make(migrated_db, "pending")
    w = world(worlds, tmp_path, migrated_db)
    w.let_go()
    assert w.connections.finishing() == {"c1"}

    async def end() -> None:
        engine = make_engine(migrated_db)
        try:
            async with engine.begin() as conn:
                invoice = await conn.scalar(
                    text("SELECT invoice_id FROM payments WHERE id = :id"),
                    {"id": payment},
                )
                await transition(
                    conn, "payment", payment, invoice, "pending", "declined", due()
                )
        finally:
            await engine.dispose()

    asyncio.run(end())
    with caplog.at_level(logging.INFO):
        assert w.let_go() == ["c1"]
    assert w.connections.finishing() == frozenset()
    assert w.active.secrets.details()["extra"] == ["c1"]
    assert secrets_lines(caplog) == [("ERROR", "secrets.extra", {"connection": "c1"})]


def test_a_switched_off_connection_of_the_profile_is_never_extra(
    worlds: list[World],
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``c3`` named by the profile, switched off, its key given, nothing
    started: no adapter after the first step, no alarm, no line -- the key
    stays in the passport for when it is switched on (TZ 10.10). The pair:
    ``c1``, not named, is extra in the same step."""
    w = world(worlds, tmp_path, migrated_db, {"c0": key("c0"), "c3": key("c3")})
    with caplog.at_level(logging.INFO):
        w.start()
        assert w.let_go() == ["c3"]
    assert "c3" not in w.active.adapters
    assert w.active.secrets.details() == NO_ALARM
    assert secrets_lines(caplog) == []


def test_until_the_database_answers_the_keys_stay(
    worlds: list[World], tmp_path: Path, unreachable_url: str
) -> None:
    """The database down at the start: nothing is guessed -- the step fails
    and is tried again, the finishing keys stay, no alarm yet."""
    w = world(worlds, tmp_path, unreachable_url)
    w.step()
    assert w.connections.finishing() == {"c1", "c3"}
    assert w.active.secrets.details() == NO_ALARM
