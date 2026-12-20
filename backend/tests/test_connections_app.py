"""The boundary in the app (DM-258): an unhealthy connection hides its channels
from the page, ``/health.details.connections`` names its state, ``/ready``
stays green (TZ 10.12)."""

import json
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents.boundary import ConnectionFailedError, Connections
from app.main import create_app
from app.state import PageState
from tests.conftest import MARKER, TEST_ENV, client_for, make_settings, package_tariffs
from tests.fakes import AGENTS, connection, profile, script, write_set
from tests.test_invoice_page import (
    CARD,
    CHANNELS,
    NOW,
    OPEN_BODY,
    QR,
    ask,
    make_app,
    token,
)

PAYMENT = uuid.UUID("00000000-0000-4000-8000-000000000001")


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


@pytest.fixture
def two(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    """The card on ``c1``, the QR on ``c3``: two connections of one agent."""
    root = write_set(
        tmp_path / "set",
        {"c1": connection(), "c3": connection(account="acc-3")},
        {"p1": profile(CARD, {**QR, "connection": "c3"})},
    )
    secrets = {"c1": {"key": f"{MARKER}-c1"}, "c3": {"key": f"{MARKER}-c3"}}
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps(secrets),
        }
    )
    yield from client_for(create_app(settings, migrated_db, AGENTS, clock=lambda: NOW))


def connections_of(client: TestClient) -> Connections:
    """The boundary the app made: inside the request-id middleware."""
    state = client.app.app.state.page  # type: ignore[attr-defined]
    assert isinstance(state, PageState)
    return state.connections


def take_down(client: TestClient) -> None:
    """Three errors in a row of ``c1`` (``failures: 3``).

    Changed by DM-259: the calls run in the app's own loop (the client's
    portal), as a request would -- ``on_change`` now wakes the publisher's
    task of that loop (app/profile.py)."""
    connections = connections_of(client)
    portal = client.portal
    assert portal is not None
    for _ in range(3):
        script("c1").expect("status", raises=RuntimeError("down"))
        with pytest.raises(ConnectionFailedError):
            portal.call(connections.status, "c1", PAYMENT)


def test_a_healthy_connection_is_named_in_health(client: TestClient) -> None:
    details = client.get("/health").json()["details"]
    assert details["connections"] == {"c1": {"state": "healthy", "failures": 0}}


def test_an_unhealthy_connection_hides_its_channels(client: TestClient) -> None:
    """No available channel now: an open invoice is shown none, a new key is
    refused ``no_method`` (DM-257)."""
    assert ask(client, token()) == (200, OPEN_BODY)
    take_down(client)
    assert ask(client, token()) == (422, {"code": "no_method"})
    assert ask(client, token(key="k-2")) == (422, {"code": "no_method"})


def test_an_unhealthy_connection_is_in_health_not_in_ready(client: TestClient) -> None:
    take_down(client)
    health = client.get("/health").json()
    assert health["details"]["connections"] == {
        "c1": {"state": "unhealthy", "failures": 3}
    }
    assert "connections" not in health["checks"]
    assert health["status"] == "ok"
    ready = client.get("/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "failing": []}


def test_one_unhealthy_connection_leaves_the_others(two: TestClient) -> None:
    """The QR of ``c3`` stays; the card of ``c1`` is hidden."""
    assert ask(two, token()) == (200, OPEN_BODY)
    take_down(two)
    assert ask(two, token()) == (
        200,
        {**OPEN_BODY, "channels": [OPEN_BODY["channels"][1]]},  # type: ignore[index]
    )
    assert two.get("/health").json()["details"]["connections"] == {
        "c1": {"state": "unhealthy", "failures": 3},
        "c3": {"state": "healthy", "failures": 0},
    }
