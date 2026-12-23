"""The log of a call of this agent holds nothing of a person, no
``recToken`` and no signature of the agent on any server; the line of a
callback names its order (DM-321; TZ 10.13, 13.11 v0.18; par0 15).

The body is the form of the stand's ``Approved`` callback of 2026-12-16 --
the first payment with a real card on the public test merchant
``test_merch_n1`` [T] -- with every value of the person made up, signed
again with the merchant's public key: ``email``, ``phone``, ``cardPan``,
``clientName``, ``issuerBankName``, ``issuerBankCountry`` and ``recToken``
are no one's. The adapter is the real one behind the real boundary; the
agent's network is a mock transport of the core's client, so the hook of
the boundary sees a real HTTP answer for Check Status.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Final

import httpx
import pytest

from app.agents.boundary import Connections
from app.agents.interface import RawRequest, Verified
from app.configuration.loader import read_set, resolve
from tests.agents.wayforpay.test_adapter import (
    ACCOUNT,
    KEY,
    agent_set,
    params,
    signed_by_hand,
)
from tests.fakes import tariffs_of

ORDER: Final = "f2762378-318a-4538-ac9d-22604c8c5013"
PERSON: Final = {
    "email": "person@example.com",
    "phone": "380000000000",
    "cardPan": "45****0000",
    "issuerBankCountry": "Nowhere",
    "issuerBankName": "EXAMPLE BANK",
    "clientName": "EXAMPLE NAME",
}
"""The made-up values of the person, as the stand's body carries them."""
AGAIN: Final = "00000000-0000-0000-0000-000000000000"
"""The made-up ``recToken``."""


def signature(status: str = "Approved", code: str = "1100") -> str:
    """The signature of the stand's body by the rule of [P]."""
    parts = [ACCOUNT, ORDER, "1", "UAH", "737310", PERSON["cardPan"], status, code]
    return signed_by_hand(*parts)


def stand(
    status: str = "Approved",
    code: str = "1100",
    token: str = f'"{AGAIN}"',
    signed: str | None = None,
) -> bytes:
    """The stand's ``Approved`` callback, as its text came (the numbers as
    the agent writes them), the person made up; ``token`` -- the JSON of
    ``recToken``, or ``""`` for none; signed by the rule of [P] unless
    ``signed`` is given."""
    if signed is None:
        signed = signature(status, code)
    again = f'"recToken":{token},' if token else ""
    return (
        f'{{"merchantAccount":"{ACCOUNT}","orderReference":"{ORDER}",'
        f'"merchantSignature":"{signed}","amount":1,"currency":"UAH",'
        f'"authCode":"737310","email":"{PERSON["email"]}",'
        f'"phone":"{PERSON["phone"]}","createdDate":1797344147,'
        f'"processingDate":1797344307,"cardPan":"{PERSON["cardPan"]}",'
        f'"cardType":"Visa","issuerBankCountry":"{PERSON["issuerBankCountry"]}",'
        f'"issuerBankName":"{PERSON["issuerBankName"]}",{again}'
        f'"transactionStatus":"{status}","reason":"Ok","reasonCode":{code},'
        f'"fee":0.02,"paymentSystem":"card","acquirerBankName":"WayForPay",'
        f'"cardProduct":"debit","clientName":"{PERSON["clientName"]}"}}'
    ).encode()


def written(status: str = "Approved", code: int = 1100) -> dict[str, object]:
    """What the test server's line holds of the stand's body, as a reader of
    the log gets it: every field of the person kept, its value ``***``; no
    ``recToken``, no ``merchantSignature``; the rest as it came."""
    return {
        "merchantAccount": "test_merch_n1",
        "orderReference": ORDER,
        "amount": 1,
        "currency": "UAH",
        "authCode": "737310",
        "email": "***",
        "phone": "***",
        "createdDate": 1797344147,
        "processingDate": 1797344307,
        "cardPan": "***",
        "cardType": "Visa",
        "issuerBankCountry": "***",
        "issuerBankName": "***",
        "transactionStatus": status,
        "reason": "Ok",
        "reasonCode": code,
        "fee": 0.02,
        "paymentSystem": "card",
        "acquirerBankName": "WayForPay",
        "cardProduct": "debit",
        "clientName": "***",
    }


class Log:
    """The boundary of one connection of this agent, ``c1``, over a client
    whose transport answers ``answer``; ``raw`` -- the test server."""

    def __init__(self, root: Path, raw: bool) -> None:
        self.answer = b""
        agent_set(
            root,
            {
                "c1": {
                    "type": "wayforpay",
                    "enabled": True,
                    "params": params(),
                    "health": {"failures": 3, "retry_s": 30},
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
        secrets = {"c1": {"merchantSecretKey": KEY}}
        config = read_set(root, {})
        agents = config.agents
        active = resolve(config, "p1", secrets, agents, tariffs=tariffs_of(root))
        self.client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, content=self.answer)
            )
        )
        self.connections = Connections(
            active.connections,
            active.adapters,
            agents,
            self.client,
            finishing=active.finishing,
            raw=raw,
        )


@pytest.fixture(params=[True, False], ids=["test server", "production"])
def log(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Log]:
    made = Log(tmp_path / "set", raw=request.param)
    yield made
    asyncio.run(made.client.aclose())


def calls(caplog: pytest.LogCaptureFixture) -> list[dict[str, object]]:
    return [
        r.ctx  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == "agent.call"
    ]


def nothing_of_the_person(caplog: pytest.LogCaptureFixture, signed: str) -> None:
    """No value of the person, no ``recToken`` and no signature -- neither
    ``signed`` nor the key ``merchantSignature`` -- anywhere in the log: the
    messages, the fields, every record whole (par0 15)."""
    text = "\n".join(str(vars(record)) for record in caplog.records)
    assert "agent.call" in text
    for value in [*PERSON.values(), AGAIN, "recToken", signed, "merchantSignature"]:
        assert value not in text, value


def body_of(line: dict[str, object], raw: bool) -> dict[str, object] | None:
    """The body a line holds: on the test server there, and not empty (the
    pair of what is not in it); on production none."""
    if not raw:
        assert "raw" not in line
        assert "raw_bytes" not in line
        return None
    text = line["raw"]
    assert isinstance(text, str)
    body = json.loads(text)
    assert isinstance(body, dict)
    assert body
    return body


def test_the_stand_s_callback_leaves_nothing_of_the_person(
    log: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """The done-when of DM-321 on the stand's body, on either server: no
    value of the person, no ``recToken``, the order ours. On the test server
    the body is there, each field of the person kept with ``***``, its
    numbers as they came (``"fee":0.02``, ``"amount":1``)."""
    with caplog.at_level(logging.DEBUG):
        verdict = asyncio.run(
            log.connections.parse_callback("c1", RawRequest({}, stand()))
        )
    assert verdict == Verified(
        payment_id=uuid.UUID(ORDER), result="approved", amount=100, currency="UAH"
    )
    [line] = calls(caplog)
    assert line["order"] == ORDER
    assert line["verdict"] == "verified:approved"
    nothing_of_the_person(caplog, signature())
    body = body_of(line, log.connections._raw)
    if body is not None:
        assert body == written()
        assert '"amount":1,' in str(line["raw"])
        assert '"fee":0.02,' in str(line["raw"])


@pytest.mark.parametrize(
    ("status", "code", "result"),
    [
        ("Declined", "1101", "declined"),
        ("Expired", "1100", "expired"),
        ("Refunded", "1100", "declined"),
    ],
)
def test_every_signed_callback_names_its_order_and_no_person(
    log: Log, caplog: pytest.LogCaptureFixture, status: str, code: str, result: str
) -> None:
    """The other signed callbacks of the grid: the same body, the same
    rule."""
    with caplog.at_level(logging.DEBUG):
        asyncio.run(
            log.connections.parse_callback("c1", RawRequest({}, stand(status, code)))
        )
    [line] = calls(caplog)
    assert line["order"] == ORDER
    assert line["verdict"] == f"verified:{result}"
    nothing_of_the_person(caplog, signature(status, code))
    body = body_of(line, log.connections._raw)
    if body is not None:
        assert body == written(status, int(code))


def test_an_unsigned_callback_names_no_order_and_no_person(
    log: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """The same body with a signature that does not hold: refused, no
    order -- its reference is anybody's words -- and nothing of the person,
    the fields of the body cleaned all the same."""
    forged = "0123456789abcdef" * 2
    with caplog.at_level(logging.DEBUG):
        asyncio.run(
            log.connections.parse_callback("c1", RawRequest({}, stand(signed=forged)))
        )
    [line] = calls(caplog)
    assert line["order"] is None
    assert line["verdict"] == "refused:unconfirmed"
    nothing_of_the_person(caplog, forged)
    body = body_of(line, log.connections._raw)
    if body is not None:
        assert body["email"] == "***"


@pytest.mark.parametrize(
    "token", [f'"{AGAIN}"', '""', "null", ""], ids=["a token", "empty", "null", "none"]
)
def test_rec_token_is_in_no_line_whatever_it_is(
    log: Log, caplog: pytest.LogCaptureFixture, token: str
) -> None:
    """``recToken`` a string, empty, ``null``, or none at all: no field of
    that name in any line, on either server -- the field taken out whole,
    not ``***``."""
    with caplog.at_level(logging.DEBUG):
        asyncio.run(
            log.connections.parse_callback("c1", RawRequest({}, stand(token=token)))
        )
    [line] = calls(caplog)
    assert line["order"] == ORDER
    nothing_of_the_person(caplog, signature())
    body = body_of(line, log.connections._raw)
    if body is not None:
        assert "recToken" not in body


def test_the_answer_of_check_status_leaves_nothing_of_the_person(
    log: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """The reconciliation's question: the agent's answer of a found order
    carries the person's fields and its signature as the callback does
    ([S]); its raw body is taken by the hook of the core's client, and
    cleaned the same way."""
    log.answer = stand()
    with caplog.at_level(logging.DEBUG):
        verdict = asyncio.run(log.connections.status("c1", uuid.UUID(ORDER)))
    assert isinstance(verdict, Verified)
    [line] = calls(caplog)
    assert line["order"] == ORDER
    assert line["http_status"] == 200
    nothing_of_the_person(caplog, signature())
    body = body_of(line, log.connections._raw)
    if body is not None:
        assert body == written()
