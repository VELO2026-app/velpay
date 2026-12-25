"""``/health`` and ``/ready`` in every state of the database."""

import asyncio
import logging
import time

import pytest
from alembic import command
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import event

from app.config import Settings
from app.database import make_engine, read_revision, script_head
from app.main import MAX_UPLOAD_MB, create_app
from primer_report import Health
from tests.conftest import (
    BRAND_DETAILS,
    COMMIT,
    CONFIG_DETAILS,
    MARKER,
    PROTOCOL_CHECK_TIMEOUT_S,
    RELEASE,
    TEST_ENV,
    alembic_config,
    client_for,
    execute,
    query_scalar,
    report_app,
)

# Protocol 9.1, written out here and not taken from the model: a field the
# model loses or gains must fail this list, not follow it.
FIELDS_11 = {
    "service",
    "release",
    "commit",
    "alembic_head",
    "uptime_s",
    "status",
    "checks",
    "seams",
    "limits",
    "edition",
    "modules",
}
DETAILS = "details"
WARNINGS = "warnings"

# state -> (status, checks, alembic_head is the head)
EXPECTED = {
    "client_at_head": ("ok", {"db": "ok", "schema": "ok"}, True),
    "client_not_migrated": ("degraded", {"db": "error", "schema": "error"}, False),
    "client_db_down": ("degraded", {"db": "error", "schema": "error"}, False),
}


@pytest.mark.parametrize("state", sorted(EXPECTED))
def test_health_has_the_eleven_fields_of_protocol_9_1(
    state: str, request: pytest.FixtureRequest
) -> None:
    """The eleven fields of protocol 9.1 and, given, ``details`` -- an object.

    Changed by DM-66 (protocol 9.1/9.4 v1.7: the optional ``details``, ``ctx``;
    9.5: a revision that is not read is ``db: error``): the blank's
    ``details`` is checked apart from the eleven fields, and a clean database
    is ``db: error``, no longer ``db: ok``.

    velpay (DM-254): the service is named by its repository, ``velpay``;
    ``seams.provides`` are its three seams by name (contract for products
    1.2) and ``requires_satisfied`` is true -- ``Settings`` does not start
    without both seams from the product; one edition, ``core``, no modules.

    Changed by DM-255: ``details`` carries ``config`` -- the profile's label
    and the fingerprint of the configuration taken at the start.

    Changed by DM-258: ``details`` carries ``connections`` -- each connection's
    state; the configuration of these tests has none.

    Changed by DM-261: ``details`` carries ``brand`` -- what was taken of the
    Brand of the page; the tests' Brand (tests/fixtures/payments) has its own
    skin, a logo and two languages.

    Changed by DM-327: ``details`` carries ``secrets`` -- what was found in
    the secrets of the connections; the tests' ``conn-1`` is of no
    connection of their package (it has none): an extra key, named, never
    its value.

    Changed by DM-330: ``details`` carries ``tariffs`` -- what was found in
    the tariffs of the channels; the tests' profile has no channel and the
    tariffs are ``{}``: nothing to say.

    Changed by DM-339 (protocol 1.19): the optional ``warnings`` -- the
    tests' extra key ``conn-1`` is a line for the administrator, in every
    state of the database: it changes neither ``status`` nor ``checks``.
    """
    client: TestClient = request.getfixturevalue(state)
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert set(body) - {DETAILS, WARNINGS} == FIELDS_11
    assert body[WARNINGS] == [
        "Entries of no connection in the connection secrets: 1. They are ignored."
        " Remove them from VELPAY_CONNECTION_SECRETS in the passport."
    ]
    assert isinstance(body[DETAILS], dict)
    assert body[DETAILS] == {
        "script_head": script_head(),
        "config": CONFIG_DETAILS,
        "brand": BRAND_DETAILS,
        "connections": {},
        "secrets": {
            "unreadable": False,
            "extra": [],
            "unnamed": 1,  # DM-409: a key of no connection is counted
            "missing": [],
            "malformed": [],
        },
        "tariffs": {
            "unreadable": False,
            "extra": [],
            "unnamed": 0,
            "missing": [],
            "malformed": [],
        },
        "ancestors": {"malformed": False, "origins": []},  # DM-404
        "max_body_bytes": 65536,  # DM-316: the bound velpay holds
    }
    Health.model_validate(body)

    status, checks, at_head = EXPECTED[state]
    assert body["status"] == status
    assert body["checks"] == checks
    assert body["alembic_head"] == (script_head() if at_head else None)
    assert body["service"] == "velpay"
    assert body["release"] == RELEASE
    assert body["commit"] == COMMIT
    assert type(body["uptime_s"]) is int
    assert body["uptime_s"] >= 0
    assert body["seams"] == {
        "provides": ["VELPAY_URL", "VELPAY_INVOICE_KEY", "VELPAY_API_KEY"],
        "requires_satisfied": True,
    }
    assert body["limits"] == {"max_upload_mb": MAX_UPLOAD_MB}
    assert body["edition"] == "core"
    assert body["modules"] == []


@pytest.mark.parametrize(
    ("state", "code", "failing"),
    [
        ("client_at_head", 200, []),
        ("client_not_migrated", 503, ["db", "schema"]),
        ("client_db_down", 503, ["db", "schema"]),
    ],
)
def test_ready_only_at_head(
    state: str, code: int, failing: list[str], request: pytest.FixtureRequest
) -> None:
    """Changed by DM-66 (protocol 9.1/9.4 v1.7: the optional ``details``,
    ``ctx``; 9.5: a revision that is not read is ``db: error``): a clean
    database fails ``db`` as well as ``schema``."""
    client: TestClient = request.getfixturevalue(state)
    response = client.get("/ready")
    assert response.status_code == code
    assert response.json() == {
        "status": "ready" if code == 200 else "not_ready",
        "failing": failing,
    }


def test_health_follows_the_database_without_restart(
    clean_db: str, settings: Settings
) -> None:
    """Measured per request: migrating a running app turns it ready."""
    for client in client_for(create_app(settings, clean_db)):
        assert client.get("/ready").status_code == 503
        command.upgrade(alembic_config(), "head")
        assert client.get("/ready").status_code == 200
        assert client.get("/health").json()["alembic_head"] == script_head()


def test_health_answers_in_bounded_time_when_the_database_is_silent(
    silent_url: str, settings: Settings
) -> None:
    """A database that takes the connection and never answers is given up on
    within the check's timeout.

    Changed by DM-66: the silent database is a local socket that never
    answers, not ``10.255.255.1``, whose behaviour the network decides (it may
    refuse at once); the bound is protocol 9.5's timeout and a margin.
    """
    for client in client_for(create_app(settings, silent_url)):
        started = time.monotonic()
        body = client.get("/health").json()
        elapsed = time.monotonic() - started
        assert body["checks"] == {"db": "error", "schema": "error"}
        assert body["status"] == "degraded"
        assert elapsed < PROTOCOL_CHECK_TIMEOUT_S + 1.5


def test_the_health_model_is_closed(client_at_head: TestClient) -> None:
    """The model the probe validates with refuses a field TZ 11 does not name."""
    body = client_at_head.get("/health").json()
    with pytest.raises(ValidationError, match="extra"):
        Health.model_validate({**body, "version": "x"})
    with pytest.raises(ValidationError, match="extra"):
        Health.model_validate({**body, "limits": {"max_upload_mb": 1, "x": 2}})


def test_a_database_off_the_head_reports_the_revision_it_stands_at(
    client_off_head: TestClient,
) -> None:
    """Read, but not the head: ``db`` ok, ``schema`` error, the real revision."""
    body = client_off_head.get("/health").json()
    assert body["checks"] == {"db": "ok", "schema": "error"}
    assert body["status"] == "degraded"
    assert body["alembic_head"] == "0000"
    assert client_off_head.get("/ready").json()["failing"] == ["schema"]


def test_an_empty_alembic_version_is_db_error(
    migrated_db: str, settings: Settings
) -> None:
    """Twin EMPTY: the table is there and holds no revision -- not read."""
    execute(migrated_db, "DELETE FROM alembic_version")
    for client in client_for(create_app(settings, migrated_db)):
        body = client.get("/health").json()
        assert body["checks"] == {"db": "error", "schema": "error"}
        assert body["alembic_head"] is None
        assert body["status"] == "degraded"


@pytest.mark.parametrize(
    "state",
    ["client_at_head", "client_off_head", "client_not_migrated", "client_db_down"],
)
def test_ready_fails_exactly_the_checks_health_reports_not_ok(
    state: str, request: pytest.FixtureRequest
) -> None:
    client: TestClient = request.getfixturevalue(state)
    checks = client.get("/health").json()["checks"]
    ready = client.get("/ready")
    failing = sorted(name for name, value in checks.items() if value != "ok")
    assert ready.json()["failing"] == failing
    assert ready.status_code == (503 if failing else 200)


def test_one_query_reads_db_and_alembic_head(migrated_db: str) -> None:
    """Protocol 9.5: the database check and the revision are one statement."""
    engine = make_engine(migrated_db)
    statements: list[str] = []

    def record(*args: object) -> None:
        statements.append(str(args[2]))

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    app = report_app(lambda: read_revision(engine), head=script_head())
    try:
        for client in client_for(app):
            client.get("/health")  # the first connect may also ask the server
            for path in ("/health", "/ready"):
                statements.clear()
                assert client.get(path).status_code == 200
                assert statements == ["SELECT version_num FROM alembic_version"]
    finally:
        asyncio.run(engine.dispose())
    assert query_scalar(migrated_db, "SELECT count(*) FROM alembic_version") == 1


def test_a_stack_without_migrations_reports_no_head() -> None:
    """Twin LACK: no ``db`` -- ``alembic_head`` is null and the stack is ok."""

    async def redis() -> bool:
        return True

    for client in client_for(report_app(checks={"redis": redis})):
        body = client.get("/health").json()
        assert body["checks"] == {"redis": "ok"}
        assert body["status"] == "ok"
        assert body["alembic_head"] is None
        assert "details" not in body


def test_health_never_waits_longer_than_a_check(
    silent_url: str, settings: Settings
) -> None:
    """A silent database leaves /ready as fast as /health."""
    for client in client_for(create_app(settings, silent_url)):
        started = time.monotonic()
        assert client.get("/ready").status_code == 503
        assert time.monotonic() - started < PROTOCOL_CHECK_TIMEOUT_S + 1.5


def test_read_revision_raises_on_an_empty_alembic_version(migrated_db: str) -> None:
    """Twin EMPTY of the reader: no row is no revision, not ``None``."""
    execute(migrated_db, "DELETE FROM alembic_version")
    engine = make_engine(migrated_db)
    try:
        with pytest.raises(LookupError, match="no revision"):
            asyncio.run(read_revision(engine))
    finally:
        asyncio.run(engine.dispose())


def test_no_secret_reaches_health_or_the_log(
    client_at_head: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """par0 10, the secrets fence: the keys and the connections' secrets of
    the environment are in neither ``/health`` nor the log. The pair: the
    marker is in the settings the app was built with (tests/conftest.py)."""
    caplog.set_level(logging.DEBUG)
    health = client_at_head.get("/health")
    ready = client_at_head.get("/ready")
    assert health.status_code == 200
    assert ready.status_code == 200
    assert MARKER not in health.text
    assert MARKER not in ready.text
    assert caplog.records
    assert MARKER not in caplog.text
    assert MARKER in TEST_ENV["VELPAY_INVOICE_KEY"]
    assert MARKER in TEST_ENV["VELPAY_API_KEY"]
    assert MARKER in TEST_ENV["VELPAY_CONNECTION_SECRETS"]
