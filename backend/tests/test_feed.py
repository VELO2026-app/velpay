"""The feed of facts for the product (DM-259, contract v0.8 4.1-4.6): the key,
readiness, reading, the long poll, the acknowledgement.

The facts are written by ``app.ledger`` -- the writers' own functions -- on an
engine of the test, apart from the app. The expected answers are written out
as the product receives them.
"""

import asyncio
import json
import logging
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import make_engine
from app.ledger import append_fact, create_invoice
from app.main import create_app
from app.models import THREE_YEARS_S
from tests.conftest import MARKER, TEST_ENV, client_for, execute, make_settings

KEY = TEST_ENV["VELPAY_API_KEY"]
AUTH = {"Authorization": f"Bearer {KEY}"}
AT = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
IAT = 1_765_000_000
Fact = tuple[str, dict[str, object]]


@pytest.fixture
def client(migrated_db: str) -> Iterator[TestClient]:
    """The app of the tests' package (no channel): its start publishes the
    profile -- fact 1, already in the feed."""
    yield from client_for(create_app(make_settings(TEST_ENV), migrated_db))


def write(url: str, *facts: Fact, key: str = "k-1") -> None:
    """``facts`` of the invoice ``key`` (registered first if it is not),
    committed in one transaction."""

    async def go() -> None:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                await create_invoice(
                    conn,
                    key=key,
                    v=1,
                    amount=50_000,
                    currency="EUR",
                    lang="en",
                    iat=IAT,
                    exp=IAT + THREE_YEARS_S,
                    status="open",
                    at=AT,
                )
                for type_, data in facts:
                    await append_fact(conn, type_, key, data, AT)
        finally:
            await engine.dispose()

    asyncio.run(go())


REFUSED: Fact = ("invoice.refused", {"code": "no_method"})
EXPIRED: Fact = ("invoice.expired", {})
PAID: Fact = ("invoice.paid", {"amount": 50_000, "currency": "EUR"})


def feed(url: str) -> list[object]:
    found = execute_row(url, "SELECT last_seq, issued_up_to, acked_up_to FROM feed")
    return list(found)


def execute_row(url: str, statement: str) -> tuple[object, ...]:
    async def go() -> tuple[object, ...]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                return tuple((await conn.execute(text(statement))).one())
        finally:
            await engine.dispose()

    return asyncio.run(go())


def read(client: TestClient, limit: int = 100, wait: int = 0) -> object:
    response = client.get(f"/v1/facts?limit={limit}&wait={wait}", headers=AUTH)
    assert response.status_code == 200, response.text
    return response.json()


def ack(client: TestClient, up_to: object) -> tuple[int, bytes]:
    response = client.post("/v1/facts/ack", json={"up_to": up_to}, headers=AUTH)
    return response.status_code, response.content


def seqs(found: object) -> list[object]:
    assert isinstance(found, dict)
    return [fact["seq"] for fact in found["facts"]]


# -- the key ---------------------------------------------------------------------

REQUESTS = [
    ("GET", "/v1/facts?limit=1&wait=0", None),
    ("POST", "/v1/facts/ack", b'{"up_to": 0}'),
    ("GET", "/v1/profile", None),
]
BAD_KEYS = [
    [],
    [("Authorization", f"Basic {KEY}")],
    [("Authorization", "Bearer")],
    [("Authorization", "Bearer ")],
    [("Authorization", f"Bearer {KEY}x")],
    [("Authorization", f"Bearer {KEY[:-1]}")],
    [("Authorization", f"Bearer  {KEY}")],
    [("Authorization", KEY)],
    [("Authorization", f"Bearer {KEY}"), ("Authorization", f"Bearer {KEY}")],
]


@pytest.mark.parametrize(("method", "path", "body"), REQUESTS)
@pytest.mark.parametrize("headers", BAD_KEYS)
def test_no_key_or_another_is_401_with_no_body(
    client: TestClient,
    migrated_db: str,
    method: str,
    path: str,
    body: bytes | None,
    headers: list[tuple[str, str]],
) -> None:
    before = feed(migrated_db)
    response = client.request(method, path, content=body, headers=headers)
    assert response.status_code == 401
    assert response.content == b""
    assert response.headers["www-authenticate"] == "Bearer"
    assert feed(migrated_db) == before


@pytest.mark.parametrize(("method", "path", "body"), REQUESTS)
@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
def test_the_key_opens_every_request(
    client: TestClient, method: str, path: str, body: bytes | None, scheme: str
) -> None:
    """Pair of the 401: the scheme is case-insensitive (RFC 7235)."""
    response = client.request(
        method, path, content=body, headers={"Authorization": f"{scheme} {KEY}"}
    )
    assert response.status_code == 200


def test_the_key_is_never_logged_nor_answered(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        answers = [
            client.get("/v1/facts?limit=1&wait=0", headers=AUTH),
            client.get("/v1/profile", headers={"Authorization": f"Bearer {KEY}x"}),
            client.post("/v1/facts/ack", content=b"[", headers=AUTH),
        ]
    assert [a.status_code for a in answers] == [200, 401, 422]
    assert not any(MARKER in a.text or MARKER in str(a.headers) for a in answers)
    assert not any(MARKER in str(vars(record)) for record in caplog.records)


# -- readiness -------------------------------------------------------------------


@pytest.mark.parametrize(
    "state", ["client_not_migrated", "client_off_head", "client_db_down"]
)
@pytest.mark.parametrize(("method", "path", "body"), REQUESTS)
def test_not_ready_is_503_with_no_body(
    request: pytest.FixtureRequest,
    state: str,
    method: str,
    path: str,
    body: bytes | None,
) -> None:
    """The conditions of /ready: no database, no revision, not the head."""
    client: TestClient = request.getfixturevalue(state)
    response = client.request(method, path, content=body, headers=AUTH)
    assert response.status_code == 503
    assert response.content == b""


@pytest.mark.parametrize("state", ["client_not_migrated", "client_db_down"])
def test_the_key_is_checked_before_readiness(
    request: pytest.FixtureRequest, state: str
) -> None:
    client: TestClient = request.getfixturevalue(state)
    response = client.get("/v1/facts?limit=1&wait=0")
    assert response.status_code == 401


def test_a_failure_of_the_database_in_a_request_is_503_logged(
    client: TestClient, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Ready by the revision, and then the table is not there."""
    execute(migrated_db, "ALTER TABLE facts RENAME TO facts_gone")
    with caplog.at_level(logging.ERROR):
        response = client.get("/v1/facts?limit=1&wait=0", headers=AUTH)
    assert response.status_code == 503
    assert response.content == b""
    found = [r for r in caplog.records if getattr(r, "event", "") == "feed.db_error"]
    assert [r.ctx for r in found] == [  # type: ignore[attr-defined]
        {"error": "ProgrammingError", "refused": 1}
    ]


# -- the form of a request -------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "",
        "limit=1",
        "wait=0",
        "limit=0&wait=0",
        "limit=101&wait=0",
        "limit=1&wait=31",
        "limit=-1&wait=0",
        "limit=1&wait=-1",
        "limit=1.5&wait=0",
        "limit=a&wait=0",
        "limit=%201&wait=0",
        "limit=01&wait=0",
        "limit=+1&wait=0",
        "limit=&wait=0",
        "limit=1&limit=2&wait=0",
        "limit=1&wait=0&wait=0",
        "limit=1&wait=0&other=1",
    ],
)
def test_a_reading_out_of_form_is_422(
    client: TestClient, migrated_db: str, query: str
) -> None:
    before = feed(migrated_db)
    response = client.get(f"/v1/facts?{query}", headers=AUTH)
    assert response.status_code == 422
    assert response.json() == {"code": "bad_request"}
    assert feed(migrated_db) == before


@pytest.mark.parametrize(("limit", "wait"), [(1, 0), (100, 0), (100, 1)])
def test_a_reading_at_the_edges_is_taken(
    client: TestClient, limit: int, wait: int
) -> None:
    assert seqs(read(client, limit, wait)) == [1]


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"[",
        b"[1]",
        b'"x"',
        b"{}",
        b'{"up_to": -1}',
        b'{"up_to": 1.0}',
        b'{"up_to": true}',
        b'{"up_to": "1"}',
        b'{"up_to": null}',
        b'{"up_to": 1, "x": 1}',
        b'{"up_to": 1, "up_to": 1}',
        b'{"up_to": 9223372036854775808}',
        b'{"up_to": NaN}',
        b"\xff",
    ],
)
def test_an_acknowledgement_out_of_form_is_422(
    client: TestClient, migrated_db: str, body: bytes
) -> None:
    read(client)
    before = feed(migrated_db)
    response = client.post("/v1/facts/ack", content=body, headers=AUTH)
    assert response.status_code == 422
    assert response.json() == {"code": "bad_request"}
    assert feed(migrated_db) == before


# -- reading ---------------------------------------------------------------------


def test_the_facts_come_as_the_contract_writes_them(
    client: TestClient, migrated_db: str
) -> None:
    """Fact 1 is the start's profile (no key); 2 and 3 of the invoice k-1."""
    write(migrated_db, REFUSED, PAID)
    found = read(client)
    assert isinstance(found, dict)
    assert found["more"] is False
    facts = found["facts"]
    for fact in facts:
        assert uuid.UUID(fact.pop("id"))
    profile = facts[0]
    assert profile.pop("at").endswith("Z")
    assert profile == {
        "seq": 1,
        "kind": "profile",
        "type": "profile.changed",
        "data": {
            "currency": "EUR",
            "min": None,
            "max": None,
            "external_hosts": [],
            "channels": [],
        },
    }
    assert facts[1:] == [
        {
            "seq": 2,
            "kind": "invoice",
            "type": "invoice.refused",
            "at": "2026-12-08T10:00:00Z",
            "key": "k-1",
            "data": {"code": "no_method"},
        },
        {
            "seq": 3,
            "kind": "invoice",
            "type": "invoice.paid",
            "at": "2026-12-08T10:00:00Z",
            "key": "k-1",
            "data": {"amount": 50_000, "currency": "EUR"},
        },
    ]
    assert feed(migrated_db) == [3, 3, 0]


def test_no_unacknowledged_fact_is_an_empty_answer(
    client: TestClient, migrated_db: str
) -> None:
    assert ack(client, 0)[0] == 200
    read(client)
    ack(client, 1)
    before = feed(migrated_db)
    assert read(client) == {"facts": [], "more": False}
    assert feed(migrated_db) == before == [1, 1, 1]


def test_at_most_limit_and_more_behind(client: TestClient, migrated_db: str) -> None:
    write(migrated_db, REFUSED, EXPIRED, PAID)
    found = read(client, limit=2)
    assert seqs(found) == [1, 2]
    assert found["more"] is True  # type: ignore[index]
    assert feed(migrated_db) == [4, 2, 0]
    found = read(client, limit=4)
    assert seqs(found) == [1, 2, 3, 4]
    assert found["more"] is False  # type: ignore[index]


def test_read_again_without_an_acknowledgement_the_same_facts_come(
    client: TestClient, migrated_db: str
) -> None:
    """Twin REPEAT: the product fell between its write and its ack (4.4)."""
    write(migrated_db, REFUSED, PAID)
    first, second = read(client), read(client)
    assert first == second
    assert seqs(first) == [1, 2, 3]
    assert feed(migrated_db) == [3, 3, 0]


def test_the_facts_of_one_invoice_and_its_late_facts_come_in_order(
    client: TestClient, migrated_db: str
) -> None:
    """Several facts of k-1, a fact of k-2 between them, and a late payment
    of k-1 after its expiry (5.3): in the order of the feed."""
    write(migrated_db, REFUSED, key="k-1")
    write(migrated_db, EXPIRED, key="k-2")
    write(migrated_db, EXPIRED, PAID, key="k-1")
    found = read(client)
    assert isinstance(found, dict)
    assert [(f["seq"], f.get("key"), f["type"]) for f in found["facts"]] == [
        (1, None, "profile.changed"),
        (2, "k-1", "invoice.refused"),
        (3, "k-2", "invoice.expired"),
        (4, "k-1", "invoice.expired"),
        (5, "k-1", "invoice.paid"),
    ]


def test_a_fact_is_delivered_again_never_doubled(
    client: TestClient, migrated_db: str
) -> None:
    """The same ``id`` on every delivery; one row per fact."""
    write(migrated_db, PAID)
    ids = [[f["id"] for f in read(client)["facts"]] for _ in range(3)]  # type: ignore[index]
    assert ids[0] == ids[1] == ids[2]
    assert len(set(ids[0])) == 2
    assert execute_row(
        migrated_db, "SELECT count(*), count(DISTINCT id) FROM facts"
    ) == (2, 2)


# -- the long poll ---------------------------------------------------------------


def _in_background(
    client: TestClient, path: str
) -> tuple[threading.Thread, dict[str, object]]:
    out: dict[str, object] = {}

    def go() -> None:
        started = time.monotonic()
        out["response"] = client.get(path, headers=AUTH)
        out["took"] = time.monotonic() - started

    thread = threading.Thread(target=go)
    thread.start()
    return thread, out


def test_a_fact_committed_while_waiting_wakes_the_reader(
    client: TestClient, migrated_db: str
) -> None:
    read(client)
    ack(client, 1)
    thread, out = _in_background(client, "/v1/facts?limit=10&wait=10")
    time.sleep(0.5)
    write(migrated_db, PAID)
    thread.join(15)
    response = out["response"]
    assert response.status_code == 200  # type: ignore[attr-defined]
    assert seqs(response.json()) == [2]  # type: ignore[attr-defined]
    assert out["took"] < 5  # type: ignore[operator]


def test_no_fact_while_waiting_is_an_empty_answer_after_wait(
    client: TestClient,
) -> None:
    read(client)
    ack(client, 1)
    started = time.monotonic()
    assert read(client, wait=1) == {"facts": [], "more": False}
    assert 0.9 <= time.monotonic() - started < 3


def test_a_fact_rolled_back_wakes_no_one(client: TestClient, migrated_db: str) -> None:
    """The notification goes out at COMMIT only."""
    read(client)
    ack(client, 1)
    thread, out = _in_background(client, "/v1/facts?limit=10&wait=2")
    time.sleep(0.5)

    async def rolled_back() -> None:
        engine = make_engine(migrated_db)
        try:
            async with engine.connect() as conn:
                await create_invoice(
                    conn,
                    key="k-9",
                    v=1,
                    amount=1,
                    currency="EUR",
                    lang="en",
                    iat=IAT,
                    exp=IAT + 1,
                    status="open",
                    at=AT,
                )
                await append_fact(conn, "invoice.expired", "k-9", {}, AT)
                await conn.rollback()
        finally:
            await engine.dispose()

    asyncio.run(rolled_back())
    thread.join(10)
    assert out["response"].json() == {"facts": [], "more": False}  # type: ignore[attr-defined]
    assert out["took"] >= 1.9  # type: ignore[operator]


def test_with_facts_there_a_waiting_reading_answers_at_once(client: TestClient) -> None:
    started = time.monotonic()
    assert seqs(read(client, wait=10)) == [1]
    assert time.monotonic() - started < 2


# -- the acknowledgement ---------------------------------------------------------


def test_an_acknowledged_fact_does_not_come_again(
    client: TestClient, migrated_db: str
) -> None:
    write(migrated_db, REFUSED, PAID)
    read(client, limit=2)
    assert ack(client, 2) == (200, b'{"acked_up_to":2}')
    assert seqs(read(client)) == [3]
    assert feed(migrated_db) == [3, 3, 2]


def test_an_acknowledgement_ahead_of_what_was_issued_is_409(
    client: TestClient, migrated_db: str
) -> None:
    write(migrated_db, REFUSED, PAID)
    read(client, limit=2)
    assert ack(client, 3) == (409, b"")
    assert feed(migrated_db) == [3, 2, 0]
    assert seqs(read(client)) == [1, 2, 3]


@pytest.mark.parametrize(
    ("first", "then", "acked"), [(2, 2, 2), (2, 1, 2), (2, 0, 2), (0, 0, 0)]
)
def test_an_acknowledgement_again_or_back_changes_nothing(
    client: TestClient, migrated_db: str, first: int, then: int, acked: int
) -> None:
    """Twin REPEAT; the answer is the bound now."""
    write(migrated_db, PAID)
    read(client)
    assert ack(client, first)[0] == 200
    assert ack(client, then) == (
        200,
        json.dumps({"acked_up_to": acked}).replace(" ", "").encode(),
    )
    assert feed(migrated_db) == [2, 2, acked]


def test_an_acknowledgement_between_and_at_what_was_issued(
    client: TestClient, migrated_db: str
) -> None:
    write(migrated_db, REFUSED, EXPIRED, PAID)
    read(client)
    assert ack(client, 2) == (200, b'{"acked_up_to":2}')
    assert ack(client, 4) == (200, b'{"acked_up_to":4}')
    assert read(client) == {"facts": [], "more": False}


def test_two_acknowledgements_at_once_go_one_after_the_other(
    client: TestClient, migrated_db: str
) -> None:
    """The feed's row held by another transaction; ``ack 3`` and then
    ``ack 2`` wait for it. The second reads the bound the first left -- not
    the one before it -- and answers 3; neither is an error."""
    write(migrated_db, REFUSED, PAID)
    read(client)
    results: dict[int, tuple[int, bytes]] = {}

    def acking(up_to: int) -> None:
        results[up_to] = ack(client, up_to)

    async def hold() -> None:
        engine = make_engine(migrated_db)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("SELECT 1 FROM feed FOR UPDATE"))
                first = threading.Thread(target=acking, args=(3,))
                first.start()
                await asyncio.sleep(0.5)
                second = threading.Thread(target=acking, args=(2,))
                second.start()
                await asyncio.sleep(0.5)
                assert results == {}
            first.join(10)
            second.join(10)
        finally:
            await engine.dispose()

    asyncio.run(hold())
    assert results == {3: (200, b'{"acked_up_to":3}'), 2: (200, b'{"acked_up_to":3}')}
    assert feed(migrated_db) == [3, 3, 3]
