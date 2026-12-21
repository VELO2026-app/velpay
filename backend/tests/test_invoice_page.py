"""The acceptance of a signed invoice from the page (DM-257): every input of
the grid of the gate, its code, and what is written -- invoices, journal,
facts -- measured in the database.

Tokens are signed here as the product signs them (contract 2.3): base64url
without ``=`` of the JSON, HMAC-SHA256 of that string by the invoice key of
the tests. The clock of the app is fixed at ``NOW``.
"""

import asyncio
import base64
import hashlib
import hmac
import json
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from starlette.types import ASGIApp

from app.agents.registry import Known
from app.configuration.models import Profile
from app.database import make_engine
from app.invoices import accept, check
from app.ledger import append_fact, transition
from app.main import create_app
from tests.conftest import (
    MARKER,
    TEST_ENV,
    client_for,
    make_settings,
    package_tariffs,
    query_scalar,
)
from tests.fakes import AGENTS, channel, connection, profile, write_set
from tests.money import PROFILE_DATA

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
NOW_S = int(NOW.timestamp())
SECRET = TEST_ENV["VELPAY_INVOICE_KEY"].encode()
SECRETS = json.dumps({"c1": {"key": f"{MARKER}-c1"}})

CARD = channel(
    id="card",
    limits={"min": 100, "max": 1_000_000},
    fee={"percent": "1.5", "fixed": 0, "payer": "person"},
)
QR = channel(
    id="qr",
    kind="qr",
    method="m-qr",
    limits={"min": 50_000, "max": None},
    fee={"percent": "0", "fixed": 250, "payer": "person"},
)
CHANNELS = [CARD, QR]
"""Card 1.5% charged 100 .. 1 000 000; +250 from 50 000 charged, no
maximum: an invoice of 50 000 charges 50 750 and 50 250."""


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def fields(**changed: object) -> dict[str, object]:
    found: dict[str, object] = {
        "v": 1,
        "key": "k-1",
        "amount": 50_000,
        "currency": "EUR",
        "lang": "en",
        "iat": NOW_S - 10,
        "exp": NOW_S + 86_400,
    }
    found.update(changed)
    return {key: value for key, value in found.items() if value is not None}


def sign(payload: str, secret: bytes = SECRET) -> str:
    return b64(hmac.new(secret, payload.encode(), hashlib.sha256).digest())


def raw_token(document: str) -> str:
    """A token of ``document`` as it is, signed."""
    payload = b64(document.encode())
    return f"{payload}.{sign(payload)}"


def token(**changed: object) -> str:
    return raw_token(json.dumps(fields(**changed)))


def make_app(
    root: Path,
    url: str,
    channels: list[dict[str, object]],
    currency: str = "EUR",
    role: str = "test",
    agents: Mapping[str, Known] = AGENTS,
) -> ASGIApp:
    """``role`` -- ``VELPAY_SERVER_ROLE``: the test server's log keeps raw
    bodies, any other's never (DM-313); ``agents`` -- the registry, the fake
    of ``tests.fakes`` by default (DM-347: ``PATIENT_AGENTS`` for a fake that
    does work inside a call)."""
    write_set(root, {"c1": connection()}, {"p1": profile(*channels, currency=currency)})
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": SECRETS,
            "VELPAY_SERVER_ROLE": role,
        }
    )
    return create_app(settings, url, agents, clock=lambda: NOW)


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


def post(client: TestClient, body: object) -> tuple[int, object]:
    response = client.post("/v1/page/invoice", json=body)
    return response.status_code, response.json()


def ask(client: TestClient, tok: str) -> tuple[int, object]:
    return post(client, {"token": tok})


def rows(url: str) -> dict[str, list[object]]:
    """What is written: invoices with their status, the journal as
    ``from>to``, the facts of invoices as ``(key, type, data)``.

    Changed by DM-259: the facts of the profile are left out -- the app's
    start publishes ``profile.changed`` before any request
    (tests/test_profile.py measures it); the acceptance writes none."""

    async def go() -> dict[str, list[object]]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                invoices = await conn.execute(
                    text("SELECT key, status FROM invoices ORDER BY key")
                )
                journal = await conn.execute(
                    text(
                        "SELECT coalesce(from_status, '-') || '>' || to_status"
                        " FROM status_log ORDER BY id"
                    )
                )
                facts = await conn.execute(
                    text(
                        "SELECT key, type, data FROM facts WHERE kind = 'invoice'"
                        " ORDER BY seq"
                    )
                )
                return {
                    "invoices": [tuple(row) for row in invoices],
                    "journal": list(journal.scalars()),
                    "facts": [tuple(row) for row in facts],
                }
        finally:
            await engine.dispose()

    return asyncio.run(go())


NOTHING: dict[str, list[object]] = {"invoices": [], "journal": [], "facts": []}


def refused(code: str) -> tuple[int, object]:
    return 422, {"code": code}


# -- the route -----------------------------------------------------------------------


def test_the_route_answers_under_the_request_id(client: TestClient) -> None:
    """First, as the gate said: the route added before PrimerReport.install
    goes through its middleware -- the request's id comes back."""
    response = client.post(
        "/v1/page/invoice", json={"token": token()}, headers={"X-Request-ID": "page-1"}
    )
    assert response.status_code == 200
    assert response.headers["x-request-id"] == "page-1"


# -- a new key -----------------------------------------------------------------------

OPEN_BODY = {
    "invoice": {
        "key": "k-1",
        "amount": 50_000,
        "currency": "EUR",
        "minor_unit": 2,
        "status": "open",
    },
    "channels": [
        {"id": "card", "kind": "card", "charge": 50_750, "fee": 750},
        {"id": "qr", "kind": "qr", "charge": 50_250, "fee": 250},
    ],
}


def test_a_new_key_is_registered_open_with_its_channels(
    client: TestClient, migrated_db: str
) -> None:
    assert ask(client, token()) == (200, OPEN_BODY)
    assert rows(migrated_db) == {
        "invoices": [("k-1", "open")],
        "journal": ["->open"],
        "facts": [],
    }


def test_the_same_token_twice_is_one_invoice(
    client: TestClient, migrated_db: str
) -> None:
    """par0 6.2: the repeat -- one row, one journal row, no fact."""
    assert ask(client, token()) == (200, OPEN_BODY)
    assert ask(client, token()) == (200, OPEN_BODY)
    assert rows(migrated_db) == {
        "invoices": [("k-1", "open")],
        "journal": ["->open"],
        "facts": [],
    }


def test_the_fields_in_another_order_are_the_same_invoice(
    client: TestClient, migrated_db: str
) -> None:
    """Contract 2.3: the signature is over the payload as written, in any
    order of the fields; the invoice is its fields."""
    ask(client, token())
    shuffled = dict(reversed(list(fields().items())))
    assert ask(client, raw_token(json.dumps(shuffled))) == (200, OPEN_BODY)
    assert len(rows(migrated_db)["invoices"]) == 1


# -- refusals of the page alone ------------------------------------------------------

PAYLOAD = b64(json.dumps(fields()).encode())
GOOD_SIGNATURE = sign(PAYLOAD)
_DIGEST = hmac.new(SECRET, PAYLOAD.encode(), hashlib.sha256).digest()
LAST_BYTE_OFF = b64(_DIGEST[:-1] + bytes([_DIGEST[-1] ^ 1]))
"""The right signature with its last byte changed: 32 bytes, one bit off."""


@pytest.mark.parametrize(
    "tok",
    [
        PAYLOAD,  # no dot
        f"{PAYLOAD}.{GOOD_SIGNATURE}.x",  # two dots
        f"{PAYLOAD}.",  # no signature
        f".{GOOD_SIGNATURE}",  # no payload
        f"{PAYLOAD}={'.'}{GOOD_SIGNATURE}",  # padding
        f"{PAYLOAD}.{GOOD_SIGNATURE}=",
        f"{PAYLOAD}.{GOOD_SIGNATURE[:-1]}",  # a signature cut short
        f"{PAYLOAD}.{LAST_BYTE_OFF}",  # one bit of the last byte off
        f"{PAYLOAD}.{sign(PAYLOAD, b'another-key')}",  # another key
        f"{PAYLOAD[:-1]}.{GOOD_SIGNATURE}",  # the payload changed
        f"{PAYLOAD}.{b64(b'x' * 31)}",  # 31 bytes
        f"{PAYLOAD}+.{GOOD_SIGNATURE}",  # not base64url
        f"{PAYLOAD}.{GOOD_SIGNATURE[:-2]}!!",
        "",
    ],
)
def test_a_token_whose_signature_does_not_hold_is_bad_signature(
    client: TestClient, migrated_db: str, tok: str
) -> None:
    """Contract 3.6: no fact and no row -- a key from an unsigned token is
    never trusted."""
    assert ask(client, tok) == refused("bad_signature")
    assert rows(migrated_db) == NOTHING


@pytest.mark.parametrize(
    "body",
    [{}, {"token": 1}, {"token": None}, ["x"], "x", {"token": "a.b", "key": "k"}],
)
def test_a_body_that_is_not_a_token_is_bad_signature(
    client: TestClient, migrated_db: str, body: object
) -> None:
    assert post(client, body) == refused("bad_signature")
    assert rows(migrated_db) == NOTHING


def test_a_body_that_is_not_json_is_bad_signature(
    client: TestClient, migrated_db: str
) -> None:
    response = client.post("/v1/page/invoice", content=b"{not json")
    assert (response.status_code, response.json()) == refused("bad_signature")


@pytest.mark.parametrize(
    "document",
    [
        "not json",
        "[1, 2]",
        '"text"',
        json.dumps(fields())[:-1] + ', "key": "k-2"}',  # a key twice
        json.dumps({**fields(), "extra": 1}),
        json.dumps(fields(lang=None)),
        json.dumps(fields(amount=0)),
        json.dumps(fields(amount=-1)),
        json.dumps(fields(amount=2**63)),
        json.dumps(fields(amount=500.0)),
        json.dumps(fields(amount="500")),
        json.dumps(fields(amount=True)),
        json.dumps(fields(v=2)),
        json.dumps(fields(v=True)),
        json.dumps(fields(key="")),
        json.dumps(fields(key="a" * 65)),
        json.dumps(fields(key="a b")),
        json.dumps(fields(currency="eur")),
        json.dumps(fields(currency="EURO")),
        json.dumps(fields(currency="XTS")),  # no minor unit: no money
        json.dumps(fields(currency="ABC")),  # off the list
        json.dumps(fields(lang="e")),
        json.dumps(fields(lang="english-language")),
        json.dumps(fields(iat=-1)),
        json.dumps(fields(iat=NOW_S + 61, exp=NOW_S + 86_400)),
        json.dumps(fields(exp=NOW_S - 10)),  # exp == iat
        json.dumps(fields(exp=NOW_S - 10 + 94_694_401)),
        '{"v": 1, "key": "k-1", "amount": NaN, "currency": "EUR", "lang": "en",'
        f' "iat": {NOW_S}, "exp": {NOW_S + 1}}}',
    ],
)
def test_a_signed_invoice_out_of_contract_2_2_is_bad_invoice(
    client: TestClient, migrated_db: str, document: str
) -> None:
    assert ask(client, raw_token(document)) == refused("bad_invoice")
    assert rows(migrated_db) == NOTHING


@pytest.mark.parametrize(
    ("iat", "exp"),
    [
        (NOW_S + 60, NOW_S + 86_400),  # iat a minute ahead: the clocks differ
        (NOW_S - 10, NOW_S - 10 + 94_694_400),  # the longest three years
    ],
)
def test_a_signed_invoice_at_the_edge_of_contract_2_2_is_taken(
    client: TestClient, iat: int, exp: int
) -> None:
    status, _ = ask(client, token(iat=iat, exp=exp))
    assert status == 200


@pytest.mark.parametrize("exp", [NOW_S, NOW_S - 1])
def test_an_invoice_past_its_term_is_expired(
    client: TestClient, migrated_db: str, exp: int
) -> None:
    assert ask(client, token(iat=NOW_S - 100, exp=exp)) == refused("expired")
    assert rows(migrated_db) == NOTHING


# -- refusals with a fact ------------------------------------------------------------


def test_another_currency_is_refused_with_its_fact_once(
    client: TestClient, migrated_db: str
) -> None:
    """``bad_currency``: registered refused, the fact once; the repeat writes
    nothing (final)."""
    assert ask(client, token(currency="USD")) == refused("bad_currency")
    assert ask(client, token(currency="USD")) == refused("bad_currency")
    assert rows(migrated_db) == {
        "invoices": [("k-1", "refused")],
        "journal": ["->refused"],
        "facts": [("k-1", "invoice.refused", {"code": "bad_currency"})],
    }


@pytest.mark.parametrize(
    ("amount", "channels"),
    [
        (10, CHANNELS),  # below every minimum
        (2_000_000, [CARD]),  # above every maximum
        (50_000, []),  # no channel at all
    ],
)
def test_no_channel_for_the_amount_is_no_method_with_its_fact(
    tmp_path: Path,
    migrated_db: str,
    amount: int,
    channels: list[dict[str, object]],
) -> None:
    for client in client_for(make_app(tmp_path, migrated_db, channels)):
        assert ask(client, token(amount=amount)) == refused("no_method")
        assert ask(client, token(amount=amount)) == refused("no_method")
    assert rows(migrated_db) == {
        "invoices": [("k-1", "refused")],
        "journal": ["->refused"],
        "facts": [("k-1", "invoice.refused", {"code": "no_method"})],
    }


def test_no_method_is_not_for_ever(tmp_path: Path, migrated_db: str) -> None:
    """Contract 5.2, 6 (v0.7): the same key, once the channels came back,
    opens the invoice -- ``refused -> open`` with its journal row, no new
    fact."""
    for client in client_for(make_app(tmp_path / "a", migrated_db, [])):
        assert ask(client, token()) == refused("no_method")
    for client in client_for(make_app(tmp_path / "b", migrated_db, CHANNELS)):
        assert ask(client, token()) == (200, OPEN_BODY)
        assert ask(client, token()) == (200, OPEN_BODY)
    assert rows(migrated_db) == {
        "invoices": [("k-1", "open")],
        "journal": ["->refused", "refused>open"],
        "facts": [("k-1", "invoice.refused", {"code": "no_method"})],
    }


def test_bad_currency_stays_refused_when_channels_are_there(
    tmp_path: Path, migrated_db: str
) -> None:
    """Refused by ``bad_currency``, then the profile in that currency: the
    refusal is final, the code is the one written."""
    for client in client_for(make_app(tmp_path / "a", migrated_db, CHANNELS)):
        assert ask(client, token(currency="USD")) == refused("bad_currency")
    for client in client_for(
        make_app(tmp_path / "b", migrated_db, CHANNELS, currency="USD")
    ):
        assert ask(client, token(currency="USD")) == refused("bad_currency")
    assert rows(migrated_db)["journal"] == ["->refused"]
    assert len(rows(migrated_db)["facts"]) == 1


@pytest.mark.parametrize(
    "changed",
    [
        {"amount": 50_001},
        {"currency": "USD"},
        {"lang": "uk"},
        {"iat": NOW_S - 11},
        {"exp": NOW_S + 86_401},
    ],
)
def test_the_same_key_with_other_fields_is_a_conflict_written_once(
    client: TestClient, migrated_db: str, changed: dict[str, object]
) -> None:
    """Contract 2.5: ``key_conflict`` -- no row of its own, the fact on the
    key there once; every other conflict of the key writes nothing; the
    invoice there stays as it is."""
    assert ask(client, token())[0] == 200
    assert ask(client, token(**changed)) == refused("key_conflict")
    assert ask(client, token(**changed)) == refused("key_conflict")
    assert ask(client, token(amount=7)) == refused("key_conflict")
    assert rows(migrated_db) == {
        "invoices": [("k-1", "open")],
        "journal": ["->open"],
        "facts": [("k-1", "invoice.refused", {"code": "key_conflict"})],
    }


def test_a_conflict_does_not_count_as_the_invoice_s_refusal(
    tmp_path: Path, migrated_db: str
) -> None:
    """Refused by no_method, then a conflict, then the channels back: the
    invoice's own refusal is no_method -- it opens."""
    for client in client_for(make_app(tmp_path / "a", migrated_db, [])):
        assert ask(client, token()) == refused("no_method")
        assert ask(client, token(amount=7)) == refused("key_conflict")
    for client in client_for(make_app(tmp_path / "b", migrated_db, CHANNELS)):
        assert ask(client, token()) == (200, OPEN_BODY)


# -- the key of an invoice past open -------------------------------------------------


def _move(url: str, key: str, before: str, after: str) -> None:
    async def go() -> None:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                ident = (
                    await conn.execute(
                        text("SELECT id FROM invoices WHERE key = :k FOR UPDATE"),
                        {"k": key},
                    )
                ).scalar_one()
                await transition(conn, "invoice", ident, ident, before, after, NOW)
        finally:
            await engine.dispose()

    asyncio.run(go())


@pytest.mark.parametrize(
    ("status", "code"), [("paid", "already_paid"), ("expired", "expired")]
)
def test_the_key_of_a_paid_or_expired_invoice(
    client: TestClient, migrated_db: str, status: str, code: str
) -> None:
    """``already_paid``, ``expired`` -- the page's alone, nothing written."""
    ask(client, token())
    _move(migrated_db, "k-1", "open", status)
    before = rows(migrated_db)
    assert ask(client, token()) == refused(code)
    assert rows(migrated_db) == before


def test_an_open_invoice_with_no_channel_now(tmp_path: Path, migrated_db: str) -> None:
    """Contract 6 (v0.7): no_method for the page alone, the invoice open; so
    bad_currency after the profile's currency changed."""
    for client in client_for(make_app(tmp_path / "a", migrated_db, CHANNELS)):
        ask(client, token())
    before = rows(migrated_db)
    for client in client_for(make_app(tmp_path / "b", migrated_db, [])):
        assert ask(client, token()) == refused("no_method")
    for client in client_for(
        make_app(tmp_path / "c", migrated_db, CHANNELS, currency="USD")
    ):
        assert ask(client, token()) == refused("bad_currency")
    assert rows(migrated_db) == before


# -- never paid, never expired ------------------------------------------------------


def test_the_page_never_makes_an_invoice_paid_or_expired(
    tmp_path: Path, migrated_db: str
) -> None:
    """par0 6.4: over every input of the grid, in one database, no invoice
    and no journal row reaches paid or expired -- those are the server's."""
    inputs = [
        token(key="a"),
        token(key="a"),
        token(key="a", amount=9),
        token(key="b", currency="USD"),
        token(key="c", amount=10),
        token(key="d", iat=NOW_S - 100, exp=NOW_S),
        raw_token("[]"),
        f"{PAYLOAD}.{sign(PAYLOAD, b'x')}",
    ]
    for client in client_for(make_app(tmp_path / "a", migrated_db, CHANNELS)):
        for each in inputs:
            ask(client, each)
    for client in client_for(make_app(tmp_path / "b", migrated_db, [])):
        for each in inputs:
            ask(client, each)
    written = rows(migrated_db)
    assert written["invoices"], "the grid wrote invoices"
    statuses = {str(row[1]) for row in written["invoices"] if isinstance(row, tuple)}
    targets = {str(row).split(">")[1] for row in written["journal"]}
    assert statuses.isdisjoint({"paid", "expired"})
    assert targets.isdisjoint({"paid", "expired"})


# -- the race of two equal requests -------------------------------------------------


def _profile_of(channels: list[dict[str, object]]) -> Profile:
    return Profile.model_validate(profile(*channels))


def test_two_equal_requests_at_once_make_one_invoice(migrated_db: str) -> None:
    """A inserts and holds its transaction; B, the same token, waits on the
    key; A commits; B finds the row -- one invoice, one journal row."""

    async def go() -> None:
        engine = make_engine(migrated_db)
        a, b = await engine.connect(), await engine.connect()
        try:
            await b.execute(text("SET lock_timeout = '10s'"))
            prof = _profile_of(CHANNELS)
            first = await accept(a, check(token(), SECRET, NOW), prof, {"c1"}, NOW)
            assert first.status == "open"
            second = asyncio.create_task(
                accept(b, check(token(), SECRET, NOW), prof, {"c1"}, NOW)
            )
            await asyncio.sleep(0.5)
            assert not second.done()  # B waits for A on the key
            await a.commit()
            outcome = await second
            await b.commit()
            assert (outcome.status, outcome.code) == ("open", None)
        finally:
            await a.close()
            await b.close()
            await engine.dispose()

    asyncio.run(go())
    assert rows(migrated_db) == {
        "invoices": [("k-1", "open")],
        "journal": ["->open"],
        "facts": [],
    }


def test_the_acceptance_and_the_fact_of_the_profile_do_not_deadlock(
    migrated_db: str,
) -> None:
    """The order of locks: the acceptance takes the invoice, then the feed;
    a writer of the profile's fact takes the feed alone and waits."""

    async def go() -> None:
        engine = make_engine(migrated_db)
        a, b = await engine.connect(), await engine.connect()
        try:
            await b.execute(text("SET lock_timeout = '10s'"))
            outcome = await accept(
                a,
                check(token(amount=10), SECRET, NOW),
                _profile_of(CHANNELS),
                {"c1"},
                NOW,
            )
            assert outcome.code == "no_method"  # the fact holds the feed
            profile_fact = asyncio.create_task(
                append_fact(b, "profile.changed", None, dict(PROFILE_DATA), NOW)
            )
            await asyncio.sleep(0.5)
            assert not profile_fact.done()
            await a.commit()
            assert await profile_fact == 2
            await b.commit()
        finally:
            await a.close()
            await b.close()
            await engine.dispose()

    asyncio.run(go())
    # Changed by DM-259: every fact, read here -- rows() leaves the profile's
    # out.
    types = "SELECT string_agg(type, ',' ORDER BY seq) FROM facts"
    assert query_scalar(migrated_db, types) == "invoice.refused,profile.changed"
