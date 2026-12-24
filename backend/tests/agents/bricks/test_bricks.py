"""The bricks on an agent that no agent is (DM-371, ``tests.agent_data``):
the variants the first agent does not use, each through the calls of the
adapter, and the matching of the rows of the outcomes.

Every value expected is a literal; the signatures of the bodies are made by
``tests.agent_data.signed``, apart from the bricks."""

import asyncio
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from urllib.parse import parse_qs

import httpx
import pytest

from app.agents.bricks import adapter as module
from app.agents.bricks.adapter import Agent, outcome_row
from app.agents.bricks.form import AgentFile, of_source
from app.agents.bricks.money import FormError
from app.agents.interface import (
    CallbackRefused,
    Connection,
    NotOurs,
    OrderOdd,
    PageAction,
    PaymentRequest,
    RawReply,
    RawRequest,
    Unknown,
    Verified,
)
from app.agents.registry import known_of
from tests.agent_data import KEY, ORDER, agent_document, signed

PAYMENT = uuid.UUID(ORDER)
NOW = 1_765_000_000

OF_THE_ORDER = CallbackRefused(reason="form", payment_id=PAYMENT)
"""Refused once the reference was read: the payment is named (DM-384)."""

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "now", lambda: NOW)


def make(
    handler: Handler | None = None, document: dict[str, object] | None = None
) -> tuple[Agent, list[httpx.Request]]:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if handler is None:
            pytest.fail(f"no call to the agent was planned: {request.url}")
        return handler(request)

    file = AgentFile.model_validate(document or agent_document())
    agent = known_of("zzpay", file).agent
    connection = Connection(
        id="c1",
        params=agent.params.model_validate(
            {"shop": "s-1", "pages": {"m-card": "external"}}
        ),
        secrets=agent.secrets.model_validate({"zzkey": KEY}),
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return Agent(file, connection, client), sent


def run(coroutine: object) -> object:
    return asyncio.run(coroutine)  # type: ignore[arg-type]


def parsed(body: bytes, document: dict[str, object] | None = None) -> object:
    adapter, _ = make(document=document)
    return run(adapter.parse_callback(RawRequest(headers={}, body=body)))


def paid(result: str = "approved", currency: str = "EUR") -> Verified:
    return Verified(PAYMENT, result, 50_750, currency)  # type: ignore[arg-type]


# -- a request ---------------------------------------------------------------------


def test_a_creation_in_json_of_whole_minor_units() -> None:
    """The amount a whole number of JSON, the currency in lower case, the
    method and the time as the data says; the address read at a nested
    path. The signature: openssl of ``<order>|50750|eur|1765000000`` with
    ``zz-invented-key``."""
    page = {"links": {"page": "https://pay.zz.example/p"}}
    adapter, sent = make(lambda _: httpx.Response(200, json=page))
    action = run(
        adapter.create_payment(
            PaymentRequest(
                payment_id=PAYMENT,
                charge=50_750,
                currency="EUR",
                method="m-card",
                lang="uk",
                item_name="x",
                callback_url="https://pay.instance.test/v1/callback/c1",
                lifetime_s=900,
                created_at=datetime(2026, 12, 9, 10, 0, tzinfo=UTC),
            )
        )
    )
    assert action == PageAction(kind="external", url="https://pay.zz.example/p")
    (call,) = sent
    assert (call.method, str(call.url)) == ("POST", "https://api.zz.example/orders")
    assert json.loads(call.content) == {
        "shop": "s-1",
        "ref": "00000000-0000-4000-8000-0000000000aa",
        "sum": 50750,
        "cur": "eur",
        "way": "zzcard",
        "at": 1765000000,
        "sign": "c5c4bddae2414b5a1bb7aca50214eb81",
    }


def test_a_question_as_a_form() -> None:
    adapter, sent = make(lambda _: httpx.Response(200, content=signed()))
    assert run(adapter.status(PAYMENT)) == paid()
    (call,) = sent
    assert str(call.url) == "https://api.zz.example/ask"
    assert call.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(call.content.decode()) == {
        "ref": ["00000000-0000-4000-8000-0000000000aa"],
        "sign": ["83ae9dc211a9f6c0c0d6b69dc29a6e84"],
    }


# -- "not found" by the HTTP status --------------------------------------------------


def test_the_http_status_of_not_found_is_unknown() -> None:
    adapter, _ = make(lambda _: httpx.Response(404, content=b"<html>"))
    assert run(adapter.status(PAYMENT)) == Unknown(payment_id=PAYMENT)
    assert run(adapter.probe()) is None


@pytest.mark.parametrize("status", [400, 403, 405, 500])
def test_another_http_status_is_no_answer_of_the_agent(status: int) -> None:
    """The pair: only the status of the data says the order is not there --
    ``Unknown`` ends an attempt in time (TZ 10.9)."""
    adapter, _ = make(lambda _: httpx.Response(status, content=signed()))
    with pytest.raises(FormError):
        run(adapter.status(PAYMENT))


# -- the reply -----------------------------------------------------------------------


@pytest.mark.parametrize("verdict", [paid(), NotOurs(reference="x")])
def test_an_empty_reply_is_200_with_no_body(verdict: Verified | NotOurs) -> None:
    adapter, _ = make()
    reply = run(adapter.callback_reply(verdict))
    assert reply == RawReply(status=200, headers={}, body=b"")


# -- a body: nested fields, money in minor units ---------------------------------------


@pytest.mark.parametrize(
    ("state", "step", "result"),
    [
        ("done", "paid", "approved"),
        ("done", "wait", "pending"),
        ("open", "paid", "pending"),
        ("gone", "", "expired"),
    ],
)
def test_the_outcome_is_of_several_fields_nested_too(
    state: str, step: str, result: str
) -> None:
    assert parsed(signed(state=state, step=step)) == paid(result)


@pytest.mark.parametrize(
    ("state", "step"), [("done", "refused"), ("done", ""), ("DONE", "paid"), ("", "")]
)
def test_no_row_is_not_of_the_form(state: str, step: str) -> None:
    """One column alone is no match, nor is another case: never a guess."""
    assert parsed(signed(state=state, step=step)) == OF_THE_ORDER


def test_an_event_not_ours_is_taken_whatever_its_money() -> None:
    """The table says the event is of no payment: its reference, amount and
    currency are not looked at; in an answer of an order it is odd."""
    body = signed(ref="ch_1", amount="-", currency="?", state="other", step="")
    assert parsed(body) == NotOurs(reference="ch_1")
    of_ours = signed(state="other", step="")  # a reference of velpay's form
    assert parsed(of_ours) == NotOurs(reference=ORDER)
    adapter, _ = make(lambda _: httpx.Response(200, content=body))
    assert run(adapter.status(PAYMENT)) == OrderOdd(payment_id=PAYMENT)


def test_another_shop_s_event_is_refused_before_the_table() -> None:
    body = signed(state="other", step="", shop="s-2")
    assert parsed(body) == CallbackRefused(reason="form")


@pytest.mark.parametrize("amount", [507.5, "50750.5", "-1", "x", ""])
def test_an_amount_not_of_whole_minor_units_is_refused(amount: object) -> None:
    assert parsed(signed(amount=amount)) == OF_THE_ORDER


@pytest.mark.parametrize("currency", ["EUR", "Eur", "xts", ""])
def test_a_currency_not_as_the_agent_writes_it_is_refused(currency: str) -> None:
    assert parsed(signed(currency=currency)) == OF_THE_ORDER


@pytest.mark.parametrize("path", ["data", "step"])
def test_a_nested_field_not_there_confirms_nothing(path: str) -> None:
    """Every column is under the signature: without one there is none."""
    body = json.loads(signed())
    if path == "data":
        body["data"] = "x"
    else:
        del body["data"]["step"]
    assert parsed(json.dumps(body).encode()) == CallbackRefused(reason="unconfirmed")


# -- the rows ------------------------------------------------------------------------


def test_the_first_row_that_matches_is_taken() -> None:
    file = AgentFile.model_validate(agent_document())
    assert outcome_row(file, {"state": "done", "step": "paid"}) == 0
    assert outcome_row(file, {"state": "done", "step": "wait"}) == 1
    assert outcome_row(file, {"state": "open", "step": "paid"}) == 2


def test_a_column_with_no_value_matches_no_row_that_names_it() -> None:
    file = AgentFile.model_validate(agent_document())
    assert outcome_row(file, {"state": "done", "step": None}) is None
    assert outcome_row(file, {"state": None, "step": "paid"}) is None
    assert outcome_row(file, {"state": "gone", "step": None}) == 3


# -- a source of a policy (DM-372) ----------------------------------------------------


@pytest.mark.parametrize(
    ("source", "host", "taken"),
    [
        ("https://js.zz.example", "js.zz.example", True),
        ("https://js.zz.example", "a.js.zz.example", False),
        ("https://*.js.zz.example", "a.js.zz.example", True),
        ("https://*.js.zz.example", "js.zz.example", False),
        ("https://*.js.zz.example", "ajs.zz.example", False),
        ("*", "js.zz.example", False),
    ],
)
def test_a_source_takes_a_host(source: str, host: str, taken: bool) -> None:
    assert of_source(source, host) is taken
