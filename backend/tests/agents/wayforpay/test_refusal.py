"""The refusals of an order by WayForPay (DM-392), as its data tells them: by
the page of the codes [C], for no body was recorded and [P] shows none. Then
the same on the server's path: an address renamed on every creation is the
alarm of DM-384 at the third order, the refusals of orders are none."""

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

import app.main as main
from app.agents.bricks.money import FormError
from app.agents.interface import OrderRefusedError
from app.configuration.loader import ConfigError, read_set
from app.main import create_app
from app.reconcile import Reconciler
from tests.agents.wayforpay.test_adapter import (
    KEY,
    PACKAGE,
    PAGE,
    agent_set,
    make,
    params,
    request,
    run,
)
from tests.conftest import TEST_ENV, client_for, make_settings, package_tariffs
from tests.test_invoice_page import NOW, token

REFUSED = [1110, 1112, 1114, 1118, 1130]
HEALTHY = {"state": "healthy", "failures": 0}


def coded(code: object, **more: object) -> dict[str, object]:
    return {"reason": "invented", "reasonCode": code, **more}


# -- an answer read ----------------------------------------------------------------


@pytest.mark.parametrize("code", REFUSED)
@pytest.mark.parametrize("kind", [int, str])
def test_a_refusal_by_the_payment_itself(code: int, kind: type) -> None:
    adapter, _ = make(lambda _: httpx.Response(200, json=coded(kind(code))))
    with pytest.raises(OrderRefusedError):
        run(adapter.create_payment(request()))


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, coded(1100)),
        (200, coded(1109)),
        (200, coded(1113)),
        (200, coded(1115)),
        (200, coded(1117)),
        (200, coded(9999)),
        (200, {"reason": "Invalid Amount"}),
        (200, {"pageUrl": PAGE}),
        (200, {}),
        (400, coded(1130)),
        (404, {}),
    ],
)
def test_any_other_answer_with_no_address_is_not_of_the_form(
    status: int, body: object
) -> None:
    """What every order would meet alike -- the signature, a parameter -- is
    no refusal of one; nor is a code not known."""
    adapter, _ = make(lambda _: httpx.Response(status, json=body))
    with pytest.raises(FormError):
        run(adapter.create_payment(request()))


def test_the_address_is_read_before_the_code() -> None:
    adapter, _ = make(lambda _: httpx.Response(200, json=coded(1112, url=PAGE)))
    assert run(adapter.create_payment(request())).url == PAGE  # type: ignore[attr-defined]


# -- the data ----------------------------------------------------------------------


def test_the_samples_show_a_page_each_refusal_and_the_address_renamed() -> None:
    path = PACKAGE / "agents/wayforpay.samples.yaml"
    given = yaml.safe_load(path.read_text(encoding="utf-8"))["samples"]
    mine = [s for s in given if s["call"] == "create"]
    assert {s["source"] for s in mine} == {"documented"}
    shown = [(json.loads(s["body"]), s["verdict"]) for s in mine]
    assert [list(b) for b, v in shown if v == "page"] == [["url"]]
    assert [b["reasonCode"] for b, v in shown if v == "refused"] == REFUSED
    rest = [b for b, v in shown if v == "not_in_form"]
    assert ["pageUrl"] in [list(b) for b in rest]
    assert [b["reasonCode"] for b in rest if "reasonCode" in b] == [1113, 1100]


@pytest.mark.parametrize(
    ("was", "now"),
    [
        *((f'reasonCode: "{code}"', 'reasonCode: "9999"') for code in REFUSED),
        ('reasonCode: "1130"', 'reasonCode: "1113"'),
        ('reasonCode: "1130"', 'reasonCode: "1100"'),
        ("  page: url\n", "  page: pageUrl\n"),
    ],
)
def test_a_misprint_of_the_creation_is_caught_by_the_samples(
    tmp_path: Path, was: str, now: str
) -> None:
    root = agent_set(tmp_path, {}, {})
    path = root / "agents" / "wayforpay.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.count(was) == 1
    path.write_text(text.replace(was, now), encoding="utf-8")
    with pytest.raises(ConfigError, match=r"wayforpay\.samples\.yaml: "):
        read_set(root, {})


# -- on the server's path ----------------------------------------------------------


class Agent:
    def __init__(self) -> None:
        self.answer = httpx.Response(500)
        self.calls = 0

    def __call__(self, _: httpx.Request) -> httpx.Response:
        self.calls += 1
        return httpx.Response(self.answer.status_code, content=self.answer.content)


@pytest.fixture
def agent(monkeypatch: pytest.MonkeyPatch) -> Agent:
    made = Agent()
    monkeypatch.setattr(
        main,
        "HttpClient",
        lambda **how: httpx.AsyncClient(transport=httpx.MockTransport(made), **how),
    )
    return made


@pytest.fixture
def client(
    tmp_path: Path, migrated_db: str, agent: Agent, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """No reconciliation of its own: every call of the agent is a creation."""

    async def idle(_: Reconciler) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(Reconciler, "run", idle)
    root = agent_set(
        tmp_path / "set",
        {
            "c1": {
                "type": "wayforpay",
                "enabled": True,
                "params": params(),
                "health": {"failures": 3, "retry_s": 600},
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
                        "limits": {"min": 100, "max": 14999900},
                        "fee": {"percent": "0", "fixed": 0, "payer": "person"},
                    }
                ],
            }
        },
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


def choose(client: TestClient, key: str) -> tuple[int, object]:
    """One order more: an invoice of its own."""
    body = {"token": token(key=key, currency="UAH"), "channel": "card"}
    found = client.post("/v1/page/payment", json=body)
    return found.status_code, found.json()


FAILED = (422, {"code": "agent_unavailable"})


def alarmed(client: TestClient) -> bool:
    """Whether ``/health`` warns; the connection healthy and offered either
    way."""
    health = client.get("/health").json()
    assert (health["status"], health["details"]["connections"]["c1"]) == ("ok", HEALTHY)
    body = {"token": token(key="looks", currency="UAH")}
    channels = client.post("/v1/page/invoice", json=body).json()["channels"]
    assert [channel["id"] for channel in channels] == ["card"]
    warnings = health.get("warnings", [])
    assert all('connection "c1"' in line for line in warnings)
    return len(warnings) == 1


def test_an_address_renamed_on_every_creation_is_the_alarm_at_the_third(
    client: TestClient, agent: Agent
) -> None:
    agent.answer = httpx.Response(200, json={"pageUrl": PAGE})
    seen = []
    for number in range(4):
        assert choose(client, f"k-{number}") == FAILED
        seen.append(alarmed(client))
    assert seen == [False, False, True, True]
    assert agent.calls == 4
    agent.answer = httpx.Response(200, json={"url": PAGE})
    for number in range(5):
        status, body = choose(client, f"good-{number}")
        assert (status, body["action"]["url"]) == (200, PAGE)  # type: ignore[index]
    assert alarmed(client) is False


def test_refusals_of_orders_are_no_alarm(client: TestClient, agent: Agent) -> None:
    for number, code in enumerate(REFUSED * 2):
        agent.answer = httpx.Response(200, json=coded(code))
        assert choose(client, f"k-{number}") == FAILED
        assert alarmed(client) is False
    assert agent.calls == 10
