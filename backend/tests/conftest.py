"""Fixtures: the test database in a known state, settings, the app.

The suite runs only against a database whose name ends with ``_test``: on a
box the machine runs it in a throwaway container against an isolated database
(contract 3 rule 20), never against the live one, and the name is the last
guard against a wrong ``DATABASE_URL``.
"""

import asyncio
import os
import socket
from collections.abc import Awaitable, Callable, Iterator, Mapping
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.engine import make_url
from starlette.types import ASGIApp

from app.config import Settings
from app.database import ALEMBIC_INI, at_head, make_engine
from app.main import create_app
from primer_report import Limits, PrimerReport, Seams
from tests.fakes import SCRIPTS, TARIFFS_FILE

BACKEND = Path(__file__).resolve().parent.parent

RELEASE = "v0.0.0-test"
COMMIT = "0123456789abcdef0123456789abcdef01234567"

# Nothing listens on port 1 of the loopback: a connect is refused at once.
UNREACHABLE_PORT = 1

# Protocol 9.5: how long one check may take, written out here and not
# imported, so a longer timeout in the code fails the bounds of the tests.
PROTOCOL_CHECK_TIMEOUT_S = 2.0


@pytest.fixture(autouse=True)
def strict_agents() -> Iterator[None]:
    """Every script of the strict fake agent ends with no violation and no
    expectation left (par0 6.7); the scripts start empty for every test."""
    SCRIPTS.clear()
    yield
    problems = [problem for each in SCRIPTS.values() for problem in each.problems()]
    SCRIPTS.clear()
    assert not problems, problems


@pytest.fixture(scope="session")
def test_url() -> str:
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        pytest.exit("DATABASE_URL is not set", returncode=2)
    name = make_url(url).database or ""
    if not name.endswith("_test"):
        pytest.exit(
            f"refusing to run against database {name!r}: its name must end with _test",
            returncode=2,
        )
    return url


@pytest.fixture
def unreachable_url(test_url: str) -> str:
    return (
        make_url(test_url)
        .set(host="127.0.0.1", port=UNREACHABLE_PORT)
        .render_as_string(hide_password=False)
    )


@pytest.fixture
def silent_url(test_url: str) -> Iterator[str]:
    """A database that takes the connection and never says a word.

    The socket listens and is never read: the kernel completes the handshake
    from its backlog, the client sends its startup message and waits for the
    server's greeting, which never comes -- the same on every host.
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(8)
        port: int = sock.getsockname()[1]
        yield (
            make_url(test_url)
            .set(host="127.0.0.1", port=port)
            .render_as_string(hide_password=False)
        )


def execute(url: str, *statements: str) -> None:
    async def run() -> None:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                for statement in statements:
                    await conn.execute(text(statement))
        finally:
            await engine.dispose()

    asyncio.run(run())


def alembic_config() -> Config:
    config = Config(str(ALEMBIC_INI))
    config.attributes["configure_logging"] = False
    return config


@pytest.fixture
def clean_db(test_url: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """An empty public schema: no tables, no alembic_version."""
    monkeypatch.setenv("DATABASE_URL", test_url)
    execute(test_url, "DROP SCHEMA public CASCADE", "CREATE SCHEMA public")
    return test_url


@pytest.fixture
def migrated_db(clean_db: str) -> str:
    """The schema at the head of the migrations."""
    command.upgrade(alembic_config(), "head")
    return clean_db


def query_scalar(url: str, statement: str) -> object:
    async def run() -> object:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                return await conn.scalar(text(statement))
        finally:
            await engine.dispose()

    return asyncio.run(run())


# The configuration package of the tests: no connection, profiles p1 and ci
# (the latter is the stack job's, ci/stack-override.yml).
CONFIG_SET = BACKEND / "tests" / "fixtures" / "config"

# The Brand of the payment page of the tests (DM-261): payments/ of a package
# of texts, of every part; what /health.details.brand says of it, written out.
BRAND_SET = BACKEND / "tests" / "fixtures" / "payments"
BRAND_DETAILS = {
    "skin": True,
    "logo": True,
    "languages": ["pt-br", "uk"],
    "problems": 0,
}
"""Changed by DM-292: ``problems`` -- how many differences from the form the
start logged."""

# What the app reports of CONFIG_SET in /health.details.config: the profile's
# label and the sha256 of the canonical JSON
# {"agents":{},"connections":{},"label":"p1",
#  "profile":{"channels":[],"currency":"EUR"}} -- one line, no space --
# written out, not computed by the code under test. Changed by DM-257: the
# set's currency is EUR -- XTS, the code ISO 4217 keeps for tests, has no minor
# unit and is no money currency (app/iso4217.py). Changed by DM-371: the types
# of the agents of the profile are in it, none here.
CONFIG_DETAILS = {
    "profile": "p1",
    "fingerprint": (
        "sha256:351d9a76d6de7849ee4c816a86b4bc0f08aebd7d1b4606ba8fae8aefed1ff3d6"
    ),
}

# Invented values, never real keys (par0 15). MARKER is in every secret so a
# test can look for any of them in a log, a response or the text of an error.
MARKER = "invented-not-a-key"

# The whole environment of the app, given to ``Settings`` here and never read
# from the process: the machine runs the tests with ``DATABASE_URL`` alone in
# the container's environment (pridem steps/tests.py), so a test that leans on
# an environment variable is green in CI and red on a box. Every field of
# ``Settings`` is in it -- a missing one would be read from the environment
# (tests/test_settings.py checks both).
TEST_ENV = {
    "PRIMER_RELEASE": RELEASE,
    "PRIMER_COMMIT": COMMIT,
    "VELPAY_INVOICE_KEY": f"{MARKER}-invoice-0000000000000000001",
    "VELPAY_API_KEY": f"{MARKER}-api-00000000000000000000001",
    "VELPAY_PUBLIC_URL": "https://pay.instance.test/",
    "VELPAY_PRODUCT_ORIGIN": "https://instance.test/",
    "VELPAY_CONNECTION_SECRETS": f'{{"conn-1": {{"secret": "{MARKER}-conn-1"}}}}',
    "VELPAY_PROFILE": "p1",
    "VELPAY_CHANNEL_TARIFFS": "{}",
    "VELPAY_FRAME_ANCESTORS": "[]",
    "VELPAY_SERVER_ROLE": "test",
    "VELPAY_CONFIG_DIR": str(CONFIG_SET),
    "VELPAY_PAYMENTS_DIR": str(BRAND_SET),
}


def make_settings(values: Mapping[str, str]) -> Settings:
    """``Settings`` of exactly ``values``: every field given, none from the
    environment while ``values`` holds every one of them. The tariffs of
    the channels too (DM-330): a test that wants those ``write_set`` wrote
    for its package says so -- ``package_tariffs(root)``; nothing is put in
    its place here."""
    return Settings.model_validate(dict(values))


def package_tariffs(root: Path) -> str:
    """``VELPAY_CHANNEL_TARIFFS`` of the package ``write_set`` wrote in
    ``root``: the rows of its channels, as the passport would give them."""
    return (root / TARIFFS_FILE).read_text(encoding="utf-8")


@pytest.fixture
def settings() -> Settings:
    return make_settings(TEST_ENV)


def client_for(app: ASGIApp) -> Iterator[TestClient]:
    with TestClient(app) as client:
        yield client


@pytest.fixture
def client_at_head(migrated_db: str, settings: Settings) -> Iterator[TestClient]:
    yield from client_for(create_app(settings, migrated_db))


@pytest.fixture
def client_not_migrated(clean_db: str, settings: Settings) -> Iterator[TestClient]:
    yield from client_for(create_app(settings, clean_db))


@pytest.fixture
def client_off_head(migrated_db: str, settings: Settings) -> Iterator[TestClient]:
    """Marked by alembic, at a revision that is not the head."""
    execute(migrated_db, "UPDATE alembic_version SET version_num = '0000'")
    yield from client_for(create_app(settings, migrated_db))


def report_app(
    db: Callable[[], Awaitable[str]] | None = None,
    *,
    head: str | None = None,
    checks: Mapping[str, Callable[[], Awaitable[bool]]] | None = None,
    details: Callable[[], Mapping[str, JsonValue]] | None = None,
) -> ASGIApp:
    """An app with a ``PrimerReport`` of the given checks and nothing else."""
    return PrimerReport(
        service="report-test",
        release=RELEASE,
        commit=COMMIT,
        edition="core",
        modules=[],
        limits=Limits(max_upload_mb=1),
        seams=Seams(provides=[], requires_satisfied=True),
        db=db,
        head_checks={"schema": at_head(head)} if head is not None else None,
        checks=checks,
        details=details,
    ).install(FastAPI())


@pytest.fixture
def client_db_down(unreachable_url: str, settings: Settings) -> Iterator[TestClient]:
    yield from client_for(create_app(settings, unreachable_url))
