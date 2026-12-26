"""Stripe given by data (DM-372): its requests as they go, its events and
sessions as they come, by the package of its tests; then the server's path.

No answer here was recorded from the agent: every body is put together by its
documentation (the letters of ``stripe.yaml``). The agent is a stand-in on the
wire -- nothing leaves the test. Every key is invented. The signatures are made
here by ``hmac`` itself, apart from the bricks, and one is written out."""

import asyncio
import hashlib
import hmac
import json
import shutil
import uuid
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final
from urllib.parse import parse_qsl

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from starlette.types import ASGIApp

import app.main as main
from app.agents.bricks import adapter as module
from app.agents.bricks.adapter import Agent
from app.agents.bricks.form import AgentFile
from app.agents.bricks.money import FormError
from app.agents.interface import (
    CallbackRefused,
    Connection,
    NotAsked,
    NotOurs,
    Ordered,
    OrderOdd,
    PageAction,
    PaymentRequest,
    RawReply,
    RawRequest,
    Unknown,
    Verified,
)
from app.agents.registry import known_of
from app.configuration.loader import ConfigError, read_set
from app.database import make_engine
from app.ledger import create_invoice, create_payment
from app.main import create_app
from app.models import THREE_YEARS_S
from app.reconcile import Reconciler
from app.validate import check_package
from tests.conftest import (
    TEST_ENV,
    client_for,
    execute,
    make_settings,
    package_tariffs,
    query_scalar,
)
from tests.fakes import channel, profile, write_set
from tests.test_invoice_page import token
from tests.test_settle import AT, IAT, LATER, state
from tests.test_settle import make as make_payment

PACKAGE: Final = Path(__file__).parent / "package"
KEYS: Final = {
    "secretKey": "rk_test_velpay_invented",
    "signingSecret": "whsec_test_velpay_invented",
    "publishableKey": "pk_test_velpay_invented",
}
PARAMS: Final = {"taxCode": "txcd_10000000", "pages": {"card": "embedded"}}
PAYMENT: Final = uuid.UUID("00000000-0000-4000-8000-0000000000aa")
SESSION: Final = "cs_test_velpayInvented1"
SECRET: Final = "cs_test_velpayInvented1_secret_a1B2"  # noqa: S105 -- invented
NOW: Final = 1_798_106_401
SIGNED_AT: Final = 1_798_106_400
MOMENT: Final = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)  # 1798106400
SESSIONS: Final = "https://api.stripe.com/v1/checkout/sessions"

REQUEST: Final = PaymentRequest(
    payment_id=PAYMENT,
    charge=1_000,
    currency="USD",
    method="card",
    lang="uk",
    item_name="Поповнення",
    callback_url="https://pay.instance.test/v1/callback/c1",
    lifetime_s=1860,
    created_at=MOMENT,
)

Handler = Callable[[httpx.Request], httpx.Response]
Body = dict[str, object]


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "now", lambda: NOW)


def file_of() -> AgentFile:
    path = PACKAGE / "agents" / "stripe.yaml"
    return AgentFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def make(handler: Handler | None = None) -> tuple[Agent, list[httpx.Request]]:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if handler is None:
            pytest.fail(f"no call to the agent was planned: {request.url}")
        return handler(request)

    file = file_of()
    agent = known_of("stripe", file).agent
    connection = Connection(
        id="c1",
        params=agent.params.model_validate(PARAMS),
        secrets=agent.secrets.model_validate(KEYS),
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return Agent(file, connection, client), sent


def run(coroutine: object) -> object:
    return asyncio.run(coroutine)  # type: ignore[arg-type]


def answering(status: int, body: object) -> Handler:
    return lambda _: httpx.Response(status, json=body)


def session(**changed: object) -> Body:
    """A Checkout Session as the agent answers with it."""
    return {
        "id": SESSION,
        "object": "checkout.session",
        "amount_total": 1000,
        "client_reference_id": str(PAYMENT),
        "currency": "usd",
        "livemode": False,
        "payment_intent": None,
        "payment_status": "unpaid",
        "status": "open",
        **changed,
    }


def intent(status: str = "succeeded", charge: object = ...) -> Body:
    given = {"refunded": False, "amount_refunded": 0} if charge is ... else charge
    return {"id": "pi_1", "status": status, "latest_charge": given}


def event(kind: str, **changed: object) -> Body:
    return {"id": "evt_1", "type": kind, "data": {"object": session(**changed)}}


def signature(body: bytes, at: object = SIGNED_AT, key: str = "") -> str:
    """The ``v1`` of a body, by ``hmac`` alone."""
    secret = (key or KEYS["signingSecret"]).encode()
    return hmac.new(secret, f"{at}.".encode() + body, hashlib.sha256).hexdigest()


def signed(body: bytes, at: object = SIGNED_AT) -> dict[str, str]:
    return {"stripe-signature": f"t={at},v1={signature(body, at)}"}


def called(body: object, headers: Mapping[str, str] | None = None) -> object:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    adapter, _ = make()
    given = signed(raw) if headers is None else headers
    return run(adapter.parse_callback(RawRequest(headers=given, body=raw)))


def verified(result: str) -> Verified:
    return Verified(PAYMENT, result, 1000, "USD", SESSION)  # type: ignore[arg-type]


UNCONFIRMED: Final = CallbackRefused(reason="unconfirmed")
OF_THE_ORDER: Final = CallbackRefused(reason="form", payment_id=PAYMENT)
ODD: Final = OrderOdd(payment_id=PAYMENT)
PAID: Final = "checkout.session.completed"

CREATED: Final = {
    "mode": "payment",
    "ui_mode": "embedded_page",
    "managed_payments[enabled]": "true",
    "redirect_on_completion": "never",
    "client_reference_id": "00000000-0000-4000-8000-0000000000aa",
    "expires_at": "1798108260",
    "locale": "auto",
    "line_items[0][quantity]": "1",
    "line_items[0][price_data][currency]": "usd",
    "line_items[0][price_data][unit_amount]": "1000",
    "line_items[0][price_data][tax_behavior]": "inclusive",
    "line_items[0][price_data][product_data][name]": "Поповнення",
    "line_items[0][price_data][product_data][tax_code]": "txcd_10000000",
}


# -- the creation and its repeat ---------------------------------------------------


def _is_the_creation(call: httpx.Request) -> None:
    assert (call.method, str(call.url)) == ("POST", SESSIONS)
    assert call.headers["authorization"] == "Bearer rk_test_velpay_invented"
    assert call.headers["stripe-version"] == "2026-12-16.endive"
    assert call.headers["idempotency-key"] == "00000000-0000-4000-8000-0000000000aa"
    assert call.headers["content-type"] == "application/x-www-form-urlencoded"
    assert dict(parse_qsl(call.content.decode(), strict_parsing=True)) == CREATED


def test_the_creation_as_it_goes() -> None:
    """The nested keys, the key and the version in the headers, the tax inside
    the price, the end of the session 1860 s from the attempt's moment."""
    adapter, sent = make(answering(200, session(client_secret=SECRET)))
    assert run(adapter.create_payment(REQUEST)) == PageAction(
        kind="embedded",
        params={"key": "pk_test_velpay_invented", "session": SECRET},
        agent_order=SESSION,
    )
    (call,) = sent
    _is_the_creation(call)


def test_the_page_is_given_no_secret_of_velpay_s() -> None:
    adapter, _ = make(answering(200, session(client_secret=SECRET)))
    action = run(adapter.create_payment(REQUEST))
    assert isinstance(action, PageAction)
    shown = repr(action)
    assert "pk_test_" in shown
    assert "rk_test_" not in shown
    assert "whsec_" not in shown


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, session()),
        (200, session(client_secret=None)),
        (200, session(client_secret="")),
        (200, session(client_secret=1)),
        (200, session(client_secret=SECRET, id=None)),
        (200, session(client_secret=SECRET, id="")),
        (200, session(client_secret=SECRET, id="..")),
        (200, []),
        (400, {"error": {"type": "invalid_request_error"}}),
        (401, {"error": {"type": "invalid_request_error"}}),
        (500, {"error": {"type": "api_error"}}),
    ],
)
def test_a_creation_with_nothing_to_open_is_no_action(
    status: int, body: object
) -> None:
    adapter, _ = make(answering(status, body))
    with pytest.raises(FormError):
        run(adapter.create_payment(REQUEST))


def test_a_repeat_is_the_same_request_whenever_it_is_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Twin REPEAT: an hour later, by the clock of the adapter."""
    monkeypatch.setattr(module, "now", lambda: NOW + 3600)
    adapter, sent = make(answering(200, session()))
    assert run(adapter.repeat(REQUEST)) == Ordered(PAYMENT, SESSION)
    (call,) = sent
    _is_the_creation(call)


@pytest.mark.parametrize(
    ("status", "body", "answer"),
    [
        (400, {"error": {"type": "invalid_request_error"}}, Unknown(PAYMENT)),
        (400, {"error": {"type": "idempotency_error"}}, ODD),
        (409, {"error": {"type": "invalid_request_error"}}, ODD),
        (200, session(id=None), ODD),
    ],
)
def test_a_repeat_refused(status: int, body: object, answer: object) -> None:
    """Refused before any session -- there is no order; the key used with
    another request, or a request with it on its way -- there may be one."""
    adapter, _ = make(answering(status, body))
    assert run(adapter.repeat(REQUEST)) == answer


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, {"error": {}}),
        (400, {}),
        (400, []),
        (401, {"error": {"type": "invalid_request_error"}}),
        (403, {"error": {"type": "invalid_request_error"}}),
        (404, {"error": {"type": "invalid_request_error"}}),
        (429, {"error": {"type": "invalid_request_error"}}),
        (500, {"error": {"type": "api_error"}}),
    ],
)
def test_a_repeat_with_no_word_of_the_order_is_an_error(
    status: int, body: object
) -> None:
    adapter, _ = make(answering(status, body))
    with pytest.raises(FormError):
        run(adapter.repeat(REQUEST))


# -- the signature of an event -------------------------------------------------------

LITERAL: Final = b'{"type":"x"}'


def test_the_signature_written_out() -> None:
    """HMAC-SHA256 of ``1798106400.{"type":"x"}`` with the invented secret, by
    openssl: the event is confirmed, and it is of no payment of velpay."""
    given = "bffbc38da21b5063e3a686e46f232d2f6c04f0e03471c572747ff679c1bf03bb"
    assert signature(LITERAL) == given
    answer = called(LITERAL, {"Stripe-Signature": f"t=1798106400,v1={given}"})
    assert answer == NotOurs(reference="")


def _headers(kind: str, body: bytes) -> dict[str, str]:
    good = signature(body)
    other = signature(body, key="whsec_test_another")
    of = {
        "first of two": f"t={SIGNED_AT},v1={good},v1={other}",
        "second of two": f"t={SIGNED_AT},v1={other},v1={good}",
        "with v0 and debug entries": f"t={SIGNED_AT},v1={good},v0={other},payload=a2",
        "any order": f"v1={good},secret=whsec_*,t={SIGNED_AT}",
        "spaces": f"t={SIGNED_AT}, v1={good}",
        "another key": f"t={SIGNED_AT},v1={other}",
        "only v0": f"t={SIGNED_AT},v0={good}",
        "no v1": f"t={SIGNED_AT}",
        "no t": f"v1={good}",
        "two t": f"t={SIGNED_AT},t={SIGNED_AT},v1={good}",
        "t moved": f"t={SIGNED_AT + 1},v1={good}",
        "t of no digits": f"t=now,v1={signature(body, 'now')}",
        "upper case": f"t={SIGNED_AT},v1={good.upper()}",
        "not ascii": f"t={SIGNED_AT},v1=\xe9",
        "empty": "",
    }
    return {"stripe-signature": of[kind]}


@pytest.mark.parametrize(
    "kind",
    [
        "first of two",
        "second of two",
        "with v0 and debug entries",
        "any order",
        "spaces",
    ],
)
def test_one_signature_that_holds_is_enough(kind: str) -> None:
    body = json.dumps(event(PAID, status="complete", payment_status="paid")).encode()
    assert called(body, _headers(kind, body)) == verified("approved")


@pytest.mark.parametrize(
    "kind",
    [
        "another key",
        "only v0",
        "no v1",
        "no t",
        "two t",
        "t moved",
        "t of no digits",
        "upper case",
        "not ascii",
        "empty",
    ],
)
def test_nothing_else_confirms_an_event(kind: str) -> None:
    body = json.dumps(event(PAID, status="complete", payment_status="paid")).encode()
    assert called(body, _headers(kind, body)) == UNCONFIRMED


def test_no_header_two_headers_and_a_body_changed_confirm_nothing() -> None:
    body = json.dumps(event(PAID, status="complete", payment_status="paid")).encode()
    assert called(body, {}) == UNCONFIRMED
    twice = {"stripe-signature": signed(body)["stripe-signature"]}
    assert (
        called(body, {**twice, "Stripe-Signature": twice["stripe-signature"]})
        == UNCONFIRMED
    )
    assert called(body + b" ", signed(body)) == UNCONFIRMED
    assert called(b"", {"stripe-signature": ""}) == UNCONFIRMED


@pytest.mark.parametrize("body", [b"", b"x", b"[]", b'"x"', b"\xff\xfe", b"[" * 9000])
def test_a_body_signed_that_is_no_object_confirms_nothing(body: bytes) -> None:
    assert called(body, signed(body)) == UNCONFIRMED


@pytest.mark.parametrize(
    ("late", "taken"),
    [
        (0, True),
        (300, True),
        (-300, True),
        (301, False),
        (-301, False),
        (86_400, False),
    ],
)
def test_a_moment_too_far_from_now_is_refused_either_way(
    late: int, taken: bool
) -> None:
    body = json.dumps(event(PAID, status="complete", payment_status="paid")).encode()
    answer = called(body, signed(body, NOW - late))
    assert answer == (verified("approved") if taken else UNCONFIRMED)


def test_every_signature_is_compared_in_constant_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one mutant no outcome kills -- ``==`` for ``compare_digest`` -- is
    held by the call: each signature given goes through it."""
    seen: list[str] = []
    real = hmac.compare_digest

    def watched(wanted: str, given: str) -> bool:
        seen.append(given)
        return real(wanted, given)

    monkeypatch.setattr(hmac, "compare_digest", watched)
    body = json.dumps(event(PAID, status="complete", payment_status="paid")).encode()
    good = signature(body)
    called(body, {"stripe-signature": f"t={SIGNED_AT},v1={good},v1=x,v1=y"})
    assert seen == [good, "x", "y"]


# -- the events ----------------------------------------------------------------------

SLOW: Final = "checkout.session.async_payment_"


@pytest.mark.parametrize(
    ("kind", "payment", "result"),
    [
        (PAID, "paid", "approved"),
        (PAID, "unpaid", "pending"),
        (f"{SLOW}succeeded", "paid", "approved"),
        (f"{SLOW}failed", "unpaid", "declined"),
        ("checkout.session.expired", "unpaid", "expired"),
    ],
)
def test_an_event_of_a_session(kind: str, payment: str, result: str) -> None:
    assert called(event(kind, payment_status=payment)) == verified(result)


@pytest.mark.parametrize(
    ("kind", "payment"),
    [
        (PAID, "no_payment_required"),
        (f"{SLOW}succeeded", "unpaid"),
        (f"{SLOW}failed", "paid"),
        ("checkout.session.expired", "paid"),
        ("checkout.session.other", "paid"),
        ("CHECKOUT.SESSION.COMPLETED", "paid"),
    ],
)
def test_an_event_of_ours_with_no_row_is_of_no_form(kind: str, payment: str) -> None:
    assert called(event(kind, payment_status=payment)) == OF_THE_ORDER


def test_a_nested_field_not_there_matches_no_row() -> None:
    """The whole body is signed, so the signature holds without the field: no
    row takes it (item 8 of the card), and nothing stands for it."""
    body = event(PAID)
    del body["data"]["object"]["payment_status"]  # type: ignore[index]
    assert called(body) == OF_THE_ORDER


@pytest.mark.parametrize("field", ["amount_total", "currency", "id"])
def test_an_event_without_its_money_or_its_order_is_refused(field: str) -> None:
    body = event(PAID, payment_status="paid")
    del body["data"]["object"][field]  # type: ignore[index]
    assert called(body) == OF_THE_ORDER


@pytest.mark.parametrize(
    "changed",
    [{"amount_total": "10.50"}, {"amount_total": -1}, {"currency": "USD"}],
)
def test_money_not_as_the_agent_writes_it_is_refused(changed: Body) -> None:
    assert called(event(PAID, payment_status="paid", **changed)) == OF_THE_ORDER


@pytest.mark.parametrize(
    ("kind", "thing"),
    [
        ("charge.refunded", {"id": "ch_1", "refunded": True}),
        ("refund.created", {"id": "re_1", "status": "succeeded"}),
        ("refund.updated", {"id": "re_1"}),
        ("refund.failed", {"id": "re_1"}),
        ("payment_intent.succeeded", {"id": "pi_1"}),
        (PAID, session(client_reference_id=None, payment_status="paid")),
        (PAID, session(client_reference_id="order-7", payment_status="paid")),
        # a refund is never of the money table, whatever reference it holds
        ("charge.refunded", session(payment_status="paid")),
    ],
)
def test_an_event_of_no_payment_of_velpay_is_taken(kind: str, thing: object) -> None:
    answer = called({"id": "evt_1", "type": kind, "data": {"object": thing}})
    assert isinstance(answer, NotOurs)


def test_the_reply_is_2xx_with_no_body() -> None:
    adapter, _ = make()
    for verdict in (verified("approved"), NotOurs(reference="")):
        assert run(adapter.callback_reply(verdict)) == RawReply(200, {}, b"")


# -- the session asked for -------------------------------------------------------------


def asked(status: int, body: object) -> object:
    adapter, _ = make(answering(status, body))
    return run(adapter.status(PAYMENT, SESSION))


def test_the_question_as_it_goes() -> None:
    adapter, sent = make(answering(200, session()))
    assert run(adapter.status(PAYMENT, SESSION)) == verified("pending")
    (call,) = sent
    assert call.method == "GET"
    assert call.url.copy_with(query=None) == f"{SESSIONS}/cs_test_velpayInvented1"
    assert dict(call.url.params) == {"expand[]": "payment_intent.latest_charge"}
    assert call.headers["authorization"] == "Bearer rk_test_velpay_invented"
    assert call.headers["stripe-version"] == "2026-12-16.endive"
    assert "idempotency-key" not in call.headers
    assert call.content == b""


def test_an_order_with_no_id_is_not_asked() -> None:
    adapter, sent = make()
    assert run(adapter.status(PAYMENT)) == NotAsked(payment_id=PAYMENT)
    assert sent == []


BACK: Final = {"refunded": True, "amount_refunded": 1000}
PART: Final = {"refunded": False, "amount_refunded": 400}


@pytest.mark.parametrize(
    ("status", "payment", "given", "result"),
    [
        ("open", "unpaid", None, "pending"),
        ("open", "unpaid", intent("requires_payment_method", None), "pending"),
        ("complete", "paid", intent(), "approved"),
        ("complete", "paid", intent(charge=BACK), "declined"),
        ("complete", "unpaid", intent("processing", None), "pending"),
        ("complete", "unpaid", intent("requires_payment_method"), "declined"),
        ("expired", "unpaid", None, "expired"),
    ],
)
def test_a_session_comes_to(
    status: str, payment: str, given: object, result: str
) -> None:
    body = session(status=status, payment_status=payment, payment_intent=given)
    assert asked(200, body) == verified(result)


@pytest.mark.parametrize(
    ("status", "payment", "given"),
    [
        # paid, and the refund not known: neither paid nor refused (DM-288)
        ("complete", "paid", intent(charge=PART)),
        ("complete", "paid", "pi_1"),
        ("complete", "paid", None),
        ("complete", "paid", intent(charge=None)),
        ("complete", "paid", intent(charge="ch_1")),
        ("complete", "paid", intent(charge={"refunded": False})),
        ("complete", "paid", intent(charge={"amount_refunded": 0})),
        ("complete", "paid", intent(charge={"refunded": None, "amount_refunded": 0})),
        ("complete", "unpaid", intent("succeeded")),
        ("complete", "unpaid", None),
        ("complete", "no_payment_required", intent()),
        ("expired", "paid", intent()),
        ("open", "paid", intent()),
        ("new", "unpaid", None),
        (None, "unpaid", None),
    ],
)
def test_a_session_of_no_row_is_odd(
    status: object, payment: str, given: object
) -> None:
    body = session(status=status, payment_status=payment, payment_intent=given)
    assert asked(200, body) == ODD


def test_not_found_of_an_id_the_agent_gave_is_odd() -> None:
    """Another account's key, or another mode's: ``Unknown`` would close a
    payment that may be paid (TZ 10.9; the gate of DM-372)."""
    missing = {"error": {"code": "resource_missing", "type": "invalid_request_error"}}
    assert asked(404, missing) == ODD


@pytest.mark.parametrize("status", [400, 401, 402, 403, 409, 429, 500, 503])
def test_another_http_status_is_no_answer(status: int) -> None:
    with pytest.raises(FormError):
        asked(status, session())


@pytest.mark.parametrize(
    "changed",
    [
        {"id": "cs_test_another"},
        {"id": None},
        {"client_reference_id": "00000000-0000-4000-8000-0000000000ab"},
        {"client_reference_id": None},
    ],
)
def test_an_answer_of_another_order_is_odd(changed: Body) -> None:
    assert asked(200, session(**changed)) == ODD
    assert asked(200, {}) == ODD


def test_the_probe_asks_of_an_id_no_order_has() -> None:
    adapter, sent = make(answering(404, {"error": {}}))
    assert run(adapter.probe()) is None
    assert sent[0].url.path == "/v1/checkout/sessions/cs_velpay_probe"


@pytest.mark.parametrize("status", [200, 401, 403, 429, 500])
def test_any_other_answer_to_the_probe_is_no_health(status: int) -> None:
    adapter, _ = make(answering(status, session()))
    with pytest.raises(FormError):
        run(adapter.probe())


# -- the package ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seconds", "sound"),
    [(1859, False), (1860, True), (86_400, True), (86_401, False)],
)
def test_a_session_lives_as_long_as_the_agent_lets_it(
    tmp_path: Path, seconds: int, sound: bool
) -> None:
    """[S] ``expires_at``: 30 minutes to 24 hours from the creation (DM-409).
    A minute over the least: the core counts it before the call."""
    root = agent_set(tmp_path)
    path = root / "connections.yaml"
    document = yaml.safe_load(path.read_text())
    for each in document["connections"].values():
        each["attempt"]["lifetime_s"] = seconds
    path.write_text(yaml.safe_dump(document))
    assert (check_package(root) == 0) is sound


def agent_set(root: Path) -> Path:
    write_set(
        root,
        {
            "c1": {
                "type": "stripe",
                "enabled": True,
                "params": PARAMS,
                "health": {"failures": 3, "retry_s": 30},
                "attempt": {"lifetime_s": 1860, "per_minute": 60},
                "reconcile": {"first_s": 60, "every_s": 120},
            }
        },
        {"p1": profile(channel(method="card"), currency="USD")},
    )
    shutil.copytree(PACKAGE / "agents", root / "agents")
    return root


def test_the_package_of_the_agent_passes_the_check(tmp_path: Path) -> None:
    assert check_package(agent_set(tmp_path)) == 0


def test_the_samples_say_they_were_not_recorded() -> None:
    path = PACKAGE / "agents" / "stripe.samples.yaml"
    given = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert {sample["source"] for sample in given["samples"]} == {"documented"}
    assert [s["verdict"] for s in given["samples"]].count("approved") == 3
    assert given["secrets"] == KEYS


@pytest.mark.parametrize(
    ("was", "now"),
    [
        (
            "payment: unpaid }\n      then: pending",
            "payment: unpaid }\n      then: approved",
        ),
        ('refunded: "false", returned: "0" }', 'refunded: "false" }'),
        (
            'refunded: "true" }\n      then: declined',
            'refunded: "true" }\n      then: approved',
        ),
        ("hash: sha256", "hash: md5"),
        ('separator: "."', 'separator: ":"'),
        ("kind: minor", "kind: decimal"),
        ("tolerance_s: 300", "tolerance_s: 0"),
        ("header: Stripe-Signature", "header: Signature"),
        ("key_hosts: [api.stripe.com]", "key_hosts: [files.stripe.com]"),
        ("key: publishableKey", "key: secretKey"),
        ("key: publishableKey", "key: signingSecret"),
    ],
)
def test_a_misprint_in_the_file_is_refused(tmp_path: Path, was: str, now: str) -> None:
    root = agent_set(tmp_path)
    path = root / "agents" / "stripe.yaml"
    given = path.read_text(encoding="utf-8")
    assert was in given
    path.write_text(given.replace(was, now, 1), encoding="utf-8")
    with pytest.raises(ConfigError, match=r"agents/stripe\."):
        read_set(root, {})


# -- on the server's path --------------------------------------------------------------


class Wire:
    """The agent's side: ``answers`` by method, each a status and a body; the
    GETs wait for ``free`` where a test holds them."""

    def __init__(self) -> None:
        self.sent: list[httpx.Request] = []
        self.answers: dict[str, tuple[int, object]] = {}
        self.asked = asyncio.Event()
        self.free = asyncio.Event()
        self.free.set()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        self.asked.set()
        await self.free.wait()
        status, body = self.answers[request.method]
        return httpx.Response(status, json=body)


@pytest.fixture
def agent(monkeypatch: pytest.MonkeyPatch) -> Iterator[Wire]:
    made = Wire()
    monkeypatch.setattr(
        main,
        "HttpClient",
        lambda **how: httpx.AsyncClient(transport=httpx.MockTransport(made), **how),
    )
    yield made


def make_app(root: Path, url: str, now: datetime) -> ASGIApp:
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(agent_set(root)),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps({"c1": KEYS}),
        }
    )
    return create_app(settings, url, clock=lambda: now)


@pytest.fixture
def client(
    tmp_path: Path,
    migrated_db: str,
    agent: Wire,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    """No reconciliation of its own: each question is the test's."""

    async def idle(_: Reconciler) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(Reconciler, "run", idle)
    yield from client_for(make_app(tmp_path / "set", migrated_db, LATER))


def choose(client: TestClient) -> tuple[int, Body]:
    found = client.post(
        "/v1/page/payment", json={"token": token(currency="USD"), "channel": "card"}
    )
    return found.status_code, found.json()


def test_the_page_gets_the_form_and_the_second_ask_the_same_one(
    client: TestClient, agent: Wire, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The page asks twice: one order at the agent, one payment, the same key
    of the attempt (DM-372; changed by DM-411: the page is not given what
    opens the form). The document of the form asks by the key, as often as it
    is loaded, and is given it -- and none of the two is in a line of the
    log."""
    agent.answers["POST"] = (200, session(client_secret=SECRET))
    with caplog.at_level("DEBUG"):
        first, second = choose(client), choose(client)
    assert first[0] == 200
    assert second == first
    action: dict[str, dict[str, str]] = first[1]["action"]  # type: ignore[assignment]
    key = action["params"]["attempt"]
    assert action == {"kind": "embedded", "url": None, "params": {"attempt": key}}
    with caplog.at_level("DEBUG"):
        for _ in range(2):
            form = client.post(
                "/v1/page/attempt", json={"attempt": key, "channel": "card"}
            )
            assert (form.status_code, form.json()) == (
                200,
                {"params": {"key": "pk_test_velpay_invented", "session": SECRET}},
            )
    assert len(agent.sent) == 1
    assert query_scalar(migrated_db, "SELECT count(*) FROM payments") == 1
    assert query_scalar(migrated_db, "SELECT agent_order FROM payments") == SESSION
    shown = "\n".join(
        record.getMessage() + str(record.__dict__.get("ctx"))
        for record in caplog.records
    )
    assert SESSION in shown
    for hidden in (SECRET, key, *KEYS.values()):
        assert hidden not in shown


def test_two_presses_at_once_are_one_order(
    tmp_path: Path, migrated_db: str, agent: Wire
) -> None:
    """Two POSTs of one channel: the second finds the first at its call and is
    told so; the agent has one session."""
    app = make_app(tmp_path / "set", migrated_db, LATER)
    agent.answers["POST"] = (200, session(client_secret=SECRET))
    agent.free.clear()

    async def go() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            body = {"token": token(currency="USD"), "channel": "card"}
            first = asyncio.create_task(c.post("/v1/page/payment", json=body))
            await agent.asked.wait()
            second = await c.post("/v1/page/payment", json=body)
            agent.free.set()
            return [await first, second]

    try:
        first, second = asyncio.run(go())
    finally:
        asyncio.run(_inside(app).state.page.engine.dispose())  # type: ignore[attr-defined]
    assert (first.status_code, second.status_code) == (200, 422)
    assert second.json()["code"] == "attempt_open"
    assert len(agent.sent) == 1
    assert query_scalar(migrated_db, "SELECT count(*) FROM payments") == 1


@pytest.mark.parametrize(
    ("status", "body"),
    [(200, session()), (400, {"error": {}}), (401, {"error": {}})],
)
def test_a_creation_refused_is_agent_unavailable(
    client: TestClient, agent: Wire, status: int, body: object
) -> None:
    agent.answers["POST"] = (status, body)
    assert choose(client) == (422, {"code": "agent_unavailable"})


def _inside(app: object) -> object:
    """The ``FastAPI`` object under the middlewares of the factory."""
    while not hasattr(app, "state"):
        app = app.app  # type: ignore[attr-defined]
    return app


def own(ident: uuid.UUID, **changed: object) -> Body:
    """The agent's session of a payment of ``tests.test_settle``."""
    return session(
        client_reference_id=str(ident), amount_total=50_750, currency="eur", **changed
    )


def bring(kind: str, thing: Body) -> tuple[bytes, dict[str, str]]:
    body = json.dumps({"id": "evt_1", "type": kind, "data": {"object": thing}}).encode()
    return body, signed(body, NOW)


ORDERED: Final = "UPDATE payments SET agent_order = 'cs_test_velpayInvented1'"


def _with_order(url: str, status: str = "pending") -> uuid.UUID:
    """A payment of ``tests.test_settle`` whose session is known."""
    ident = make_payment(url, status)
    execute(url, ORDERED)
    return ident


def test_an_event_moves_the_payment_and_a_refund_after_it_does_not(
    client: TestClient, agent: Wire, migrated_db: str
) -> None:
    ident = _with_order(migrated_db)
    paid = own(ident, payment_status="paid")
    for body, headers in (
        bring(PAID, paid),
        bring(PAID, paid),
        bring("charge.refunded", {"id": "ch_1", "refunded": True}),
    ):
        answer = client.post("/v1/callback/c1", content=body, headers=headers)
        assert (answer.status_code, answer.content) == (200, b"")
    after = state(migrated_db)
    assert after["journal"] == ["payment:pending>approved", "invoice:open>paid"]
    assert agent.sent == []


@pytest.mark.parametrize("kind", ["unsigned", "nested", "another order", "old"])
def test_an_event_not_taken_moves_nothing_and_is_not_2xx(
    client: TestClient, migrated_db: str, kind: str
) -> None:
    """``nested``: signed whole, ``payment_status`` not there -- by the wire
    (item 8 of the card)."""
    ident = _with_order(migrated_db)
    paid = own(ident, payment_status="paid")
    if kind == "nested":
        del paid["payment_status"]
    if kind == "another order":
        paid["id"] = "cs_test_another"
    body, headers = bring(PAID, paid)
    if kind == "unsigned":
        headers = {}
    if kind == "old":
        headers = signed(body, NOW - 3600)
    answer = client.post("/v1/callback/c1", content=body, headers=headers)
    assert answer.status_code >= 400
    assert state(migrated_db)["journal"] == []


def test_paid_late_and_given_back_is_no_payment(
    client: TestClient, agent: Wire, migrated_db: str
) -> None:
    """DM-288: ``approved`` over an unpaid end is asked again, and the session
    still says ``paid`` -- the charge says it went back."""
    ident = _with_order(migrated_db, "expired")
    paid = own(ident, status="complete", payment_status="paid")
    agent.answers["GET"] = (200, {**paid, "payment_intent": intent(charge=BACK)})
    body, headers = bring(PAID, paid)
    answer = client.post("/v1/callback/c1", content=body, headers=headers)
    assert answer.status_code == 200
    assert len(agent.sent) == 1
    assert state(migrated_db)["payment"] == "expired"


def test_the_pair_paid_late_and_kept_is_a_payment(
    client: TestClient, agent: Wire, migrated_db: str
) -> None:
    ident = _with_order(migrated_db, "expired")
    paid = own(ident, status="complete", payment_status="paid")
    agent.answers["GET"] = (200, {**paid, "payment_intent": intent()})
    body, headers = bring(PAID, paid)
    client.post("/v1/callback/c1", content=body, headers=headers)
    assert state(migrated_db)["payment"] == "approved"


def test_the_log_shows_no_person_and_no_receipt(
    client: TestClient, agent: Wire, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The charge asked for brings who paid and the page of the receipt (TZ
    10.13): the test server's raw body has the fields of a person hidden, the
    addresses and the secret of the form taken out."""
    ident = _with_order(migrated_db, "expired")
    charge = {
        "refunded": False,
        "amount_refunded": 0,
        "billing_details": {"email": "payer@example.com", "name": "Olena Test"},
        "payment_method_details": {"card": {"last4": "4242"}},
        "receipt_email": "payer@example.com",
        "receipt_number": "R-77",
        "receipt_url": "https://pay.stripe.com/receipts/r-77",
    }
    paid = own(ident, status="complete", payment_status="paid", client_secret=SECRET)
    person = {"email": "payer@example.com", "phone": "+380501112233"}
    paid = {**paid, "customer_details": person, "customer_email": "payer@example.com"}
    agent.answers["GET"] = (200, {**paid, "payment_intent": intent(charge=charge)})
    body, headers = bring(PAID, paid)
    with caplog.at_level("DEBUG"):
        client.post("/v1/callback/c1", content=body, headers=headers)
    assert state(migrated_db)["payment"] == "approved"
    shown = "\n".join(str(record.__dict__) for record in caplog.records)
    assert "amount_refunded" in shown  # the pair: the raw body is there
    for hidden in ("payer@", "Olena", "4242", "R-77", "receipts/", "+380", SECRET):
        assert hidden not in shown, hidden


# -- the races of the line ----------------------------------------------------------


async def _waiting(watch: AsyncConnection, count: int) -> None:
    """Until ``count`` backends wait for a lock of the test's; each look is a
    transaction of its own."""
    statement = text(
        "SELECT count(*) FROM pg_stat_activity WHERE datname ="
        " current_database() AND wait_event_type = 'Lock'"
    )
    for _ in range(500):
        waits = (await watch.execute(statement)).scalar_one()
        await watch.rollback()
        if waits >= count:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the two did not come to the invoice")


def _race(
    app: ASGIApp,
    url: str,
    agent: Wire,
    event_: tuple[bytes, dict[str, str]],
    first: str = "event",
) -> int:
    """The reconciliation holds the agent's answer, the event comes with it;
    both wait for the invoice, held by the test, then go. ``first`` -- who is in
    the queue of the invoice first: the other comes when it is seen waiting, so
    the order is the test's, not the machine's (DM-425)."""
    page = _inside(app).state.page  # type: ignore[attr-defined]
    agent.free.clear()
    body, headers = event_

    async def go() -> int:
        engine = make_engine(url)
        reconciler = Reconciler(
            page.engine, page.connections, page.active, lambda: LATER
        )
        transport = httpx.ASGITransport(app=app)
        try:
            async with (
                engine.connect() as hold,
                engine.connect() as watch,
                httpx.AsyncClient(transport=transport, base_url="http://t") as client,
            ):
                step = asyncio.create_task(reconciler.reconcile())
                await agent.asked.wait()
                await hold.execute(text("SELECT 1 FROM invoices FOR UPDATE"))
                sent = client.post("/v1/callback/c1", content=body, headers=headers)
                if first == "event":
                    call = asyncio.create_task(sent)
                    await _waiting(watch, 1)
                    agent.free.set()
                else:
                    agent.free.set()
                    await _waiting(watch, 1)
                    call = asyncio.create_task(sent)
                await _waiting(watch, 2)
                await hold.rollback()
                await step
                return (await call).status_code
        finally:
            await engine.dispose()
            await page.engine.dispose()

    return asyncio.run(go())


@pytest.mark.parametrize("first", ["event", "reconciliation"])
def test_the_event_paid_against_the_answer_expired_is_one_end(
    tmp_path: Path, migrated_db: str, agent: Wire, first: str
) -> None:
    """Whoever is first at the invoice: with the event second, ``approved``
    over an unpaid end is asked of the agent again, who then says ``paid``.

    Changed by DM-425: each order is a run of its own, and the page's clock is a
    second later than the reconciliation's. The order was the machine's, one
    moment was both clocks', and the event second -- some 2% of the runs --
    asked the agent at the very moment of the end, not after it."""
    ident = _with_order(migrated_db)
    paid = own(ident, status="complete", payment_status="paid", payment_intent=intent())
    given = iter([own(ident, status="expired")])

    async def answers(request: httpx.Request) -> httpx.Response:
        agent.sent.append(request)
        agent.asked.set()
        body = next(given, paid)
        await agent.free.wait()
        return httpx.Response(200, json=body)

    app = make_app(tmp_path / "set", migrated_db, LATER + timedelta(seconds=1))
    page = _inside(app).state.page  # type: ignore[attr-defined]
    client = httpx.AsyncClient(transport=httpx.MockTransport(answers))
    for health in page.connections._health.values():
        health.adapter._client = client
    assert _race(app, migrated_db, agent, bring(PAID, paid), first) == 200
    after = state(migrated_db)
    assert (after["payment"], after["invoice"]) == ("approved", "paid")
    facts = [fact for fact, _ in after["facts"]]  # type: ignore[attr-defined]
    ends = {"event": [], "reconciliation": ["invoice.attempt_failed"]}[first]
    assert facts == [*ends, "invoice.paid"]


async def _lost(url: str) -> uuid.UUID:
    """A payment whose creation the agent took and the database did not keep:
    ``created``, its request kept, no id of the session."""
    engine = make_engine(url)
    try:
        async with engine.begin() as conn:
            invoice = await create_invoice(
                conn,
                key="k-1",
                v=1,
                amount=50_000,
                currency="EUR",
                lang="en",
                iat=IAT,
                exp=IAT + THREE_YEARS_S,
                status="open",
                at=AT,
            )
            assert invoice is not None
            return await create_payment(
                conn,
                invoice_id=invoice,
                channel="card",
                connection="c1",
                charge=50_750,
                fee=750,
                currency="EUR",
                at=AT,
                request={
                    "method": "card",
                    "lang": "en",
                    "item_name": "x",
                    "callback_url": "https://t/v1/callback/c1",
                    "lifetime_s": 1860,
                },
            )
    finally:
        await engine.dispose()


def test_the_event_against_the_repeat_that_brings_the_id(
    tmp_path: Path, migrated_db: str, agent: Wire
) -> None:
    """The id lost with the answer to the creation: the reconciliation has it
    repeated and keeps the id while the event moves the payment. One end, one
    fact, the id kept, no deadlock."""
    ident = asyncio.run(_lost(migrated_db))
    paid = own(ident, status="complete", payment_status="paid", payment_intent=intent())
    agent.answers = {"POST": (200, paid), "GET": (200, paid)}
    app = make_app(tmp_path / "set", migrated_db, LATER)
    assert _race(app, migrated_db, agent, bring(PAID, paid)) == 200
    after = state(migrated_db)
    assert after["journal"] == [
        "payment:created>pending",
        "payment:pending>approved",
        "invoice:open>paid",
    ]
    assert [f[0] for f in after["facts"]] == ["invoice.paid"]  # type: ignore[attr-defined]
    assert query_scalar(migrated_db, "SELECT agent_order FROM payments") == SESSION


def test_a_wrong_account_s_key_closes_no_payment(
    tmp_path: Path, migrated_db: str, agent: Wire
) -> None:
    """Every session "not found", long past the term: the payment stays."""
    _with_order(migrated_db)
    agent.answers["GET"] = (404, {"error": {"type": "invalid_request_error"}})
    app = make_app(tmp_path / "set", migrated_db, LATER)
    page = _inside(app).state.page  # type: ignore[attr-defined]
    late = LATER + timedelta(days=1)

    async def go() -> None:
        reconciler = Reconciler(
            page.engine, page.connections, page.active, lambda: late
        )
        await reconciler.reconcile()
        await page.engine.dispose()

    asyncio.run(go())
    # the question, and the probe that tells one odd order from the agent's form
    assert [call.url.path.rsplit("/", 1)[1] for call in agent.sent] == [
        SESSION,
        "cs_velpay_probe",
    ]
    assert state(migrated_db)["payment"] == "pending"
