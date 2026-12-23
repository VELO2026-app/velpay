"""The agent's callback (DM-260, ``POST /v1/callback/{connection}``): through
the connection's adapter and the boundary to ``settle``; taken -- the
adapter's reply, after the commit; not taken -- velpay's own ``503`` with no
body, the adapter's reply never asked for. The body is never stored nor
logged: the log has its sha256.

A payment is made first by the page (the strict fake creates it), 50 750 EUR
charged for an invoice of 50 000 EUR.
"""

import asyncio
import hashlib
import logging
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.agents.interface import (
    CallbackRefused,
    PageAction,
    RawReply,
    RawRequest,
    Verified,
)
from app.database import make_engine
from tests.conftest import MARKER, client_for, execute, query_scalar
from tests.fakes import ANY, connection, script
from tests.test_invoice_page import CARD, CHANNELS, make_app, token
from tests.test_payment_page import rows
from tests.test_profile import app_on

REPLY = RawReply(status=200, headers={"content-type": "text/plain"}, body=b"accept")
BODY = (
    f'{{"order": "...", "email": "{MARKER}@payer.example",'
    f' "phone": "+{MARKER}", "card": "{MARKER}-4444"}}'
).encode()


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


def attempt(client: TestClient) -> uuid.UUID:
    script("c1").expect(
        "create_payment",
        returns=PageAction(kind="external", url="https://pay.fake-agent.example/p"),
    )
    response = client.post(
        "/v1/page/payment", json={"token": token(), "channel": "card"}
    )
    assert response.status_code == 200
    return uuid.UUID(response.json()["payment"])


def verified(
    ident: uuid.UUID,
    result: str = "approved",
    amount: int = 50_750,
    currency: str = "EUR",
) -> Verified:
    return Verified(payment_id=ident, result=result, amount=amount, currency=currency)  # type: ignore[arg-type]


def call(client: TestClient, connection_id: str = "c1") -> tuple[int, bytes]:
    response = client.post(
        f"/v1/callback/{connection_id}",
        content=BODY,
        headers={"x-signature": "sig-1"},
    )
    return response.status_code, response.content


def facts(url: str) -> list[object]:
    found = query_scalar(
        url,
        "SELECT coalesce(json_agg(type ORDER BY seq), '[]') FROM facts"
        " WHERE kind = 'invoice'",
    )
    assert isinstance(found, list)
    return found


# -- taken ---------------------------------------------------------------------------


def test_a_verified_callback_is_settled_and_taken(
    client: TestClient, migrated_db: str
) -> None:
    ident = attempt(client)
    verdict = verified(ident)
    script("c1").expect("parse_callback", returns=verdict).expect(
        "callback_reply", given=verdict, returns=REPLY
    )
    assert call(client) == (200, b"accept")
    taken = script("c1").taken
    raw = taken[1][1]
    assert isinstance(raw, RawRequest)
    assert raw.body == BODY
    assert raw.headers["x-signature"] == "sig-1"
    assert rows(migrated_db) == {
        "payments": [("card", "c1", 50_750, 750, "EUR", "approved")],
        "journal": ["->created", "created>pending", "pending>approved"],
        "facts": [("invoice.paid", {"amount": 50_000, "currency": "EUR"})],
    }


def test_the_same_callback_again_is_taken_and_writes_nothing(
    client: TestClient, migrated_db: str
) -> None:
    """Twin REPEAT: the agent may send a callback more than once, on no
    schedule; velpay counts on no repeat (TZ 13.2)."""
    ident = attempt(client)
    verdict = verified(ident)
    for _ in range(3):
        script("c1").expect("parse_callback", returns=verdict).expect(
            "callback_reply", given=verdict, returns=REPLY
        )
        assert call(client) == (200, b"accept")
    assert facts(migrated_db) == ["invoice.paid"]
    assert rows(migrated_db)["journal"] == [
        "->created",
        "created>pending",
        "pending>approved",
    ]


def test_a_callback_of_no_payment_is_taken_and_writes_nothing(
    client: TestClient, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    attempt(client)
    other = verified(uuid.UUID("00000000-0000-4000-8000-0000000000ff"))
    script("c1").expect("parse_callback", returns=other).expect(
        "callback_reply", given=other, returns=REPLY
    )
    with caplog.at_level(logging.WARNING):
        assert call(client) == (200, b"accept")
    assert facts(migrated_db) == []
    found = [
        getattr(r, "ctx", None)
        for r in caplog.records
        if getattr(r, "event", "") == "callback.unknown_payment"
    ]
    assert found == [
        {"connection": "c1", "payment": "00000000-0000-4000-8000-0000000000ff"}
    ]


# -- not taken -----------------------------------------------------------------------


@pytest.mark.parametrize("reason", ["unconfirmed", "form"])
def test_a_refused_callback_is_not_taken(
    client: TestClient, migrated_db: str, reason: str
) -> None:
    """Changed by DM-278: the reason ``signature`` is ``unconfirmed`` now."""
    attempt(client)
    script("c1").expect("parse_callback", returns=CallbackRefused(reason=reason))  # type: ignore[arg-type]
    assert call(client) == (503, b"")
    assert rows(migrated_db)["payments"] == [
        ("card", "c1", 50_750, 750, "EUR", "pending")
    ]
    assert facts(migrated_db) == []


@pytest.mark.parametrize(
    ("amount", "currency"), [(50_000, "EUR"), (50_751, "EUR"), (50_750, "USD")]
)
@pytest.mark.parametrize("result", ["approved", "declined"])
def test_a_callback_not_of_its_payment_is_not_taken_and_alarms(
    client: TestClient,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    amount: int,
    currency: str,
    result: str,
) -> None:
    ident = attempt(client)
    script("c1").expect(
        "parse_callback", returns=verified(ident, result, amount, currency)
    )
    with caplog.at_level(logging.ERROR):
        assert call(client) == (503, b"")
    assert rows(migrated_db)["payments"] == [
        ("card", "c1", 50_750, 750, "EUR", "pending")
    ]
    assert facts(migrated_db) == []
    alarms = [
        r for r in caplog.records if getattr(r, "event", "") == "callback.mismatch"
    ]
    assert [r.levelname for r in alarms] == ["ERROR"]
    health = client.get("/health").json()["details"]["connections"]
    assert health == {"c1": {"state": "healthy", "failures": 0}}


def test_a_callback_through_another_connection_is_not_taken(
    tmp_path: Path, migrated_db: str
) -> None:
    """The payment is of c1; the verdict comes through c3."""
    with app_on(
        migrated_db,
        tmp_path / "set",
        [CARD, {**CARD, "id": "card3", "connection": "c3"}],
        {"c1": connection(), "c3": connection(account="acc-3")},
    ) as two:
        ident = attempt(two)
        script("c3").expect("parse_callback", returns=verified(ident))
        assert call(two, "c3") == (503, b"")
    assert facts(migrated_db) == []


@pytest.mark.parametrize("connection_id", ["c9", "C1", "nope"])
def test_a_callback_of_no_connection_asks_no_adapter(
    client: TestClient, connection_id: str
) -> None:
    attempt(client)
    assert call(client, connection_id) == (503, b"")


def test_a_disabled_connection_takes_no_callback(
    tmp_path: Path, migrated_db: str
) -> None:
    """Changed by DM-285: a disabled connection with its secrets is
    finishing and takes its callbacks (``tests/test_finishing.py``); the one
    that takes none is now the disabled connection without its secrets, with
    no adapter -- before, ``app_on`` gave ``c2`` its secrets."""
    with app_on(
        migrated_db,
        tmp_path / "set",
        [CARD, {**CARD, "id": "card2", "connection": "c2"}],
        {"c1": connection(), "c2": connection(enabled=False)},
        without=["c2"],
    ) as client:
        assert call(client, "c2") == (503, b"")


def test_a_broken_parse_is_not_taken(client: TestClient, migrated_db: str) -> None:
    attempt(client)
    script("c1").expect("parse_callback", given=ANY, raises=RuntimeError("x"))
    assert call(client) == (503, b"")
    assert facts(migrated_db) == []


def test_a_failure_of_the_database_is_not_taken(
    client: TestClient, migrated_db: str
) -> None:
    ident = attempt(client)
    execute(migrated_db, "ALTER TABLE payments RENAME TO payments_gone")
    script("c1").expect("parse_callback", returns=verified(ident))
    assert call(client) == (503, b"")


def test_a_broken_reply_is_not_taken_but_the_outcome_is_kept(
    client: TestClient, migrated_db: str
) -> None:
    """The commit comes first: whether the agent sends it again or not (TZ
    13.2), the outcome is there, and a repeat writes nothing."""
    ident = attempt(client)
    verdict = verified(ident)
    script("c1").expect("parse_callback", returns=verdict).expect(
        "callback_reply", given=verdict, raises=RuntimeError("x")
    )
    assert call(client) == (503, b"")
    assert facts(migrated_db) == ["invoice.paid"]


# -- the body ------------------------------------------------------------------------


@pytest.fixture
def production(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(
        make_app(tmp_path / "set", migrated_db, CHANNELS, role="prod")
    )


@pytest.mark.parametrize("server", ["production", "client"])
def test_the_body_is_never_logged_its_hash_is(
    server: str, request: pytest.FixtureRequest, caplog: pytest.LogCaptureFixture
) -> None:
    """Changed by DM-313: on a production server. Changed by DM-321: on the
    test server too (``client``) -- its log keeps the raw body with the
    person's fields ``***`` (TZ 10.13, 13.11 v0.18;
    ``tests/test_agent_log.py``), so the marker in the mail, the phone and
    the card is in no line of either."""
    client: TestClient = request.getfixturevalue(server)
    ident = attempt(client)
    verdict = verified(ident)
    script("c1").expect("parse_callback", returns=verdict).expect(
        "callback_reply", given=verdict, returns=REPLY
    )
    with caplog.at_level(logging.DEBUG):
        assert call(client)[0] == 200
    assert not any(MARKER in str(vars(record)) for record in caplog.records)
    received = [
        r for r in caplog.records if getattr(r, "event", "") == "callback.received"
    ]
    assert [r.ctx for r in received] == [  # type: ignore[attr-defined]
        {
            "connection": "c1",
            "verdict": "approved",
            "body_sha256": hashlib.sha256(BODY).hexdigest(),
            "outcome": "applied",
        }
    ]


def test_the_body_is_in_no_table(client: TestClient, migrated_db: str) -> None:
    ident = attempt(client)
    verdict = verified(ident)
    script("c1").expect("parse_callback", returns=verdict).expect(
        "callback_reply", given=verdict, returns=REPLY
    )
    call(client)

    async def dump() -> str:
        engine = make_engine(migrated_db)
        try:
            async with engine.connect() as conn:
                tables = (
                    (
                        await conn.execute(
                            text(
                                "SELECT tablename FROM pg_tables"
                                " WHERE schemaname = 'public'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                found = []
                for table in tables:
                    rows_ = await conn.execute(text(f"SELECT * FROM {table}"))  # noqa: S608
                    found.append(str(rows_.all()))
                return "".join(found)
        finally:
            await engine.dispose()

    everything = asyncio.run(dump())
    assert "invoice.paid" in everything
    assert MARKER not in everything
