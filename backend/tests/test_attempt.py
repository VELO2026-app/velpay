"""The form of an attempt already begun, by the key of the attempt (DM-411).

The document of the agent's form shares its window with the agent's script: it
has a key that shows its own attempt and does nothing else. Every answer is
measured beside the whole database -- nothing is written -- and the strict
fake: the agent is never asked.
"""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.agents.interface import PageAction
from app.attempt import attempt_key, payment_of
from app.database import make_engine
from app.main import create_app
from app.settle import settle
from tests.conftest import (
    TEST_ENV,
    client_for,
    make_settings,
    package_tariffs,
    query_scalar,
)
from tests.fakes import AGENTS, connection, profile, script, write_set
from tests.test_attempt_reuse import Clock
from tests.test_callback import REPLY, call, facts, verified
from tests.test_invoice_page import CARD, NOW, QR, SECRETS, make_app, token
from tests.test_payment_page import pay
from tests.test_reconcile_fair import World

FORM = {"key": "zz-open", "session": "zz-session-1"}
ACTION = PageAction(kind="embedded", params=FORM)
BAD = (422, {"code": "bad_signature"})
SHOWN = (200, {"params": {"key": "zz-open", "session": "zz-session-1"}})
SECRET = b"a-secret-of-the-test"
ONE = "00000000-0000-4000-8000-000000000001"
KEY = (
    "eyJwYXltZW50IjogIjAwMDAwMDAwLTAwMDAtNDAwMC04MDAwLTAwMDAwMDAwMDAwMSIsIC"
    "JsYW5nIjogInVrIiwgImtleSI6ICJ0b3B1cC0xIn0.xtmkM_gHjrQw_8zkF-kJ_DYrpcMp"
    "F9R6B-HPm6qcZpY"
)
"""The key of the payment ``ONE``, ``uk``, ``topup-1`` by ``SECRET``, made by
openssl: not by the code."""


@pytest.fixture
def clock() -> Clock:
    return Clock()


def app_of(
    root: Path, url: str, clock: Clock, enabled: bool = True, fixed: int = 5
) -> Iterator[TestClient]:
    """``card`` and ``qr`` over ``c1``; a restart is this again on the same
    database, its connection switched off or its tariff another."""
    channels = [
        {**each, "fee": {"percent": "0", "fixed": fixed, "payer": "person"}}
        for each in (CARD, QR)
    ]
    write_set(root, {"c1": connection(enabled=enabled)}, {"p1": profile(*channels)})
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": SECRETS,
        }
    )
    yield from client_for(create_app(settings, url, AGENTS, clock=clock))


@pytest.fixture
def client(tmp_path: Path, migrated_db: str, clock: Clock) -> Iterator[TestClient]:
    yield from app_of(tmp_path / "set", migrated_db, clock)


def begin(client: TestClient, tok: str | None = None) -> tuple[uuid.UUID, str]:
    """An attempt through ``card``: its payment and its key."""
    script("c1").expect("create_payment", returns=ACTION)
    code, body = pay(client, tok or token())
    assert code == 200
    assert isinstance(body, dict)
    assert list(body["action"]["params"]) == ["attempt"]
    return uuid.UUID(body["payment"]), body["action"]["params"]["attempt"]


def ask(
    client: TestClient, key: object, channel: object = "card"
) -> tuple[int, object]:
    response = client.post(
        "/v1/page/attempt", json={"attempt": key, "channel": channel}
    )
    return response.status_code, response.json()


def everything(url: str) -> list[object]:
    """Every row of the money, as it is."""

    async def read() -> list[object]:
        engine = make_engine(url)
        async with engine.connect() as conn:
            found: list[object] = [
                sorted(
                    (await conn.execute(text(f"SELECT t::text FROM {name} t")))  # noqa: S608
                    .scalars()
                    .all()
                )
                for name in (
                    "invoices",
                    "payments",
                    "payment_actions",
                    "payment_asks",
                    "status_log",
                    "facts",
                    "feed",
                )
            ]
        await engine.dispose()
        return found

    return asyncio.run(read())


# -- the key -----------------------------------------------------------------------


def test_the_key_of_an_attempt_is_written_out() -> None:
    assert attempt_key(ONE, "uk", "topup-1", SECRET) == KEY
    assert payment_of(KEY, SECRET) == (uuid.UUID(ONE), "topup-1")


def test_only_a_key_velpay_signed_names_a_payment() -> None:
    payload, signed = KEY.split(".")
    by_the_token_s = base64.urlsafe_b64encode(
        hmac.new(SECRET, payload.encode(), hashlib.sha256).digest()
    )
    for wrong in (
        None,
        5,
        "",
        ".",
        "x.y",
        payload,
        f"{payload}.",
        f".{signed}",
        f"{payload}.{signed[:-1]}",
        f"{payload}.{signed}=",
        f"{payload}.{signed}.{signed}",
        f"{payload}A.{signed}",
        f"{KEY}\n",
        f"{payload}.\u0456{signed[1:]}",
        f"{payload}.{by_the_token_s.rstrip(b'=').decode()}",
    ):
        assert payment_of(wrong, SECRET) is None, wrong
    assert payment_of(KEY, b"another secret of the test") is None


def test_a_token_is_no_key_and_a_key_is_no_token(
    client: TestClient, migrated_db: str
) -> None:
    """The old address of the document, with the token in it, begins nothing:
    before DM-411, past the term of the attempt, it was a second order."""
    _, key = begin(client)
    before = everything(migrated_db)
    assert ask(client, token()) == BAD
    assert pay(client, key) == BAD
    invoice = client.post("/v1/page/invoice", json={"token": key})
    assert (invoice.status_code, invoice.json()) == BAD
    assert everything(migrated_db) == before
    assert ask(client, key) == SHOWN


def test_the_old_address_past_the_term_begins_no_order(
    client: TestClient, migrated_db: str, clock: Clock
) -> None:
    begin(client)
    clock.move(901)
    before = everything(migrated_db)
    assert ask(client, token()) == BAD
    assert everything(migrated_db) == before


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"[]",
        b"not json",
        b"{}",
        b'{"attempt": "@"}',
        b'{"channel": "card"}',
        b'{"attempt": "@", "channel": "card", "token": "x"}',
        b'{"attempt": "x", "attempt": "@", "channel": "card"}',
        b'{"attempt": null, "channel": "card"}',
        b'{"attempt": ["@"], "channel": "card"}',
        b'{"attempt": "", "channel": "card"}',
        b'{"attempt": "@", "channel": null}',
        b'{"attempt": "@", "channel": ["card"]}',
        b"[" * 5000,
    ],
)
def test_a_body_of_another_form_is_bad_signature(
    client: TestClient, body: bytes
) -> None:
    _, key = begin(client)
    given = body.replace(b"@", key.encode())
    response = client.post("/v1/page/attempt", content=given)
    assert (response.status_code, response.json()) == BAD
    good = b'{"attempt": "@", "channel": "card"}'.replace(b"@", key.encode())
    assert client.post("/v1/page/attempt", content=good).status_code == 200


def test_the_key_is_checked_before_the_database(
    tmp_path: Path, unreachable_url: str
) -> None:
    """The pair: a key of velpay's goes on to the database, which is down."""
    app = make_app(tmp_path / "set", unreachable_url, [CARD])
    secret = TEST_ENV["VELPAY_INVOICE_KEY"].encode()
    for down in client_for(app):
        assert ask(down, KEY) == BAD
        response = down.post(
            "/v1/page/attempt",
            json={"attempt": attempt_key(ONE, "uk", "k", secret), "channel": "card"},
        )
        assert response.status_code == 500


def test_a_key_of_a_payment_that_is_not_there(client: TestClient) -> None:
    key = attempt_key(ONE, "uk", "k", TEST_ENV["VELPAY_INVOICE_KEY"].encode())
    assert ask(client, key) == BAD


@pytest.mark.parametrize("channel", ["qr", "other", "Card", "", "card "])
def test_another_channel_s_document_gets_nothing(
    client: TestClient, channel: str
) -> None:
    """The document of another channel holds another agent's script."""
    _, key = begin(client)
    assert ask(client, key, channel) == BAD
    assert ask(client, key) == SHOWN


# -- while the attempt lives ---------------------------------------------------------


def test_the_form_again_and_again_is_one_attempt(
    client: TestClient, migrated_db: str
) -> None:
    """The document loaded as often as it is: nothing written, the agent
    called once; the page's press of the channel gives the same key."""
    _, key = begin(client)
    before = everything(migrated_db)
    for _ in range(3):
        assert ask(client, key) == SHOWN
    code, body = pay(client, token())
    assert code == 200
    assert isinstance(body, dict)
    assert body["action"] == {
        "kind": "embedded",
        "params": {"attempt": key},
        "url": None,
    }
    assert everything(migrated_db) == before
    payload = json.loads(base64.urlsafe_b64decode(key.split(".")[0] + "=="))
    assert payload == {"payment": body["payment"], "lang": "en", "key": "k-1"}


def test_the_form_lives_until_its_term(client: TestClient, clock: Clock) -> None:
    """``attempt.lifetime_s`` is 900: the last moment before it, and it."""
    _, key = begin(client)
    clock.at = NOW + timedelta(seconds=900) - timedelta(microseconds=1)
    assert ask(client, key) == SHOWN
    clock.at = NOW + timedelta(seconds=900)
    assert ask(client, key) == (422, {"code": "attempt_expired"})


@pytest.mark.parametrize(
    ("enabled", "fixed"), [(False, 5), (True, 6)], ids=["switched off", "a tariff"]
)
def test_what_is_begun_is_shown_whatever_the_configuration_by_then(
    tmp_path: Path, migrated_db: str, clock: Clock, enabled: bool, fixed: int
) -> None:
    """TZ 10.4a, 10.10: an attempt begun ends on its own amount; only new ones
    are not."""
    for first in app_of(tmp_path / "a", migrated_db, clock):
        _, key = begin(first)
    before = everything(migrated_db)[:3]
    for second in app_of(tmp_path / "b", migrated_db, clock, enabled, fixed):
        assert ask(second, key) == SHOWN
    assert everything(migrated_db)[:3] == before


def test_an_invoice_past_its_term_ends_no_attempt(
    client: TestClient, tmp_path: Path, migrated_db: str, clock: Clock
) -> None:
    """The reconciliation made the invoice ``expired`` while the attempt
    lives: the same form -- its late payment is a fact still (TZ 9.6). The
    pair: the token begins nothing any more."""
    tok = token(exp=int(NOW.timestamp()) + 300)
    ident, key = begin(client, tok)
    clock.move(301)
    assert ask(client, key) == SHOWN
    world = World(tmp_path / "world", migrated_db)
    world.at = clock.at

    async def expire() -> int:
        count = await world.reconciler.expire_invoices()
        await world.client.aclose()
        await world.engine.dispose()
        return count

    assert asyncio.run(expire()) == 1
    assert facts(migrated_db)[-1] == "invoice.expired"
    assert ask(client, key) == SHOWN
    assert pay(client, tok) == (422, {"code": "expired"})
    end(client, ident, "approved")
    assert ask(client, key) == (422, {"code": "already_paid"})


# -- the end -------------------------------------------------------------------------


def end(client: TestClient, ident: uuid.UUID, result: str) -> None:
    """The agent's callback of ``result``, taken: both channels charge 5."""
    verdict = verified(ident, result, amount=50_005)
    script("c1").expect("parse_callback", returns=verdict)
    script("c1").expect("callback_reply", returns=REPLY)
    assert call(client)[0] == 200


@pytest.mark.parametrize(
    ("result", "code"),
    [
        ("approved", "already_paid"),
        ("declined", "declined"),
        ("cancelled", "cancelled"),
        ("expired", "attempt_expired"),
        ("failed", "declined"),
    ],
)
def test_an_attempt_at_its_end_is_its_code(
    client: TestClient, migrated_db: str, clock: Clock, result: str, code: str
) -> None:
    """Before its term and after it: what happened, not that time ran out.
    Changed by DM-416: the agent's ``failed`` is ``declined`` (was
    ``agent_unavailable``) -- the person is told what the product is, the code
    of the fact of the same end."""
    ident, key = begin(client)
    end(client, ident, result)
    told = query_scalar(
        migrated_db,
        "SELECT json_agg(json_build_array(type, data ->> 'code')) FROM facts"
        " WHERE kind = 'invoice'",
    )
    if result == "approved":
        assert told == [["invoice.paid", None]]
    else:
        assert told == [["invoice.attempt_failed", code]]
    before = everything(migrated_db)
    assert ask(client, key) == (422, {"code": code})
    clock.move(901)
    assert ask(client, key) == (422, {"code": code})
    assert everything(migrated_db) == before


def test_a_repeat_of_the_agent_s_failure_is_one_fact(
    client: TestClient, migrated_db: str
) -> None:
    ident, key = begin(client)
    for _ in range(2):
        end(client, ident, "failed")
        assert ask(client, key) == (422, {"code": "declined"})
    assert facts(migrated_db) == ["invoice.attempt_failed"]


def test_an_agent_that_did_not_answer_is_unavailable_to_both(
    client: TestClient, migrated_db: str
) -> None:
    """The other way to ``failed`` (DM-416): velpay's own call of the creation
    -- no answer of the agent, so not ``declined``, and no key."""
    script("c1").expect("create_payment", raises=RuntimeError("down"))
    assert pay(client, token()) == (422, {"code": "agent_unavailable"})
    told = "SELECT data ->> 'code' FROM facts WHERE kind = 'invoice'"
    assert query_scalar(migrated_db, told) == "agent_unavailable"
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "failed"


def test_an_invoice_paid_by_another_attempt_shows_no_form(client: TestClient) -> None:
    """The other attempt lives, and would be a second charge."""
    _, key = begin(client)
    script("c1").expect(
        "create_payment",
        returns=PageAction(kind="frame", url="https://pay.fake-agent.example/2"),
    )
    code, body = pay(client, token(), "qr")
    assert code == 200
    assert isinstance(body, dict)
    end(client, uuid.UUID(body["payment"]), "approved")
    assert ask(client, key) == (422, {"code": "already_paid"})


def test_a_callback_in_the_middle_neither_waits_nor_is_moved(
    client: TestClient, migrated_db: str
) -> None:
    """The race of the card: a success settled and not yet committed holds the
    invoice and the payment -- the form is answered at once, by what was
    committed; after the commit it is ``already_paid``; one fact."""
    ident, key = begin(client)

    async def go() -> tuple[int, object]:
        engine = make_engine(migrated_db)
        async with engine.begin() as conn:
            assert await settle(
                conn, ident, verified(ident, amount=50_005), "c1", 900, NOW
            ) == ("applied")
            async with asyncio.timeout(5):
                during = await asyncio.to_thread(ask, client, key)
        await engine.dispose()
        return during

    assert asyncio.run(go()) == SHOWN
    for _ in range(2):
        assert ask(client, key) == (422, {"code": "already_paid"})
    assert facts(migrated_db) == ["invoice.paid"]


@pytest.mark.parametrize("result", ["shown", "ended", "refused"])
def test_the_key_and_the_form_are_in_no_line_of_the_log(
    client: TestClient, caplog: pytest.LogCaptureFixture, result: str
) -> None:
    caplog.set_level(logging.DEBUG)
    ident, key = begin(client)
    if result == "ended":
        end(client, ident, "declined")
    given = f"{key}x" if result == "refused" else key
    assert ask(client, given)[0] == (200 if result == "shown" else 422)
    shown = "".join(f"{r.getMessage()}{r.__dict__}" for r in caplog.records)
    assert "agent.call" in shown
    for hidden in (key.split(".")[0], key.split(".")[1], "zz-session-1"):
        assert hidden not in shown
