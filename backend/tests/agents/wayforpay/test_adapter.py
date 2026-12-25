"""WayForPay as data on the bricks (DM-371; the adapter of DM-262), on the forms
of the agent's documentation, saved as files on 2026-12-09:

* [P] "Accept payment (Purchase)", wiki.wayforpay.com/en/view/852102;
* [C] "Codes of responses", wiki.wayforpay.com/en/view/852131;
* [S] "Checking of payment status (Check Status)",
  wiki.wayforpay.com/en/view/852117;
* [T] "Тестові реквізити", wiki.wayforpay.com/view/852472 -- the public test
  merchant ``test_merch_n1`` and its secret, the one secret a fixture may
  hold (par0 13).

No call goes to the agent: the core's client gets a ``httpx.MockTransport``.
Every signature expected is a literal computed apart by
``openssl dgst -md5 -hmac`` of the string written beside it -- never by the
adapter's own function.

Changed by DM-371: the agent is made of its file
(``package/agents/wayforpay.yaml``) by the registry, no longer a module of
velpay; every value expected is the literal it was.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import shutil
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Final
from urllib.parse import parse_qs

import httpx
import pytest
import yaml
from pydantic import ValidationError

from app.agents.bricks import adapter as module
from app.agents.bricks.adapter import Agent
from app.agents.bricks.form import AgentFile
from app.agents.bricks.money import FormError, from_agent, to_agent
from app.agents.bricks.signature import sign
from app.agents.interface import (
    TRACE,
    CallbackRefused,
    Connection,
    NotOurs,
    OrderOdd,
    PageAction,
    PaymentRequest,
    RawReply,
    RawRequest,
    Trace,
    Unknown,
    Verified,
)
from app.agents.registry import known_of
from tests.fakes import write_set
from tests.test_settle import apply
from tests.test_settle import make as make_payment

KEY: Final = "flk3409refn54t54t*FNJRET"  # [T], the public test merchant
ACCOUNT: Final = "test_merch_n1"  # [T]
DOMAIN: Final = "www.market.ua"  # [P], the example of Purchase
PAYMENT: Final = uuid.UUID("00000000-0000-4000-8000-000000000001")
REF: Final = str(PAYMENT)
NOW: Final = 1_765_000_000
PAGE: Final = (
    "https://secure.wayforpay.com/page?vkh=5f6204b5-8300-4cfb-851b-749822d1dba8"
)
PAGES: Final = {
    "card": "frame",
    "qr": "frame",
    "apple_pay": "external",
    "google_pay": "external",
}

PACKAGE: Final = Path(__file__).parent / "package"
"""The agent as the configuration package carries it."""
FILE: Final = AgentFile.model_validate(
    yaml.safe_load((PACKAGE / "agents/wayforpay.yaml").read_text(encoding="utf-8"))
)
KNOWN: Final = known_of("wayforpay", FILE)
AGENT_TYPE: Final = KNOWN.agent
Params: Final = AGENT_TYPE.params
Secrets: Final = AGENT_TYPE.secrets


def agent_set(
    root: Path, connections: dict[str, object], profiles: dict[str, object]
) -> Path:
    """A package with the file of the agent and its samples in it."""
    shutil.copytree(PACKAGE / "agents", root / "agents", dirs_exist_ok=True)
    return write_set(root, connections, profiles)


Handler = Callable[[httpx.Request], httpx.Response]


def params(**changed: object) -> dict[str, object]:
    return {
        "merchantAccount": ACCOUNT,
        "merchantDomainName": DOMAIN,
        "pages": dict(PAGES),
        **changed,
    }


def make(handler: Handler | None = None) -> tuple[Agent, list[httpx.Request]]:
    """The adapter of the test merchant and the requests it sent."""
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if handler is None:
            pytest.fail(f"no call to the agent was planned: {request.url}")
        return handler(request)

    connection = Connection(
        id="c1",
        params=Params.model_validate(params()),
        secrets=Secrets.model_validate({"merchantSecretKey": KEY}),
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    return Agent(FILE, connection, client), sent


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "now", lambda: NOW)


def request(**changed: object) -> PaymentRequest:
    fields: dict[str, object] = {
        "payment_id": PAYMENT,
        "charge": 50_750,
        "currency": "UAH",
        "method": "card",
        "lang": "uk-UA",
        "item_name": "Balance top-up",
        "callback_url": "https://pay.instance.test/v1/callback/c1",
        "lifetime_s": 900,
        "created_at": datetime(2026, 12, 9, 10, 0, tzinfo=UTC),
        **changed,
    }
    return PaymentRequest(**fields)  # type: ignore[arg-type]


def offline(url: str = PAGE, status: int = 200) -> Handler:
    """[P], "To implement payments in the mobile application"."""
    return lambda _: httpx.Response(status, json={"url": url})


def signed_by_hand(*parts: str, key: str = KEY) -> str:
    """The rule of [P] written apart from the adapter: HMAC_MD5, ``;``, UTF-8."""
    return hmac.new(key.encode(), ";".join(parts).encode(), hashlib.md5).hexdigest()


def callback(**changed: object) -> dict[str, object]:
    """A callback of [P] ("An example of request on serviceUrl") with the
    test merchant's values, its signature by the rule of [P]."""
    body: dict[str, object] = {
        "merchantAccount": ACCOUNT,
        "orderReference": REF,
        "amount": Decimal("507.5"),
        "currency": "UAH",
        "authCode": "541963",
        "email": "client@mail.ua",
        "phone": "380501234567",
        "createdDate": 12345678,
        "processingDate": 12345678,
        "cardPan": "41****8217",
        "cardType": "visa",
        "issuerBankCountry": "980",
        "issuerBankName": "Privatbank",
        "recToken": "",
        "transactionStatus": "Approved",
        "reason": "ok",
        "reasonCode": "1100",
        "fee": 0,
        "paymentSystem": "card",
        **changed,
    }
    if "merchantSignature" not in changed:
        body["merchantSignature"] = signed_by_hand(
            *(
                str(body[name])
                for name in (
                    "merchantAccount",
                    "orderReference",
                    "amount",
                    "currency",
                    "authCode",
                    "cardPan",
                    "transactionStatus",
                    "reasonCode",
                )
            )
        )
    return body


def raw(body: dict[str, object] | bytes) -> RawRequest:
    data = body if isinstance(body, bytes) else _dumps(body).encode()
    return RawRequest(headers={"content-type": "application/json"}, body=data)


def _dumps(body: dict[str, object]) -> str:
    """JSON with each ``Decimal`` written as its own text, as the agent does."""
    text = json.dumps(
        {k: (f"@@{v}@@" if isinstance(v, Decimal) else v) for k, v in body.items()}
    )
    return text.replace('"@@', "").replace('@@"', "")


def run(coroutine: object) -> object:
    return asyncio.run(coroutine)  # type: ignore[arg-type]


# -- the signature ------------------------------------------------------------------


def test_the_base_line_of_the_example_of_purchase_and_its_hmac() -> None:
    """[P], "Requests authentication": the documented base line, HMAC_MD5
    with the key of its PHP example. The page's own hash of it,
    ``b95932786cbe243a76b014846b63fe92``, is not its HMAC (KNOWN CEILING of
    the adapter): this literal is openssl's."""
    parts = [
        "test_merchant",
        "www.market.ua",
        "DH783023",
        "1415379863",
        "1547.36",
        "UAH",
        "Процесор Intel Core i5-4670 3.4GHz",
        "Пам'ять Kingston DDR3-1600 4096MB PC3-12800",
        "1",
        "1",
        "1000",
        "547.36",
    ]
    assert (
        sign("dhkq3vUi94{Z!5frxs(02ML", parts, ";", "md5")
        == "4941ea0c7f5b4833c2bd06b1fefcdc0b"
    )


# -- money ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "currency", "text"),
    [
        (50_000, "UAH", "500"),
        (50_750, "UAH", "507.5"),
        (50_705, "UAH", "507.05"),
        (1, "UAH", "0.01"),
        (154_736, "UAH", "1547.36"),
        (1000, "JPY", "1000"),
        (1500, "BHD", "1.5"),
        (1005, "BHD", "1.005"),
    ],
)
def test_an_amount_both_ways_by_iso_4217(amount: int, currency: str, text: str) -> None:
    """The one turn of TZ 13.4, every currency of 0, 2 and 3 decimals; UAH is
    the currency of every profile."""
    assert to_agent(amount, currency, FILE.amount) == text
    assert from_agent(Decimal(text), currency, FILE.amount) == amount


@pytest.mark.parametrize(
    ("value", "currency"),
    [("507.505", "UAH"), ("1.5", "JPY"), ("-1", "UAH"), ("NaN", "UAH"), ("1", "XTS")],
)
def test_an_amount_not_of_its_currency_is_not_of_the_form(
    value: str, currency: str
) -> None:
    with pytest.raises(FormError):
        from_agent(Decimal(value), currency, FILE.amount)


# -- create_payment -----------------------------------------------------------------


def test_purchase_offline_is_the_documented_request() -> None:
    """[P]: the fields of Purchase as a form to ``/pay?behavior=offline``;
    the signature of ``merchantAccount;merchantDomainName;orderReference;
    orderDate;amount;currency;productName;productCount;productPrice``."""
    adapter, sent = make(offline())
    action = run(adapter.create_payment(request()))
    assert action == PageAction(kind="frame", url=PAGE)
    (call,) = sent
    assert call.method == "POST"
    assert str(call.url) == "https://secure.wayforpay.com/pay?behavior=offline"
    assert call.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(call.content.decode(), keep_blank_values=True) == {
        "merchantAccount": ["test_merch_n1"],
        "merchantAuthType": ["SimpleSignature"],
        "merchantDomainName": ["www.market.ua"],
        "merchantTransactionType": ["SALE"],
        "merchantTransactionSecureType": ["AUTO"],
        # openssl: test_merch_n1;www.market.ua;00000000-0000-4000-8000-000000000001;
        # 1765000000;507.5;UAH;Balance top-up;1;507.5
        "merchantSignature": ["4a68abefb5ef39805fd8ecb6b7e2b7e7"],
        "apiVersion": ["1"],
        "language": ["UA"],
        "serviceUrl": ["https://pay.instance.test/v1/callback/c1"],
        "orderReference": ["00000000-0000-4000-8000-000000000001"],
        "orderDate": ["1765000000"],
        "amount": ["507.5"],
        "currency": ["UAH"],
        "orderLifetime": ["900"],
        "productName[]": ["Balance top-up"],
        "productPrice[]": ["507.5"],
        "productCount[]": ["1"],
        "paymentSystems": ["card"],
        "defaultPaymentSystem": ["card"],
    }


@pytest.mark.parametrize(
    ("method", "code", "kind"),
    [
        ("card", "card", "frame"),
        ("apple_pay", "applePay", "external"),
        ("google_pay", "googlePay", "external"),
        ("qr", "qrCode", "frame"),
    ],
)
def test_each_method_is_its_code_alone_and_its_page(
    method: str, code: str, kind: str
) -> None:
    """[P], paymentSystems: only the channel's method (TZ 13.5); the page as
    the connection's ``pages`` say."""
    adapter, sent = make(offline())
    action = run(adapter.create_payment(request(method=method)))
    assert action == PageAction(kind=kind, url=PAGE)  # type: ignore[arg-type]
    form = parse_qs(sent[0].content.decode())
    assert form["paymentSystems"] == [code]
    assert form["defaultPaymentSystem"] == [code]


def test_the_methods_are_velpay_s_and_each_has_a_code_of_the_page() -> None:
    assert AGENT_TYPE.methods == {"card", "apple_pay", "google_pay", "qr"}
    assert set(FILE.methods) == AGENT_TYPE.methods
    assert set(FILE.methods.values()) == {"card", "applePay", "googlePay", "qrCode"}


@pytest.mark.parametrize(
    ("tag", "code"),
    [
        ("uk", "UA"),
        ("uk-UA", "UA"),
        ("en", "EN"),
        ("en-GB", "EN"),
        ("ru", "RU"),
        ("de", "DE"),
        ("pl", "PL"),
        ("cs", "CS"),
        ("pt-BR", "UA"),
        ("zz", "UA"),
    ],
)
def test_the_language_of_the_page_of_the_agent(tag: str, code: str) -> None:
    """[P], language; a tag the page has not is its default, UA, said.
    Changed by DM-371: read in the request sent, where the agent reads it."""
    adapter, sent = make(offline())
    run(adapter.create_payment(request(lang=tag)))
    assert parse_qs(sent[0].content.decode())["language"] == [code]


def test_no_field_of_the_client_and_no_return_address() -> None:
    """TZ 13.15: nothing of the payer goes to the agent."""
    adapter, sent = make(offline())
    run(adapter.create_payment(request()))
    form = parse_qs(sent[0].content.decode())
    assert not [k for k in form if k.startswith(("client", "delivery", "avia"))]
    assert "returnUrl" not in form
    assert "holdTimeout" not in form


@pytest.mark.parametrize(
    ("charge", "currency", "amount"),
    [(50_000, "UAH", "500"), (1, "UAH", "0.01"), (1005, "BHD", "1.005")],
)
def test_the_amount_and_the_price_are_one_text(
    charge: int, currency: str, amount: str
) -> None:
    adapter, sent = make(offline())
    run(adapter.create_payment(request(charge=charge, currency=currency)))
    form = parse_qs(sent[0].content.decode())
    assert form["amount"] == form["productPrice[]"] == [amount]
    assert form["merchantSignature"] == [
        signed_by_hand(
            ACCOUNT,
            DOMAIN,
            REF,
            str(NOW),
            amount,
            currency,
            "Balance top-up",
            "1",
            amount,
        )
    ]


@pytest.mark.parametrize(
    "handler",
    [
        offline(status=500),
        lambda _: httpx.Response(
            200, json={"reason": "Invalid signature", "reasonCode": 1113}
        ),
        lambda _: httpx.Response(200, content=b"<html></html>"),
        lambda _: httpx.Response(200, json=["https://secure.wayforpay.com/page"]),
        lambda _: httpx.Response(200, json={"url": 1}),
    ],
    ids=[
        "a 5xx",
        "a signature refused",
        "not JSON",
        "not an object",
        "url not a string",
    ],
)
def test_an_answer_of_purchase_not_of_the_form_is_an_error(handler: Handler) -> None:
    adapter, _ = make(handler)
    with pytest.raises(FormError):
        run(adapter.create_payment(request()))


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/page?vkh=1",
        "http://secure.wayforpay.com/page?vkh=1",
        "https://secure.wayforpay.com.evil.example/page",
    ],
    ids=["another host", "http", "a host that only begins alike"],
)
def test_the_host_of_the_page_is_the_boundary_s_to_judge(url: str) -> None:
    """Changed by DM-314: the adapter gives the address as the agent wrote
    it; the boundary alone judges it by the agent's ``external_hosts``
    (DM-261) and calls it ``off_host`` (``tests/test_health_rule.py``)."""
    adapter, _ = make(offline(url=url))
    action = run(adapter.create_payment(request()))
    assert isinstance(action, PageAction)
    assert action.url == url


# -- the callback -------------------------------------------------------------------


def test_a_callback_of_the_documented_form_is_verified() -> None:
    """[P], the fields and the rule of the signature of serviceUrl; the
    signature a literal: openssl of
    ``test_merch_n1;00000000-0000-4000-8000-000000000001;507.5;UAH;541963;
    41****8217;Approved;1100``."""
    body = callback(merchantSignature="23bb49a1dde6c9272c3e966e3be92b6f")
    adapter, _ = make()
    verdict = run(adapter.parse_callback(raw(body)))
    assert verdict == Verified(
        payment_id=PAYMENT, result="approved", amount=50_750, currency="UAH"
    )


@pytest.mark.parametrize(
    ("status", "result"),
    [
        ("InProcessing", "pending"),
        ("inProcessing", "pending"),
        ("WaitingAuthComplete", "pending"),
        ("Pending", "pending"),
        ("WAIT_FOR_KEEP", "pending"),
        ("Approved", "approved"),
        ("Declined", "declined"),
        ("Refunded", "declined"),
        ("Voided", "declined"),
        ("RefundInProcessing", "declined"),
        ("Expired", "expired"),
    ],
)
def test_each_status_of_the_page_is_its_outcome(status: str, result: str) -> None:
    """[H] and [C] -- the table of the gate of DM-314, every row; only
    Approved is a payment, a hold is not."""
    adapter, _ = make()
    verdict = run(adapter.parse_callback(raw(callback(transactionStatus=status))))
    assert isinstance(verdict, Verified)
    assert verdict.result == result


def statuses() -> dict[str, str]:
    """The rows of the data by the status alone."""
    return {
        row.when["status"]: row.then
        for row in FILE.outcomes.rows
        if set(row.when) == {"status"}
    }


def test_the_table_is_exactly_the_statuses_of_the_page() -> None:
    """Changed by DM-371: the table is of the data; the set is the literal
    it was."""
    assert set(statuses()) == {
        "InProcessing",
        "inProcessing",
        "WAIT_FOR_KEEP",
        "WaitingAuthComplete",
        "Approved",
        "Pending",
        "Expired",
        "Refunded",
        "Voided",
        "Declined",
        "RefundInProcessing",
    }
    assert [s for s, r in statuses().items() if r == "approved"] == ["Approved"]


@pytest.mark.parametrize(
    "status",
    ["INPROCESSING", "wait_for_keep", "approved", "Settled", "SomethingNew", ""],
)
def test_a_status_not_of_the_page_is_not_taken(status: str) -> None:
    adapter, _ = make()
    verdict = run(adapter.parse_callback(raw(callback(transactionStatus=status))))
    assert verdict == CallbackRefused(reason="form", payment_id=PAYMENT)


@pytest.mark.parametrize(
    ("amount", "minor"),
    [
        (Decimal("507.5"), 50_750),
        (Decimal("507.50"), 50_750),
        (Decimal("500"), 50_000),
        (Decimal("1.1"), 110),
        ("507.5", 50_750),
    ],
)
def test_the_amount_is_the_decimal_of_its_own_text(amount: object, minor: int) -> None:
    """TZ 13.4: a number of JSON, never a float; signed on its text as it came."""
    adapter, _ = make()
    verdict = run(adapter.parse_callback(raw(callback(amount=amount))))
    assert isinstance(verdict, Verified)
    assert verdict.amount == minor
    assert isinstance(verdict.amount, int)


def test_an_amount_finer_than_its_currency_is_not_taken() -> None:
    adapter, _ = make()
    verdict = run(adapter.parse_callback(raw(callback(amount=Decimal("507.505")))))
    assert verdict == CallbackRefused(reason="form", payment_id=PAYMENT)


@pytest.mark.parametrize(
    "changed",
    [
        {"merchantSignature": "0" * 32},
        {"merchantSignature": signed_by_hand("x")},
    ],
    ids=["zeros", "of another string"],
)
def test_a_signature_that_does_not_hold_is_not_taken(
    changed: dict[str, object],
) -> None:
    """Changed by DM-278: the reason ``signature`` is ``unconfirmed``."""
    adapter, _ = make()
    assert run(adapter.parse_callback(raw(callback(**changed)))) == CallbackRefused(
        reason="unconfirmed"
    )


@pytest.mark.parametrize(
    "field",
    ["amount", "currency", "transactionStatus", "orderReference", "cardPan"],
)
def test_a_signed_field_changed_after_signing_breaks_the_signature(field: str) -> None:
    """The fields money stands on are under the signature: changed, not taken.

    Changed by DM-278: the reason ``signature`` is ``unconfirmed``."""
    body = callback()
    body[field] = {
        "amount": Decimal("1"),
        "currency": "USD",
        "transactionStatus": "Approved" if body[field] != "Approved" else "Declined",
        "orderReference": "00000000-0000-4000-8000-000000000002",
        "cardPan": "42****4242",
    }[field]
    adapter, _ = make()
    assert run(adapter.parse_callback(raw(body))) == CallbackRefused(
        reason="unconfirmed"
    )


@pytest.mark.parametrize(
    "field",
    [
        "merchantAccount",
        "orderReference",
        "amount",
        "currency",
        "authCode",
        "cardPan",
        "transactionStatus",
        "reasonCode",
        "merchantSignature",
    ],
)
def test_a_callback_without_a_signed_field_is_not_taken(field: str) -> None:
    """Changed by DM-278: without a signed field nothing of the request is
    confirmed -- ``unconfirmed``, not ``form``: it says nothing of the agent."""
    body = callback()
    del body[field]
    adapter, _ = make()
    assert run(adapter.parse_callback(raw(body))) == CallbackRefused(
        reason="unconfirmed"
    )


@pytest.mark.parametrize(
    ("changed", "payment"),
    [
        ({"merchantAccount": "another_merchant"}, None),
        ({"merchantAccount": "another_merchant", "orderReference": "DH783023"}, None),
        ({"currency": "XTS"}, PAYMENT),
    ],
    ids=["another account", "another account's order", "no money"],
)
def test_a_signed_callback_not_of_this_connection_or_form_is_not_taken(
    changed: dict[str, object], payment: uuid.UUID | None
) -> None:
    """Changed by DM-370: a reference not in velpay's form is no refusal any
    more (``test_a_signed_callback_of_no_payment_of_velpay_is_taken``); by
    DM-384: the payment is named once its reference is read -- another
    merchant's is not."""
    adapter, _ = make()
    assert run(adapter.parse_callback(raw(callback(**changed)))) == CallbackRefused(
        reason="form", payment_id=payment
    )


@pytest.mark.parametrize(
    "reference", ["DH783023", "ABCDEF00-0000-4000-8000-000000000001"]
)
def test_a_signed_callback_of_no_payment_of_velpay_is_taken(reference: str) -> None:
    """DM-370: an order of another site of the merchant -- ``NotOurs``, and
    the agent gets its ``accept`` of that reference, signed ([P]). The same
    unsigned is ``unconfirmed``; the same as an answer of Check Status is an
    answer of another order: ``OrderOdd``."""
    adapter, _ = make()
    body = callback(orderReference=reference)
    verdict = run(adapter.parse_callback(raw(body)))
    assert verdict == NotOurs(reference=reference)
    reply = run(adapter.callback_reply(NotOurs(reference=reference)))
    assert isinstance(reply, RawReply)
    assert reply.status == 200
    assert json.loads(reply.body) == {
        "orderReference": reference,
        "status": "accept",
        "time": NOW,
        "signature": signed_by_hand(reference, "accept", str(NOW)),
    }
    forged = {**body, "merchantSignature": "0" * 32}
    assert run(adapter.parse_callback(raw(forged))) == CallbackRefused(
        reason="unconfirmed"
    )
    asked, _ = make(lambda _: httpx.Response(200, content=raw(body).body))
    assert run(asked.status(PAYMENT)) == OrderOdd(payment_id=PAYMENT)


@pytest.mark.parametrize(
    "body", [b"", b"not json", b"[]", b'"x"', b"\xff", b"[" * 200_000]
)
def test_a_body_not_of_json_of_an_object_is_not_taken(body: bytes) -> None:
    """Changed by DM-278: a body not JSON of an object -- nested too deep
    too -- confirms nothing: ``unconfirmed``, not ``form``."""
    adapter, _ = make()
    assert run(adapter.parse_callback(raw(body))) == CallbackRefused(
        reason="unconfirmed"
    )


def test_the_payer_stays_in_the_signature_alone(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """TZ 13.11: what the callback says of the payer is in no answer of the
    adapter, in no line of the log, and the adapter keeps nothing of it."""
    caplog.set_level(logging.DEBUG)
    adapter, _ = make()
    before = dict(vars(adapter))
    verdict = run(adapter.parse_callback(raw(callback())))
    assert isinstance(verdict, Verified)
    assert vars(adapter) == before
    shown = repr(verdict) + caplog.text
    for value in (
        "41****8217",
        "client@mail.ua",
        "380501234567",
        "541963",
        "Privatbank",
    ):
        assert value not in shown


def test_the_currency_is_the_callback_s_own() -> None:
    """The core compares it with the payment's (DM-260): the adapter gives
    the agent's, signed, never one of its own."""
    adapter, _ = make()
    verdict = run(adapter.parse_callback(raw(callback(currency="USD"))))
    assert verdict == Verified(
        payment_id=PAYMENT, result="approved", amount=50_750, currency="USD"
    )


def test_the_same_callback_twice_is_the_same_verdict() -> None:
    """Twin REPEAT: the agent may send a callback more than once, on no
    schedule, and velpay counts on no repeat (TZ 13.2); the core takes the
    second as nothing new (DM-260)."""
    adapter, _ = make()
    body = raw(callback())
    assert run(adapter.parse_callback(body)) == run(adapter.parse_callback(body))


def test_extra_fields_are_dropped() -> None:
    adapter, _ = make()
    verdict = run(adapter.parse_callback(raw(callback(planted={"a": 1}, repayUrl="x"))))
    assert isinstance(verdict, Verified)


# -- accept -------------------------------------------------------------------------


def test_the_accept_is_the_documented_answer() -> None:
    """[P]: ``{"orderReference", "status": "accept", "time", "signature"}``,
    the signature a literal: openssl of
    ``00000000-0000-4000-8000-000000000001;accept;1765000000``."""
    adapter, _ = make()
    verdict = Verified(
        payment_id=PAYMENT, result="approved", amount=50_750, currency="UAH"
    )
    reply = run(adapter.callback_reply(verdict))
    assert reply.status == 200  # type: ignore[attr-defined]
    assert reply.headers == {"Content-Type": "application/json"}  # type: ignore[attr-defined]
    assert json.loads(reply.body) == {  # type: ignore[attr-defined]
        "orderReference": "00000000-0000-4000-8000-000000000001",
        "status": "accept",
        "time": 1765000000,
        "signature": "6a781b6e3f69e1c58a40c0b82dfc813b",
    }


# -- Check Status -------------------------------------------------------------------


def found(**changed: object) -> dict[str, object]:
    """The answer of [S] for a found order, the test merchant's values."""
    body = callback(**changed)
    for name in ("email", "phone", "recToken", "paymentSystem"):
        body.pop(name, None)
    return body


def not_found(reference: str, **changed: object) -> dict[str, object]:
    """The answer "not found" the stand recorded (DM-308) for ``reference``,
    signed by the rule of [P] unless ``merchantSignature`` is given."""
    body: dict[str, object] = {
        "merchantAccount": ACCOUNT,
        "reason": "Order Not Found",
        "reasonCode": Decimal(1127),
        "orderReference": reference,
        "amount": "",
        "currency": "",
        "authCode": "",
        "createdDate": "",
        "processingDate": "",
        "cardPan": "",
        "cardType": "",
        "issuerBankCountry": "",
        "issuerBankName": "",
        "transactionStatus": "Declined",
        "refundAmount": Decimal(0),
        "settlementDate": "",
        "settlementAmount": Decimal(0),
        "fee": Decimal(0),
        **changed,
    }
    if "merchantSignature" not in changed:
        body["merchantSignature"] = signed_by_hand(
            *(str(body[name]) for name in SIGNED_FIELDS)
        )
    return body


SIGNED_FIELDS: Final = (
    "merchantAccount",
    "orderReference",
    "amount",
    "currency",
    "authCode",
    "cardPan",
    "transactionStatus",
    "reasonCode",
)
"""The order of the signature, written out ([P])."""


def answering(body: dict[str, object], status: int = 200) -> Handler:
    return lambda _: httpx.Response(status, content=_dumps(body).encode())


def test_check_status_is_the_documented_request() -> None:
    """[S]: JSON to ``https://api.wayforpay.com/api``, the signature of
    ``merchantAccount;orderReference`` -- openssl of
    ``test_merch_n1;00000000-0000-4000-8000-000000000001``."""
    adapter, sent = make(answering(found()))
    verdict = run(adapter.status(PAYMENT))
    assert verdict == Verified(
        payment_id=PAYMENT, result="approved", amount=50_750, currency="UAH"
    )
    (call,) = sent
    assert str(call.url) == "https://api.wayforpay.com/api"
    assert json.loads(call.content) == {
        "transactionType": "CHECK_STATUS",
        "merchantAccount": "test_merch_n1",
        "orderReference": "00000000-0000-4000-8000-000000000001",
        "merchantSignature": "391c5af9fa14ee95e680b376835cf4e4",
        "apiVersion": 1,
    }


def test_check_status_takes_the_amount_as_a_string_as_the_page_shows() -> None:
    """[S], the example of the answer: ``"amount": "100"``."""
    adapter, _ = make(answering(found(amount="507.5")))
    verdict = run(adapter.status(PAYMENT))
    assert isinstance(verdict, Verified)
    assert verdict.amount == 50_750


@pytest.mark.parametrize("code", [Decimal(1127), "1127"])
def test_an_order_the_agent_has_not_is_unknown(code: object) -> None:
    """[C] 1127 "Order Not Found", in the form the stand recorded (DM-308):
    ``Declined``, empty fields, signed; the code a number or a string.
    Changed by DM-308: it was an unsigned answer with no status -- the guess
    of the KNOWN CEILING the stand refuted; such an answer is ``OrderOdd``
    now (``test_not_found_unsigned_or_without_a_status_is_odd``)."""
    adapter, _ = make(answering(not_found(REF, reasonCode=code)))
    assert run(adapter.status(PAYMENT)) == Unknown(payment_id=PAYMENT)


@pytest.mark.parametrize(
    "handler",
    [
        lambda _: httpx.Response(200, json={"orderReference": REF, "reasonCode": 1113}),
        lambda _: httpx.Response(
            200,
            json={
                "orderReference": "00000000-0000-4000-8000-000000000002",
                "reasonCode": 1127,
            },
        ),
        answering(found(orderReference="00000000-0000-4000-8000-000000000002")),
        answering(found(merchantSignature="0" * 32)),
        answering(found(transactionStatus="Settled")),
        answering(found(merchantAccount="another_merchant")),
    ],
    ids=[
        "no status and another code",
        "not found of another order",
        "another order found",
        "a signature that does not hold",
        "a status not of the page",
        "another account",
    ],
)
def test_an_answer_of_check_status_odd_of_the_order_is_order_odd(
    handler: Handler,
) -> None:
    """Changed by DM-281: an answer of the order not of the form was an
    error of the connection; now it is ``OrderOdd`` -- one order is not the
    connection, the boundary tells it from a format changed by ``probe``."""
    adapter, _ = make(handler)
    assert run(adapter.status(PAYMENT)) == OrderOdd(payment_id=PAYMENT)


@pytest.mark.parametrize(
    "handler",
    [
        answering(found(), status=502),
        lambda _: httpx.Response(200, content=b"not json"),
        lambda _: httpx.Response(200, json=[]),
    ],
    ids=["a 5xx", "not JSON", "not an object"],
)
def test_an_answer_of_check_status_not_of_the_agent_is_an_error(
    handler: Handler,
) -> None:
    """The pair: an answer that is not the agent's at all -- still an error
    of the connection."""
    adapter, _ = make(handler)
    with pytest.raises(FormError):
        run(adapter.status(PAYMENT))


def test_probe_wants_not_found_of_an_order_that_cannot_exist() -> None:
    """Changed by DM-308: "not found" in the form the stand recorded, signed
    for the order asked (it was unsigned, with no status)."""

    def answer(call: httpx.Request) -> httpx.Response:
        asked = json.loads(call.content)["orderReference"]
        assert asked != REF
        return httpx.Response(200, content=_dumps(not_found(asked)).encode())

    adapter, sent = make(answer)
    assert run(adapter.probe()) is None
    assert len(sent) == 1


def test_probe_fails_when_the_agent_answers_otherwise() -> None:
    adapter, _ = make(lambda _: httpx.Response(200, json={"reasonCode": 1117}))
    with pytest.raises(FormError):
        run(adapter.probe())


# -- the configuration --------------------------------------------------------------


@pytest.mark.parametrize(
    "pages",
    [
        {"card": "frame", "qr": "frame", "apple_pay": "external"},
        {**PAGES, "privat24": "frame"},
        {},
    ],
    ids=["one method missing", "one method more", "empty"],
)
def test_pages_names_exactly_every_method(pages: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="pages names exactly the methods"):
        Params.model_validate(params(pages=pages))


@pytest.mark.parametrize("page", ["embedded", "Frame", "", None])
def test_a_page_is_frame_or_external(page: object) -> None:
    with pytest.raises(ValidationError):
        Params.model_validate(params(pages={**PAGES, "card": page}))


@pytest.mark.parametrize(
    "changed",
    [
        {"merchantAccount": ""},
        {"merchantDomainName": "https://www.market.ua"},
        {"merchantDomainName": "WWW.MARKET.UA"},
        {"merchantPassword": "x"},
    ],
)
def test_params_of_a_wrong_form_are_refused(changed: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Params.model_validate(params(**changed))


def test_the_secret_is_never_shown() -> None:
    secrets = Secrets.model_validate({"merchantSecretKey": KEY})
    connection = Connection(
        id="c1", params=Params.model_validate(params()), secrets=secrets
    )
    assert KEY not in repr(secrets)
    assert KEY not in repr(connection)
    with pytest.raises(ValidationError):
        Secrets.model_validate({"merchantSecretKey": KEY, "merchantPassword": "x"})


def test_the_registry_finds_the_type() -> None:
    """Changed by DM-371: the type is of the package, named by its file."""
    known = KNOWN
    assert AGENT_TYPE.name == "wayforpay"
    assert AGENT_TYPE.external_hosts == {"secure.wayforpay.com"}
    assert {
        "wayforpay",
        "merchantsignature",
        "transactionstatus",
        "cardpan",
    } <= known.words


# -- the forms the stand recorded (DM-308) -----------------------------------------

STAND_NOT_FOUND: Final = (
    b'{"merchantAccount":"test_merch_n1","reason":"Order Not Found",'
    b'"reasonCode":1127,"orderReference":"3e8625da-7f1f-41a5-970c-9a93d905dfdd",'
    b'"amount":"","currency":"","authCode":"","createdDate":"","processingDate":"",'
    b'"cardPan":"","cardType":"","issuerBankCountry":"","issuerBankName":"",'
    b'"transactionStatus":"Declined","refundAmount":0,"settlementDate":"",'
    b'"settlementAmount":0,"fee":0,"merchantSignature":"15285ec98d0fc5dbb8af5f4470cf12e0"}'
)
"""The agent's answer of Check Status to an order it has not, recorded on the
stand on 2026-12-14 (DM-308, byte for byte); its signature by the public key
of the test merchant ([T])."""
STAND_NOT_FOUND_ORDER: Final = uuid.UUID("3e8625da-7f1f-41a5-970c-9a93d905dfdd")

STAND_FOUND: Final = (
    b'{"merchantAccount":"test_merch_n1","reason":"Invalid card number",'
    b'"reasonCode":1105,"orderReference":"b08799b2-7088-4342-a585-1858a225441b",'
    b'"amount":20,"currency":"UAH","authCode":"","createdDate":1797282454,'
    b'"processingDate":1797282589,"cardPan":"41****1111","cardType":"Visa",'
    b'"issuerBankCountry":"Poland","issuerBankName":"CONOTOXIA SP. Z O.O",'
    b'"transactionStatus":"Declined","refundAmount":0,"settlementDate":"",'
    b'"settlementAmount":0,"fee":0.4,"merchantSignature":"f9ae4f5d58259f7ee8a884e49e629efd"}'
)
"""The agent's answer of Check Status to a payment of the stand a card
refused (DM-308, byte for byte)."""
STAND_FOUND_ORDER: Final = uuid.UUID("b08799b2-7088-4342-a585-1858a225441b")


def stand(body: bytes) -> Handler:
    return lambda _: httpx.Response(200, content=body)


def changed_body(body: bytes, **fields: object) -> bytes:
    """``body`` with ``fields`` replaced, its numbers kept as their text and
    its signature as it was -- unless ``merchantSignature`` is among them."""
    found = json.loads(body, parse_int=Decimal, parse_float=Decimal)
    return _dumps({**found, **fields}).encode()


def resigned(body: bytes, **fields: object) -> bytes:
    """``body`` with ``fields`` replaced and signed again by the rule of [P]."""
    found = json.loads(body, parse_int=Decimal, parse_float=Decimal)
    found.update(fields)
    found["merchantSignature"] = signed_by_hand(
        *(str(found[name]) for name in SIGNED_FIELDS)
    )
    return _dumps(found).encode()


def test_the_bodies_of_the_stand_are_signed_as_recorded() -> None:
    """X is there: both recorded signatures hold by the rule of [P] with the
    public key -- the base lines written out."""
    assert signed_by_hand(
        "test_merch_n1",
        "3e8625da-7f1f-41a5-970c-9a93d905dfdd",
        "",
        "",
        "",
        "",
        "Declined",
        "1127",
    ) == ("15285ec98d0fc5dbb8af5f4470cf12e0")
    assert signed_by_hand(
        "test_merch_n1",
        "b08799b2-7088-4342-a585-1858a225441b",
        "20",
        "UAH",
        "",
        "41****1111",
        "Declined",
        "1105",
    ) == ("f9ae4f5d58259f7ee8a884e49e629efd")


def test_not_found_of_the_stand_is_unknown() -> None:
    """1127 with ``Declined`` and empty fields: the order is unknown, never a
    refusal of the payment and never an answer not of the form."""
    adapter, _ = make(stand(STAND_NOT_FOUND))
    assert run(adapter.status(STAND_NOT_FOUND_ORDER)) == Unknown(
        payment_id=STAND_NOT_FOUND_ORDER
    )


def test_the_probe_passes_on_not_found_of_the_stand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The probe of the stand, as it went: the order that cannot exist is
    the recorded one, the answer the recorded bytes."""
    monkeypatch.setattr(uuid, "uuid4", lambda: STAND_NOT_FOUND_ORDER)
    adapter, sent = make(stand(STAND_NOT_FOUND))
    assert run(adapter.probe()) is None
    assert json.loads(sent[0].content)["orderReference"] == str(STAND_NOT_FOUND_ORDER)


def test_not_found_with_a_signature_changed_is_odd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The signature is checked for 1127 too: changed, nothing of the answer
    is the agent's -- ``OrderOdd``, and the probe fails."""
    body = changed_body(STAND_NOT_FOUND, merchantSignature="0" * 32)
    adapter, _ = make(stand(body))
    assert run(adapter.status(STAND_NOT_FOUND_ORDER)) == OrderOdd(
        payment_id=STAND_NOT_FOUND_ORDER
    )
    monkeypatch.setattr(uuid, "uuid4", lambda: STAND_NOT_FOUND_ORDER)
    with pytest.raises(FormError):
        run(adapter.probe())


@pytest.mark.parametrize(
    "fields",
    [
        {"orderReference": "00000000-0000-4000-8000-000000000002"},
        {"merchantAccount": "another_merchant"},
    ],
    ids=["another order", "another account"],
)
def test_not_found_of_another_order_or_account_is_odd(fields: dict[str, str]) -> None:
    adapter, _ = make(stand(resigned(STAND_NOT_FOUND, **fields)))
    assert run(adapter.status(STAND_NOT_FOUND_ORDER)) == OrderOdd(
        payment_id=STAND_NOT_FOUND_ORDER
    )


@pytest.mark.parametrize("status", ["Approved", "", "Pending", "Expired", "Refunded"])
def test_not_found_with_a_status_not_declined_is_odd(status: str) -> None:
    """Only the form seen is ``Unknown``: 1127 with another status, signed,
    is ``OrderOdd`` -- ``Unknown`` ends an attempt in time, which is not
    guessed (the gate of DM-308)."""
    adapter, _ = make(stand(resigned(STAND_NOT_FOUND, transactionStatus=status)))
    assert run(adapter.status(STAND_NOT_FOUND_ORDER)) == OrderOdd(
        payment_id=STAND_NOT_FOUND_ORDER
    )


@pytest.mark.parametrize(
    "body",
    [
        {"orderReference": REF, "reason": "Order Not Found", "reasonCode": 1127},
        not_found(REF, merchantSignature="0" * 32),
    ],
    ids=["the guess before the stand: no status, unsigned", "a signature not held"],
)
def test_not_found_unsigned_or_without_a_status_is_odd(body: dict[str, object]) -> None:
    adapter, _ = make(answering(body))
    assert run(adapter.status(PAYMENT)) == OrderOdd(payment_id=PAYMENT)


def test_the_found_order_of_the_stand_is_declined_by_its_numbers() -> None:
    """``amount`` the number ``20``, ``reasonCode`` the number 1105, ``fee``
    ``0.4``, the dates numbers: a refusal of the card, 20.00 UAH."""
    adapter, _ = make(stand(STAND_FOUND))
    assert run(adapter.status(STAND_FOUND_ORDER)) == Verified(
        payment_id=STAND_FOUND_ORDER, result="declined", amount=2000, currency="UAH"
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"merchantSignature": "0" * 32},
        {"amount": Decimal("21")},
        {"amount": Decimal("20.00")},
        {"transactionStatus": "Approved"},
    ],
    ids=["a signature changed", "another amount", "the amount reformatted", "approved"],
)
def test_the_found_order_with_a_field_changed_is_odd(fields: dict[str, object]) -> None:
    """The signature of the stand over a changed answer: ``OrderOdd`` --
    ``20.00`` is not the text the agent signed, ``20`` (the rule of the
    signature is the text as it came, never a reformatting)."""
    adapter, _ = make(stand(changed_body(STAND_FOUND, **fields)))
    assert run(adapter.status(STAND_FOUND_ORDER)) == OrderOdd(
        payment_id=STAND_FOUND_ORDER
    )


def test_the_found_order_s_amount_is_checked_against_ours(migrated_db: str) -> None:
    """Money is not taken on trust (DM-278, DM-287): the answer of the stand
    -- 2000 UAH -- over a payment of another charge and currency is
    ``mismatch``, nothing written; signed again with 21, the adapter gives
    2100 for ``settle`` to compare."""
    adapter, _ = make(stand(STAND_FOUND))
    verdict = run(adapter.status(STAND_FOUND_ORDER))
    assert isinstance(verdict, Verified)
    ident = make_payment(migrated_db)
    ours = Verified(
        payment_id=ident,
        result=verdict.result,
        amount=verdict.amount,
        currency=verdict.currency,
    )
    assert apply(migrated_db, ident, ours) == "mismatch"
    adapter, _ = make(stand(resigned(STAND_FOUND, amount=Decimal("21"))))
    again = run(adapter.status(STAND_FOUND_ORDER))
    assert isinstance(again, Verified)
    assert again.amount == 2100


@pytest.mark.parametrize("field", ["amount", "currency"])
def test_an_empty_amount_or_currency_of_a_found_order_is_odd(field: str) -> None:
    """An empty amount or currency is of "not found" alone: a found order
    signed with one is not of the form."""
    adapter, _ = make(stand(resigned(STAND_FOUND, **{field: ""})))
    assert run(adapter.status(STAND_FOUND_ORDER)) == OrderOdd(
        payment_id=STAND_FOUND_ORDER
    )


def test_a_number_as_a_string_signs_the_same() -> None:
    """``"20"`` and ``"1105"`` as strings: the same texts in the signature --
    the recorded signature holds -- and the same verdict."""
    body = changed_body(STAND_FOUND, amount="20", reasonCode="1105")
    adapter, _ = make(stand(body))
    assert run(adapter.status(STAND_FOUND_ORDER)) == Verified(
        payment_id=STAND_FOUND_ORDER, result="declined", amount=2000, currency="UAH"
    )


@pytest.mark.parametrize(
    "field",
    [
        "fee",
        "refundAmount",
        "createdDate",
        "processingDate",
        "settlementAmount",
        "settlementDate",
    ],
)
@pytest.mark.parametrize("value", ["", Decimal("0"), Decimal("1797282454"), "x"])
def test_fields_not_read_take_a_number_or_an_empty_string(
    field: str, value: object
) -> None:
    """Not signed and not read: any form of theirs changes nothing."""
    adapter, _ = make(stand(changed_body(STAND_FOUND, **{field: value})))
    assert run(adapter.status(STAND_FOUND_ORDER)) == Verified(
        payment_id=STAND_FOUND_ORDER, result="declined", amount=2000, currency="UAH"
    )


@pytest.mark.parametrize("number", ["20", "20.5", "20.50", "0.4", "1105", "0"])
def test_the_text_of_a_number_is_what_decimal_gave(number: str) -> None:
    """The callback works on the stand with the text ``Decimal`` gave; the
    raw text of ``_Number`` is the same for every form of a number the agent
    writes -- the callback does not change by construction (an exponent,
    which the agent does not write, differs, and is refused safely)."""
    found = module._json(b'{"n": ' + number.encode() + b"}")
    assert module._text(found["n"], "n") == str(Decimal(number)) == number


# -- the refund callback the stand recorded (DM-280) -------------------------------

STAND_REFUND: Final = (
    b'{"merchantAccount":"test_merch_n1","orderReference":'
    b'"f2762378-318a-4538-ac9d-22604c8c5013",'
    b'"merchantSignature":"a616baf7476741b9af8cd8a422baf6a5","amount":1,'
    b'"currency":"UAH","authCode":"737310","email":null,"phone":null,'
    b'"createdDate":1797344147,"processingDate":1797345437,"cardPan":"",'
    b'"cardType":null,"issuerBankCountry":null,"issuerBankName":null,'
    b'"recToken":"","transactionStatus":"Refunded","reason":"Ok",'
    b'"reasonCode":1100,"fee":0,"paymentSystem":"card",'
    b'"acquirerBankName":"WayForPay","cardProduct":"debit","clientName":null}'
)
"""The agent's callback of the full refund of a payment of 1.00 UAH of the
stand, recorded on 2026-12-15 (the Linear document of PAYMENTS of the
refund callback of the stand, 2026-12-15, byte for byte); the merchant is the
public test one ([T]), its fields of a person came empty."""
STAND_REFUND_ORDER: Final = uuid.UUID("f2762378-318a-4538-ac9d-22604c8c5013")
STAND_PART_SIGNATURE: Final = "3a3e157e37a56d8b3f13ebdbbdce1d0a"
"""openssl of ``test_merch_n1;f2762378-318a-4538-ac9d-22604c8c5013;0.4;UAH;
737310;;Refunded;1100`` with the public key: the refund of 0.40 of it."""


def test_the_refund_callback_of_the_stand_is_signed_as_recorded() -> None:
    """The recorded signature is the rule of [P] with the public key over
    the base line written out (openssl gave the same literal)."""
    assert signed_by_hand(
        "test_merch_n1",
        "f2762378-318a-4538-ac9d-22604c8c5013",
        "1",
        "UAH",
        "737310",
        "",
        "Refunded",
        "1100",
    ) == ("a616baf7476741b9af8cd8a422baf6a5")


def test_the_refund_callback_of_the_stand_is_declined() -> None:
    """The full refund of the stand: verified, ``declined``, 100 minor units
    of UAH -- the amount of the payment."""
    adapter, _ = make()
    assert run(adapter.parse_callback(raw(STAND_REFUND))) == Verified(
        payment_id=STAND_REFUND_ORDER, result="declined", amount=100, currency="UAH"
    )


def test_a_refund_of_part_in_the_form_of_the_stand_is_declined() -> None:
    """An assumption to check on the stand (DM-263): a refund of part is the
    same form with another ``amount`` -- 0.40, signed by the rule: verified,
    ``declined``, 40."""
    body = changed_body(
        STAND_REFUND, amount=Decimal("0.4"), merchantSignature=STAND_PART_SIGNATURE
    )
    adapter, _ = make()
    assert run(adapter.parse_callback(raw(body))) == Verified(
        payment_id=STAND_REFUND_ORDER, result="declined", amount=40, currency="UAH"
    )


@pytest.mark.parametrize(
    "body",
    [
        STAND_REFUND,
        changed_body(
            STAND_REFUND, amount=Decimal("0.4"), merchantSignature=STAND_PART_SIGNATURE
        ),
    ],
    ids=["all", "part"],
)
def test_the_refund_of_the_stand_over_a_paid_payment_is_kept(
    migrated_db: str, body: bytes
) -> None:
    """DM-280: the verdict of the stand's refund over a payment already paid
    -- here of another charge and currency (50 750 EUR) -- is not taken:
    ``kept``, nothing compared. Before, the amount came first: ``mismatch``."""
    adapter, _ = make()
    verdict = run(adapter.parse_callback(raw(body)))
    assert isinstance(verdict, Verified)
    ident = make_payment(migrated_db, "approved", "paid")
    ours = Verified(
        payment_id=ident,
        result=verdict.result,
        amount=verdict.amount,
        currency=verdict.currency,
    )
    assert apply(migrated_db, ident, ours) == "kept"


# -- the log of a call (DM-313) ----------------------------------------------------


def traced(coroutine: object) -> tuple[object, Trace]:
    """The call run under a trace of its own, as the boundary runs it."""
    trace = Trace()
    token = TRACE.set(trace)
    try:
        return run(coroutine), trace
    finally:
        TRACE.reset(token)


def test_check_status_notes_the_agent_s_status_and_code() -> None:
    """The answer of the stand: its status and code go to the log."""
    adapter, _ = make(stand(STAND_FOUND))
    _, trace = traced(adapter.status(STAND_FOUND_ORDER))
    assert (trace.agent_status, trace.reason_code) == ("Declined", "1105")
    adapter, _ = make(stand(STAND_NOT_FOUND))
    _, trace = traced(adapter.status(STAND_NOT_FOUND_ORDER))
    assert (trace.agent_status, trace.reason_code) == ("Declined", "1127")


def test_a_signed_answer_of_an_unknown_status_is_noted_too() -> None:
    """``OrderOdd`` of a status not in the table, signed: the log says which
    status it was -- what the stand could not see (DM-313)."""
    body = resigned(STAND_FOUND, transactionStatus="Settled")
    adapter, _ = make(stand(body))
    verdict, trace = traced(adapter.status(STAND_FOUND_ORDER))
    assert verdict == OrderOdd(payment_id=STAND_FOUND_ORDER)
    assert (trace.agent_status, trace.reason_code) == ("Settled", "1105")


def test_nothing_unsigned_is_noted() -> None:
    """A signature that does not hold: the words are whoever sent them --
    nothing noted, of an answer or of a callback."""
    adapter, _ = make(stand(changed_body(STAND_FOUND, merchantSignature="0" * 32)))
    verdict, trace = traced(adapter.status(STAND_FOUND_ORDER))
    assert verdict == OrderOdd(payment_id=STAND_FOUND_ORDER)
    assert (trace.agent_status, trace.reason_code) == (None, None)
    adapter, _ = make()
    refused, trace = traced(
        adapter.parse_callback(raw(callback(merchantSignature="0" * 32)))
    )
    assert refused == CallbackRefused(reason="unconfirmed")
    assert (trace.agent_status, trace.reason_code) == (None, None)


def test_a_signed_callback_is_noted() -> None:
    adapter, _ = make()
    verdict, trace = traced(adapter.parse_callback(raw(callback())))
    assert isinstance(verdict, Verified)
    assert (trace.agent_status, trace.reason_code) == ("Approved", "1100")
