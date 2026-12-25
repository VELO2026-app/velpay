"""ATTACK 0 (кладётся в backend/tests/)."""

import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.main import create_app
from tests.agents.wayforpay.test_adapter import KEY, agent_set, callback, params, raw
from tests.conftest import (
    TEST_ENV,
    client_for,
    make_settings,
    package_tariffs,
    query_scalar,
)
from tests.test_invoice_page import NOW, token

FAILURES = 3  # health.failures of velpay-config, both connections
ANSWERS: list[httpx.Response] = []
SENT: list[str] = []


def agent(request: httpx.Request) -> httpx.Response:
    SENT.append(str(request.url))
    return ANSWERS.pop(0)


@pytest.fixture
def client(
    tmp_path: Path, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    ANSWERS.clear()
    SENT.clear()
    monkeypatch.setattr(
        main,
        "HttpClient",
        lambda **how: httpx.AsyncClient(transport=httpx.MockTransport(agent), **how),
    )
    channels = [
        {
            "id": ident,
            "kind": ident,
            "direction": "topup",
            "connection": "c1",
            "method": ident,
            "limits": {"min": 100, "max": 14999900},
            "fee": {"percent": "0", "fixed": 0, "payer": "person"},
        }
        for ident in ("card", "apple_pay", "google_pay", "qr")
    ]
    root = agent_set(
        tmp_path / "set",
        {
            "c1": {
                "type": "wayforpay",
                "enabled": True,
                "params": params(),
                "health": {"failures": FAILURES, "retry_s": 30},
                "attempt": {"lifetime_s": 900, "per_minute": 60},
                "reconcile": {"first_s": 60, "every_s": 30},
            }
        },
        {"p1": {"currency": "UAH", "channels": channels}},
    )
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps({"c1": {"merchantSecretKey": KEY}}),
        }
    )
    yield from client_for(create_app(settings, migrated_db, clock=lambda: NOW))


def health(client: TestClient) -> object:
    return client.get("/health").json()["details"]["connections"]["c1"]


def channels_of(
    client: TestClient, key: str
) -> tuple[int, object]:  # DM-314: typed for mypy
    response = client.post(
        "/v1/page/invoice", json={"token": token(key=key, currency="UAH")}
    )
    return response.status_code, response.json()


REFUSALS = {
    "a refusal of the order": lambda: httpx.Response(
        200, json={"reason": "Invalid Amount", "reasonCode": 1130}
    ),
    "an answer not of the form": lambda: httpx.Response(
        200, json={"reason": "Invalid payment system", "reasonCode": 1109}
    ),
    "too many requests": lambda: httpx.Response(429, json={"reason": "Too many"}),
}


@pytest.mark.parametrize("answer", list(REFUSALS.values()), ids=list(REFUSALS))
def test_a_refused_purchase_of_one_token_hides_no_channel_from_the_others(
    client: TestClient, answer: object
) -> None:
    mine = token(key="attacker", currency="UAH")
    assert channels_of(client, "neighbour-before")[0] == 200
    for _ in range(FAILURES):
        ANSWERS.append(answer())  # type: ignore[operator]
        response = client.post(
            "/v1/page/payment", json={"token": mine, "channel": "apple_pay"}
        )
        assert response.json() == {"code": "agent_unavailable"}
    assert len(SENT) == FAILURES
    assert health(client) == {"state": "healthy", "failures": 0}, health(client)
    assert channels_of(client, "neighbour-after")[0] == 200


# DM-314, the gate's fork 4: the audit wrote this test when ``InProcessing``
# was not known to velpay; it is now (the help of the agent, TZ 13.3) -- a
# pending payment: 200 ``accept``, nothing paid. ``SomethingNew`` as audited.
ANSWERED = {"InProcessing": 200, "SomethingNew": 503}


@pytest.mark.parametrize("status", ["InProcessing", "SomethingNew"])
def test_a_signed_callback_of_a_status_not_known_is_not_counted(
    client: TestClient, migrated_db: str, status: str
) -> None:
    body = raw(callback(transactionStatus=status)).body  # KEY: public test merchant
    for _ in range(FAILURES):
        response = client.post("/v1/callback/c1", content=body)
        assert response.status_code == ANSWERED[status]
        if response.status_code == 200:
            assert response.json()["status"] == "accept"
    assert health(client) == {"state": "healthy", "failures": 0}, health(client)
    paid = "SELECT count(*) FROM facts WHERE type = 'invoice.paid'"
    assert query_scalar(migrated_db, paid) == 0
