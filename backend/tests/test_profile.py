"""The profile the product sees and ``profile.changed`` (DM-259, contract v0.8
4.7, 5.2): one body for ``GET /v1/profile`` and the fact; published at the
start when it differs from what was last told and at every change of the
available channels; the same body never twice.

The expected bodies are written out as the product receives them: the card
of 1.5 % takes invoices of 98 .. 985 221 (charged 100 .. 1 000 000, the fee
rounded up), the QR of +250 from 49 750 with no maximum.
"""

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Callable, Collection, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from fastapi.testclient import TestClient
from pydantic import JsonValue
from sqlalchemy import text

from app.agents.interface import AgentType
from app.agents.registry import Known, find
from app.configuration.loader import ActiveProfile, read_set, resolve
from app.database import make_engine
from app.main import create_app
from app.profile import Publisher, body
from tests.conftest import (
    MARKER,
    TEST_ENV,
    alembic_config,
    client_for,
    make_settings,
    package_tariffs,
    query_scalar,
)
from tests.fakes import (
    AGENTS,
    FAKE,
    FakeAdapter,
    FakeParams,
    FakeSecrets,
    channel,
    connection,
    profile,
    tariffs_of,
    write_set,
)
from tests.test_config_start import ADAPTER, _package
from tests.test_connections_app import take_down
from tests.test_invoice_page import CARD, QR

AUTH = {"Authorization": f"Bearer {TEST_ENV['VELPAY_API_KEY']}"}
NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
FAKE_HOSTS: list[JsonValue] = ["pay.fake-agent.example", "qr.fake-agent.example"]

CARD_SHOWN: dict[str, JsonValue] = {
    "id": "card",
    "kind": "card",
    "direction": "topup",
    "min": 98,
    "max": 985_221,
    "fee": {"percent": "1.5", "fixed": 0, "payer": "person"},
}
QR_SHOWN: dict[str, JsonValue] = {
    "id": "qr",
    "kind": "qr",
    "direction": "topup",
    "min": 49_750,
    "max": None,
    "fee": {"percent": "0", "fixed": 250, "payer": "person"},
}
BOTH: dict[str, JsonValue] = {
    "currency": "EUR",
    "min": 98,
    "max": None,
    "external_hosts": FAKE_HOSTS,
    "channels": [CARD_SHOWN, QR_SHOWN],
}
NONE: dict[str, JsonValue] = {
    "currency": "EUR",
    "min": None,
    "max": None,
    "external_hosts": [],
    "channels": [],
}

OTHER = AgentType(
    name="otheragent",
    params=FakeParams,
    secrets=FakeSecrets,
    methods=frozenset({"m-card", "m-qr"}),
    external_hosts=frozenset({"pay.other-agent.example"}),
    factory=FakeAdapter,
    person_fields=frozenset(),
    dropped_fields=frozenset(),
)
BOTH_AGENTS = {**AGENTS, "otheragent": Known(OTHER, frozenset({"otheragent"}))}


def active_of(
    root: Path,
    connections: dict[str, object],
    channels: list[dict[str, object]],
    agents: dict[str, Known] | None = None,
) -> ActiveProfile:
    known = agents or AGENTS
    write_set(root, connections, {"p1": profile(*channels)})
    secrets = {ident: {"key": f"{MARKER}-{ident}"} for ident in connections}
    return resolve(
        read_set(root, known), "p1", secrets, known, tariffs=tariffs_of(root)
    )


# -- the body --------------------------------------------------------------------


def test_every_available_channel_with_its_limits_by_the_invoice(tmp_path: Path) -> None:
    active = active_of(tmp_path, {"c1": connection()}, [CARD, QR])
    assert body(active, {"c1"}, AGENTS) == BOTH


def test_the_channels_come_in_the_profile_s_order(tmp_path: Path) -> None:
    active = active_of(tmp_path, {"c1": connection()}, [QR, CARD])
    found = body(active, {"c1"}, AGENTS)["channels"]
    assert isinstance(found, list)
    assert [c["id"] for c in found if isinstance(c, dict)] == ["qr", "card"]


def test_an_unavailable_connection_hides_its_channels_and_hosts(tmp_path: Path) -> None:
    """The card on c1 (fake agent), the QR on c2 (another agent)."""
    active = active_of(
        tmp_path,
        {
            "c1": connection(),
            "c2": {**connection(account="acc-2"), "type": "otheragent"},
        },
        [CARD, {**QR, "connection": "c2"}],
        BOTH_AGENTS,
    )
    assert body(active, {"c1", "c2"}, BOTH_AGENTS)["external_hosts"] == [
        *FAKE_HOSTS[:1],
        "pay.other-agent.example",
        FAKE_HOSTS[1],
    ]
    assert body(active, {"c2"}, BOTH_AGENTS) == {
        "currency": "EUR",
        "min": 49_750,
        "max": None,
        "external_hosts": ["pay.other-agent.example"],
        "channels": [QR_SHOWN],
    }
    assert body(active, {"c1"}, BOTH_AGENTS) == {
        "currency": "EUR",
        "min": 98,
        "max": 985_221,
        "external_hosts": FAKE_HOSTS,
        "channels": [CARD_SHOWN],
    }


def test_no_available_channel_is_null_limits_and_no_channel(tmp_path: Path) -> None:
    active = active_of(tmp_path, {"c1": connection()}, [CARD, QR])
    assert body(active, set(), AGENTS) == NONE


def test_a_channel_that_takes_no_amount_is_not_shown(tmp_path: Path) -> None:
    """Charged at least 201 and at most 100: no invoice fits."""
    never = channel(
        id="never",
        limits={"min": 100, "max": 100},
        fee={"percent": "0", "fixed": 200, "payer": "person"},
    )
    active = active_of(tmp_path, {"c1": connection()}, [never, CARD])
    assert body(active, {"c1"}, AGENTS) == {
        "currency": "EUR",
        "min": 98,
        "max": 985_221,
        "external_hosts": FAKE_HOSTS,
        "channels": [CARD_SHOWN],
    }
    only = active_of(tmp_path / "only", {"c1": connection()}, [never])
    assert body(only, {"c1"}, AGENTS) == NONE


# -- the hosts of an agent -------------------------------------------------------


@pytest.mark.parametrize(
    "hosts",
    [
        'frozenset({"https://pay.zz.example"})',
        'frozenset({"pay.zz.example:443"})',
        'frozenset({"*.zz.example"})',
        'frozenset({"Pay.zz.example"})',
        'frozenset({"example"})',
        'frozenset({"pay.zz.example/"})',
        "frozenset({1})",
        '{"pay.zz.example"}',
        '["pay.zz.example"]',
    ],
)
def test_hosts_not_of_dns_names_stop_the_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hosts: str
) -> None:
    package = "zzhosts" + hashlib.sha256(hosts.encode()).hexdigest()[:8]
    monkeypatch.syspath_prepend(str(tmp_path))
    _package(tmp_path, package, "zzh", ADAPTER.format(hosts=hosts, name="zzh"), "w\n")
    with pytest.raises(RuntimeError, match="external_hosts are not DNS names"):
        find([str(tmp_path / package)], package)


@pytest.mark.parametrize(
    "hosts", ["frozenset()", 'frozenset({"pay.zz.example", "a-b.c1.example"})']
)
def test_dns_names_or_none_are_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hosts: str
) -> None:
    package = "zzhostsok" + hashlib.sha256(hosts.encode()).hexdigest()[:8]
    monkeypatch.syspath_prepend(str(tmp_path))
    _package(tmp_path, package, "zzh", ADAPTER.format(hosts=hosts, name="zzh"), "w\n")
    assert list(find([str(tmp_path / package)], package)) == ["zzh"]


def test_the_fake_agent_declares_its_hosts() -> None:
    assert sorted(FAKE.external_hosts) == FAKE_HOSTS


# -- the publisher ---------------------------------------------------------------


def published(url: str) -> list[object]:
    """The bodies of ``profile.changed`` in the feed, in order."""
    found = query_scalar(
        url,
        "SELECT coalesce(json_agg(data ORDER BY seq), '[]') FROM facts"
        " WHERE type = 'profile.changed'",
    )
    assert isinstance(found, list)
    return found


def published_hash(url: str) -> object:
    return query_scalar(url, "SELECT body_hash FROM published")


def literal_hash(found: object) -> str:
    """The sha256 of the canonical JSON, written here as the rule says."""
    canonical = json.dumps(found, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def run_publisher(
    url: str, build: Callable[[], dict[str, JsonValue]]
) -> tuple[Publisher, Callable[[], None]]:
    """A publisher on ``url``; the second value runs one ``step``."""
    engine = make_engine(url)
    publisher = Publisher(engine, build, lambda: NOW)

    def step() -> None:
        async def go() -> None:
            await publisher.step()
            await engine.dispose()

        asyncio.run(go())

    return publisher, step


def test_the_hash_kept_is_that_of_the_canonical_json(migrated_db: str) -> None:
    assert literal_hash(NONE) == (
        "sha256:"
        + hashlib.sha256(
            b'{"channels":[],"currency":"EUR","external_hosts":[],"max":null,"min":null}'
        ).hexdigest()
    )
    _, step = run_publisher(migrated_db, lambda: dict(NONE))
    step()
    assert published(migrated_db) == [NONE]
    assert published_hash(migrated_db) == literal_hash(NONE)


def test_the_same_body_is_never_published_twice(migrated_db: str) -> None:
    """Twin REPEAT: due again with nothing changed -- no fact."""
    publisher, step = run_publisher(migrated_db, lambda: dict(NONE))
    step()
    publisher.poke()
    step()
    assert published(migrated_db) == [NONE]


def test_the_body_is_built_when_written_not_when_poked(migrated_db: str) -> None:
    """Two quick changes before the write: one fact, the picture of now."""
    picture: dict[str, dict[str, JsonValue]] = {"now": dict(BOTH)}
    publisher, step = run_publisher(migrated_db, lambda: dict(picture["now"]))
    step()
    picture["now"] = {**BOTH, "channels": [QR_SHOWN], "max": None, "min": 49_750}
    publisher.poke()
    picture["now"] = dict(NONE)
    publisher.poke()
    step()
    assert published(migrated_db) == [BOTH, NONE]


def test_a_change_undone_before_the_write_publishes_nothing(migrated_db: str) -> None:
    picture: dict[str, dict[str, JsonValue]] = {"now": dict(BOTH)}
    publisher, step = run_publisher(migrated_db, lambda: dict(picture["now"]))
    step()
    picture["now"] = dict(NONE)
    publisher.poke()
    picture["now"] = dict(BOTH)
    step()
    assert published(migrated_db) == [BOTH]


def test_a_failure_of_the_database_is_logged_and_stays_due(
    unreachable_url: str, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    _, step = run_publisher(unreachable_url, lambda: dict(NONE))
    with caplog.at_level(logging.WARNING):
        step()
        step()
    found = [
        r for r in caplog.records if getattr(r, "event", "") == "profile.publish_failed"
    ]
    assert [r.ctx for r in found] == [{"error": "ConnectionRefusedError"}] * 2  # type: ignore[attr-defined]
    assert published(migrated_db) == []


def test_nothing_is_written_when_nothing_is_due(migrated_db: str) -> None:
    _, step = run_publisher(migrated_db, lambda: dict(NONE))
    step()
    execute_hash = "UPDATE published SET body_hash = 'sha256:' || repeat('0', 64)"
    asyncio.run(_execute(migrated_db, execute_hash))
    step()  # not poked: not due
    assert published(migrated_db) == [NONE]


async def _execute(url: str, statement: str) -> None:
    engine = make_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(statement))
    finally:
        await engine.dispose()


# -- in the app ------------------------------------------------------------------


def app_on(
    url: str,
    root: Path,
    channels: list[dict[str, object]],
    connections: dict[str, object],
    without: Collection[str] = (),
) -> TestClient:
    """``without`` -- the connections whose secrets are not given (DM-285)."""
    write_set(root, connections, {"p1": profile(*channels)})
    secrets = {
        ident: {"key": f"{MARKER}-{ident}"}
        for ident in connections
        if ident not in without
    }
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps(secrets),
        }
    )
    return TestClient(create_app(settings, url, AGENTS, clock=lambda: NOW))


def test_the_start_publishes_and_the_fact_is_the_body_of_get(
    migrated_db: str, tmp_path: Path
) -> None:
    with app_on(
        migrated_db, tmp_path / "set", [CARD, QR], {"c1": connection()}
    ) as client:
        assert published(migrated_db) == [BOTH]
        response = client.get("/v1/profile", headers=AUTH)
        assert response.status_code == 200
        assert response.json() == BOTH
    assert published_hash(migrated_db) == literal_hash(BOTH)


def test_a_start_with_what_was_told_publishes_nothing(
    migrated_db: str, tmp_path: Path
) -> None:
    for _ in range(2):
        with app_on(migrated_db, tmp_path / "set", [CARD, QR], {"c1": connection()}):
            pass
    assert published(migrated_db) == [BOTH]


def test_a_start_with_another_configuration_publishes(
    migrated_db: str, tmp_path: Path
) -> None:
    with app_on(migrated_db, tmp_path / "a", [CARD, QR], {"c1": connection()}):
        assert published(migrated_db) == [BOTH]
    with app_on(migrated_db, tmp_path / "b", [QR], {"c1": connection()}):
        assert published(migrated_db) == [
            BOTH,
            {**BOTH, "min": 49_750, "channels": [QR_SHOWN]},
        ]


def test_a_change_that_the_product_does_not_see_publishes_nothing(
    migrated_db: str, tmp_path: Path
) -> None:
    """Another account of c1 changes the configuration, not the body."""
    with app_on(migrated_db, tmp_path / "a", [CARD, QR], {"c1": connection()}):
        pass
    with app_on(
        migrated_db, tmp_path / "b", [CARD, QR], {"c1": connection(account="acc-9")}
    ):
        assert published(migrated_db) == [BOTH]


def test_the_start_with_no_database_publishes_when_it_comes(
    clean_db: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Not migrated at the start: logged, and the task tries again every
    second until the schema is there."""
    with (
        caplog.at_level(logging.WARNING),
        app_on(clean_db, tmp_path / "set", [CARD, QR], {"c1": connection()}),
    ):
        failed = [
            r
            for r in caplog.records
            if getattr(r, "event", "") == "profile.publish_failed"
        ]
        assert failed
        command.upgrade(alembic_config(), "head")
        deadline = time.monotonic() + 10
        while not published(clean_db) and time.monotonic() < deadline:
            time.sleep(0.2)
        assert published(clean_db) == [BOTH]


def test_a_connection_going_unhealthy_publishes_the_channels_left(
    migrated_db: str, tmp_path: Path
) -> None:
    """The card on c1, the QR on c3; c1 goes down (DM-258's on_change)."""
    with app_on(
        migrated_db,
        tmp_path / "set",
        [CARD, {**QR, "connection": "c3"}],
        {"c1": connection(), "c3": connection(account="acc-3")},
    ) as client:
        take_down(client)
        deadline = time.monotonic() + 10
        while len(published(migrated_db)) < 2 and time.monotonic() < deadline:
            time.sleep(0.1)
        left = {**BOTH, "min": 49_750, "channels": [QR_SHOWN]}
        assert published(migrated_db) == [BOTH, left]
        assert client.get("/v1/profile", headers=AUTH).json() == left


@pytest.fixture
def plain(migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(create_app(make_settings(TEST_ENV), migrated_db))


def test_the_tests_package_publishes_no_channel(
    plain: TestClient, migrated_db: str
) -> None:
    assert published(migrated_db) == [NONE]
    assert plain.get("/v1/profile", headers=AUTH).json() == NONE
