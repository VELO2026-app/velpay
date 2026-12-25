"""The refusals of an order by Stripe (DM-392), as its data tells them: 400
with the type and the code of [E] and [X] -- the type alone is the answer to a
parameter not known too. Then the same on the server's path: what opens the
form renamed on every creation, or a parameter the agent knows no more, is the
alarm of DM-384 at the third order; the refusals of orders are none."""

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.agents.bricks.money import FormError
from app.agents.interface import OrderRefusedError, Unknown
from app.configuration.loader import ConfigError, read_set
from tests.agents.stripe.test_data import (
    PACKAGE,
    REQUEST,
    SECRET,
    Wire,
    agent_set,
    answering,
    make,
    run,
    session,
)
from tests.agents.stripe.test_data import agent as agent
from tests.agents.stripe.test_data import client as client
from tests.agents.stripe.test_data import fixed_now as fixed_now
from tests.test_invoice_page import token

REFUSED = ["amount_too_small", "amount_too_large", "invalid_charge_amount"]


def error(code: str | None, kind: str = "invalid_request_error") -> dict[str, object]:
    fields = {"type": kind, "message": "invented"}
    return {"error": fields if code is None else {**fields, "code": code}}


# -- an answer read ----------------------------------------------------------------


@pytest.mark.parametrize("code", REFUSED)
def test_a_refusal_by_the_amount(code: str) -> None:
    adapter, _ = make(answering(400, error(code)))
    with pytest.raises(OrderRefusedError):
        run(adapter.create_payment(REQUEST))


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, error("parameter_unknown")),
        (400, error("parameter_missing")),
        (400, error(None)),
        (400, error("amount_too_small", "idempotency_error")),
        (400, {"code": "amount_too_small", "type": "invalid_request_error"}),
        (402, error("amount_too_small")),
        (404, error("resource_missing")),
        (409, error("idempotency_key_in_use")),
        (200, error("amount_too_small")),
        (200, session(embedded_secret=SECRET)),
    ],
)
def test_any_other_answer_with_nothing_to_open_is_not_of_the_form(
    status: int, body: object
) -> None:
    adapter, _ = make(answering(status, body))
    with pytest.raises(FormError):
        run(adapter.create_payment(REQUEST))


@pytest.mark.parametrize("code", [*REFUSED, "parameter_unknown", None])
def test_a_repeat_reads_no_row(code: str | None) -> None:
    """Its question is whether there is an order (DM-372): any 400 but of the
    key says there is none, whatever for."""
    adapter, _ = make(answering(400, error(code)))
    found = run(adapter.repeat(REQUEST))
    assert found == Unknown(payment_id=REQUEST.payment_id)


# -- the data ----------------------------------------------------------------------


def test_the_samples_show_a_form_each_refusal_and_its_key_renamed() -> None:
    path = PACKAGE / "agents/stripe.samples.yaml"
    given = yaml.safe_load(path.read_text(encoding="utf-8"))["samples"]
    shown = [
        (json.loads(s["body"]), s["verdict"]) for s in given if s["call"] == "create"
    ]
    assert ["client_secret" in b for b, v in shown if v == "page"] == [True]
    assert [b["error"]["code"] for b, v in shown if v == "refused"] == REFUSED
    renamed, unknown = [b for b, v in shown if v == "not_in_form"]
    assert "embedded_secret" in renamed
    assert unknown["error"]["code"] == "parameter_unknown"


@pytest.mark.parametrize(
    ("was", "now"),
    [
        *((f"error.code: {code} }}", "error.code: other }") for code in REFUSED),
        ("error.code: amount_too_large }", "error.code: parameter_unknown }"),
        (", error.code: amount_too_small }", " }"),
        ("  session: client_secret\n", "  session: embedded_secret\n"),
    ],
)
def test_a_misprint_of_the_creation_is_caught(
    tmp_path: Path, was: str, now: str
) -> None:
    root = agent_set(tmp_path)
    path = root / "agents" / "stripe.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.count(was) == 1
    path.write_text(text.replace(was, now), encoding="utf-8")
    with pytest.raises(ConfigError, match=r"agents/stripe\."):
        read_set(root, {})


# -- on the server's path ----------------------------------------------------------


def alarmed(client: TestClient) -> bool:
    health = client.get("/health").json()
    assert health["details"]["connections"]["c1"] == {
        "state": "healthy",
        "failures": 0,
    }
    return len(health.get("warnings", [])) == 1


def choose(client: TestClient, key: str) -> int:
    body = {"token": token(key=key, currency="USD"), "channel": "card"}
    status: int = client.post("/v1/page/payment", json=body).status_code
    return status


@pytest.mark.parametrize(
    ("status", "body"),
    [(200, session(embedded_secret=SECRET)), (400, error("parameter_unknown"))],
    ids=["renamed", "a parameter not known"],
)
def test_the_agent_s_api_changed_is_the_alarm_at_the_third_order(
    client: TestClient, agent: Wire, status: int, body: object
) -> None:
    agent.answers["POST"] = (status, body)
    seen = []
    for number in range(3):
        assert choose(client, f"k-{number}") == 422
        seen.append(alarmed(client))
    assert seen == [False, False, True]


def test_refusals_of_orders_are_no_alarm(client: TestClient, agent: Wire) -> None:
    for number, code in enumerate(REFUSED * 2):
        agent.answers["POST"] = (400, error(code))
        assert choose(client, f"k-{number}") == 422
        assert alarmed(client) is False
    assert len(agent.sent) == 6
