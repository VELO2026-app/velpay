"""The perimeter (DM-278): what anyone outside may send costs no error of the
service and no connection it does not need.

* The bodies of ``/v1/page/*`` are read strictly (``app.strict_json``): a
  key twice or nesting too deep is ``bad_signature``, as any body not of the
  form -- before, a key twice was taken (the last value) and deep nesting
  was a 500. The body of an acknowledgement nested too deep is ``422``.
* The token is checked before a transaction is opened
  (``app.invoices.check``): a token not signed is its code even when the
  database is down -- before, it was a 500.
* The app's pool (``app.database.make_pool``): its sizes; a connection the
  server dropped is replaced, not handed out (``pool_pre_ping``); a pool with
  no connection left is a failure of the database to the agent's callback --
  ``503``, not a 500.
"""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncConnection

import app.database as database
from app.agents.interface import RawReply, Verified
from app.main import create_app
from app.state import PageState
from tests.conftest import TEST_ENV, client_for, execute, make_settings
from tests.fakes import script
from tests.test_callback import BODY, attempt
from tests.test_feed import AUTH
from tests.test_invoice_page import CHANNELS, NOW_S, make_app, token

DEEP = 60_000
"""Deeper than the recursion of ``json.loads``: it raises ``RecursionError``.
Changed by DM-316: was 200 000 -- a body over ``MAX_BODY_BYTES`` (65 536) is
refused by size before it is read (``tests/test_body_limit.py``); 60 000
levels with their prefix stay under it and still reach the parser."""

REFUSED = (422, {"code": "bad_signature"})


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


def post(client: TestClient, path: str, raw: bytes) -> tuple[int, object]:
    response = client.post(
        path, content=raw, headers={"content-type": "application/json"}
    )
    return response.status_code, response.json()


# -- the bodies ----------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/v1/page/invoice", "/v1/page/payment"])
def test_a_key_twice_in_the_body_is_bad_signature(
    client: TestClient, path: str
) -> None:
    """Changed by DM-278: before, the last ``token`` was taken."""
    extra = ', "channel": "card"' if path.endswith("payment") else ""
    raw = f'{{"token": "x", "token": "{token()}"{extra}}}'.encode()
    assert post(client, path, raw) == REFUSED


@pytest.mark.parametrize("path", ["/v1/page/invoice", "/v1/page/payment"])
@pytest.mark.parametrize(
    "raw", [b"[" * DEEP, b'{"token":' + b"[" * DEEP], ids=["a list", "in the token"]
)
def test_a_body_nested_too_deep_is_bad_signature(
    client: TestClient, path: str, raw: bytes
) -> None:
    assert post(client, path, raw) == REFUSED


def test_the_body_of_the_form_is_taken(client: TestClient) -> None:
    """The pair of the two above: the same endpoint, the body of its form."""
    status, body = post(
        client, "/v1/page/invoice", json.dumps({"token": token()}).encode()
    )
    assert status == 200
    assert isinstance(body, dict) and body["invoice"]["status"] == "open"


def test_an_acknowledgement_nested_too_deep_is_422(migrated_db: str) -> None:
    """Changed by DM-278: before, a 500."""
    for feed in client_for(create_app(make_settings(TEST_ENV), migrated_db)):
        response = feed.post(
            "/v1/facts/ack",
            content=b'{"up_to":' + b"[" * DEEP,
            headers={**AUTH, "content-type": "application/json"},
        )
        assert (response.status_code, response.json()) == (
            422,
            {"code": "bad_request"},
        )
        good = feed.post("/v1/facts/ack", json={"up_to": 0}, headers=AUTH)
        assert good.status_code == 200


# -- the token before the database ---------------------------------------------------


@pytest.fixture
def down(tmp_path: Path, unreachable_url: str) -> Iterator[TestClient]:
    """The app over a database that refuses every connection."""
    yield from client_for(make_app(tmp_path / "set", unreachable_url, CHANNELS))


@pytest.mark.parametrize(
    ("tok", "code"),
    [
        ("x.y", "bad_signature"),
        ("", "bad_signature"),
        (token(amount=0), "bad_invoice"),
        (token(exp=NOW_S - 1), "expired"),
    ],
)
@pytest.mark.parametrize("path", ["/v1/page/invoice", "/v1/page/payment"])
def test_a_token_refused_is_its_code_with_the_database_down(
    down: TestClient, path: str, tok: str, code: str
) -> None:
    body = (
        {"token": tok, "channel": "card"}
        if path.endswith("payment")
        else {"token": tok}
    )
    response = down.post(path, json=body)
    assert (response.status_code, response.json()) == (422, {"code": code})


def test_a_signed_token_still_needs_the_database(down: TestClient) -> None:
    """The pair: a token of the form goes on to the database, which is down
    -- not a code of the token (the page's 500 is not of this card)."""
    assert down.post("/v1/page/invoice", json={"token": token()}).status_code == 500


# -- the pool ------------------------------------------------------------------------


def test_the_numbers_of_the_pool() -> None:
    assert (
        database.POOL_SIZE,
        database.POOL_OVERFLOW,
        database.POOL_TIMEOUT_S,
        database.POOL_RECYCLE_S,
    ) == (10, 10, 2.0, 1800)


def test_the_app_takes_the_pool(client: TestClient) -> None:
    state = client.app.app.state.page  # type: ignore[attr-defined]
    assert isinstance(state, PageState)
    pool = state.engine.pool
    assert (pool.size(), pool._max_overflow, pool._timeout) == (10, 10, 2.0)  # type: ignore[attr-defined]
    assert pool._pre_ping is True


def test_a_connection_the_server_dropped_is_replaced(
    client: TestClient, migrated_db: str
) -> None:
    """A request leaves its connection in the pool; the server ends every
    other backend of the role; the next request works -- the dropped
    connection was pinged and replaced."""
    assert client.post("/v1/page/invoice", json={"token": token()}).status_code == 200
    execute(
        migrated_db,
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
        " WHERE usename = current_user AND pid <> pg_backend_pid()"
        " AND datname = current_database()",
    )
    again = client.post("/v1/page/invoice", json={"token": token(key="k-2")})
    assert again.status_code == 200


@pytest.fixture
def one(
    tmp_path: Path, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[TestClient]:
    """The app with a pool of one connection and a short wait."""
    monkeypatch.setattr(database, "POOL_SIZE", 1)
    monkeypatch.setattr(database, "POOL_OVERFLOW", 0)
    monkeypatch.setattr(database, "POOL_TIMEOUT_S", 0.2)
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


def test_a_pool_with_no_connection_left_is_503_to_the_callback(
    one: TestClient,
) -> None:
    payment = attempt(one)
    state = one.app.app.state.page  # type: ignore[attr-defined]
    assert isinstance(state, PageState)
    portal = one.portal
    assert portal is not None
    held: AsyncConnection = portal.call(state.engine.connect)
    try:
        script("c1").expect(
            "parse_callback",
            returns=Verified(
                payment_id=payment, result="approved", amount=50_750, currency="EUR"
            ),
        )
        response = one.post(
            "/v1/callback/c1", content=BODY, headers={"x-signature": "sig-1"}
        )
        assert (response.status_code, response.content) == (503, b"")
    finally:
        portal.call(held.close)


def test_the_same_callback_with_the_connection_back_is_taken(one: TestClient) -> None:
    """The pair: the pool of one, free -- the callback settles."""
    payment = attempt(one)
    script("c1").expect(
        "parse_callback",
        returns=Verified(
            payment_id=payment, result="approved", amount=50_750, currency="EUR"
        ),
    )
    script("c1").expect(
        "callback_reply", returns=RawReply(status=200, headers={}, body=b"ok")
    )
    response = one.post("/v1/callback/c1", content=BODY, headers={"x-signature": "s"})
    assert (response.status_code, response.content) == (200, b"ok")
