"""An attempt to pay from velpay's page (DM-260, ``POST /v1/page/payment``):
the payment written ``created`` and committed, the agent called outside any
lock, then ``pending`` -- or ``failed`` with ``agent_unavailable``.

The app is that of the page's tests: card (1.5 %) and QR (+250) on ``c1`` of
the strict fake agent; the invoice 50 000 EUR. The answers and the rows are
written out as the page and the database hold them.
"""

import asyncio
import json
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.agents.interface import PageAction, PaymentRequest, Verified
from app.database import make_engine
from app.settle import settle
from tests.conftest import client_for, query_scalar
from tests.fakes import ANY, PATIENT_AGENTS, script
from tests.test_invoice_page import CHANNELS, NOW, make_app, raw_token, token

ACTION = PageAction(kind="external", url="https://pay.fake-agent.example/pay/1")
EMBEDDED = PageAction(kind="embedded", params={"widget": "w-1"})


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


@pytest.fixture
def patient_client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    """The app whose fake creates a payment under the core's timeout: the
    test does work in the database inside that call (DM-347)."""
    app = make_app(tmp_path / "set", migrated_db, CHANNELS, agents=PATIENT_AGENTS)
    yield from client_for(app)


def pay(client: TestClient, tok: str, channel: object = "card") -> tuple[int, object]:
    response = client.post("/v1/page/payment", json={"token": tok, "channel": channel})
    return response.status_code, response.json()


def rows(url: str) -> dict[str, object]:
    """Payments as ``(channel, connection, charge, fee, currency, status)``
    (by channel: the clock of the app is fixed),
    the journal of payments as ``from>to``, the facts as ``(type, data)``."""

    async def go() -> dict[str, object]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                payments = await conn.execute(
                    text(
                        "SELECT channel, connection, charge, fee, currency, status"
                        " FROM payments ORDER BY created_at, channel"
                    )
                )
                journal = await conn.execute(
                    text(
                        "SELECT coalesce(from_status, '-') || '>' || to_status"
                        " FROM status_log WHERE entity = 'payment' ORDER BY id"
                    )
                )
                facts = await conn.execute(
                    text(
                        "SELECT type, data FROM facts WHERE kind = 'invoice'"
                        " ORDER BY seq"
                    )
                )
                return {
                    "payments": [tuple(r) for r in payments],
                    "journal": list(journal.scalars()),
                    "facts": [tuple(r) for r in facts],
                }
        finally:
            await engine.dispose()

    return asyncio.run(go())


def request_of(payment: str, charge: int, method: str = "m-card") -> PaymentRequest:
    return PaymentRequest(
        payment_id=uuid.UUID(payment),
        charge=charge,
        currency="EUR",
        method=method,
        lang="en",
        item_name="Balance top-up",
        callback_url="https://pay.instance.test/v1/callback/c1",
        lifetime_s=900,
        created_at=NOW,
    )


# -- an attempt ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("channel", "charge", "fee", "method", "action"),
    [
        ("card", 50_750, 750, "m-card", ACTION),
        ("qr", 50_250, 250, "m-qr", EMBEDDED),
    ],
)
def test_an_attempt_is_created_at_the_agent_and_pending(
    client: TestClient,
    migrated_db: str,
    channel: str,
    charge: int,
    fee: int,
    method: str,
    action: PageAction,
) -> None:
    script("c1").expect("create_payment", returns=action)
    code, body = pay(client, token(), channel)
    assert code == 200
    assert isinstance(body, dict)
    payment = body.pop("payment")
    params = dict(action.params)
    if action is EMBEDDED:  # DM-411: the key of the attempt, not the form's
        params = body["action"]["params"]
        assert list(params) == ["attempt"]
    assert body == {
        "action": {
            "kind": action.kind,
            "params": params,
            "url": action.url,
        }
    }
    assert script("c1").taken == [
        ("create_payment", request_of(payment, charge, method))
    ]
    assert rows(migrated_db) == {
        "payments": [(channel, "c1", charge, fee, "EUR", "pending")],
        "journal": ["->created", "created>pending"],
        "facts": [],
    }


def test_two_attempts_of_one_invoice_are_two_payments(
    client: TestClient, migrated_db: str
) -> None:
    script("c1").expect("create_payment", returns=ACTION).expect(
        "create_payment", returns=ACTION
    )
    first, second = pay(client, token()), pay(client, token(), "qr")
    assert first[0] == second[0] == 200
    assert first[1] != second[1]
    assert rows(migrated_db)["payments"] == [
        ("card", "c1", 50_750, 750, "EUR", "pending"),
        ("qr", "c1", 50_250, 250, "EUR", "pending"),
    ]


# -- the agent not reached -----------------------------------------------------------


@pytest.mark.parametrize(
    "how", [{"raises": RuntimeError("down")}, {"hangs": True}, {"returns": None}]
)
def test_an_agent_not_reached_fails_the_attempt_with_its_fact(
    client: TestClient, migrated_db: str, how: dict[str, object]
) -> None:
    script("c1").expect("create_payment", given=ANY, **how)
    assert pay(client, token()) == (422, {"code": "agent_unavailable"})
    assert rows(migrated_db) == {
        "payments": [("card", "c1", 50_750, 750, "EUR", "failed")],
        "journal": ["->created", "created>failed"],
        "facts": [("invoice.attempt_failed", {"code": "agent_unavailable"})],
    }


# -- outside any lock ----------------------------------------------------------------


def test_the_agent_is_called_with_the_payment_committed_and_nothing_held(
    patient_client: TestClient, migrated_db: str
) -> None:
    """While the agent is called: the payment is there for a callback, and
    the invoice's row can be taken at once (NOWAIT). Changed by DM-347: the
    test reads the database inside the fake's ``create_payment`` -- under
    the core's timeout (``patient_client``), never cut by 0.3 s."""
    client = patient_client
    seen: dict[str, object] = {}

    async def meanwhile() -> None:
        engine = make_engine(migrated_db)
        try:
            async with engine.begin() as conn:
                seen["payments"] = (
                    (await conn.execute(text("SELECT status FROM payments")))
                    .scalars()
                    .all()
                )
                try:
                    await conn.execute(
                        text(
                            "SELECT 1 FROM invoices WHERE key = 'k-1' FOR UPDATE NOWAIT"
                        )
                    )
                    seen["invoice"] = "free"
                except DBAPIError as error:
                    seen["invoice"] = type(error.orig).__name__
        finally:
            await engine.dispose()

    script("c1").expect("create_payment", returns=ACTION, runs=meanwhile)
    assert pay(client, token())[0] == 200
    assert seen == {"payments": ["created"], "invoice": "free"}


def test_a_callback_that_comes_before_the_page_moves_on_is_kept(
    patient_client: TestClient, migrated_db: str
) -> None:
    """The agent's callback is settled while the page waits for the agent;
    the page then finds the payment no longer ``created`` and writes
    nothing. Changed by DM-347: the callback's transaction runs inside the
    fake's ``create_payment`` -- under the core's timeout
    (``patient_client``), never cut by 0.3 s."""
    client = patient_client

    async def callback_first() -> None:
        engine = make_engine(migrated_db)
        try:
            async with engine.begin() as conn:
                ident = (
                    await conn.execute(text("SELECT id FROM payments"))
                ).scalar_one()
                verdict = Verified(
                    payment_id=ident, result="approved", amount=50_750, currency="EUR"
                )
                assert await settle(conn, ident, verdict, "c1", 900, NOW) == "applied"
        finally:
            await engine.dispose()

    script("c1").expect("create_payment", returns=ACTION, runs=callback_first)
    assert pay(client, token())[0] == 200
    assert rows(migrated_db) == {
        "payments": [("card", "c1", 50_750, 750, "EUR", "approved")],
        "journal": ["->created", "created>pending", "pending>approved"],
        "facts": [("invoice.paid", {"amount": 50_000, "currency": "EUR"})],
    }


# -- refusals ------------------------------------------------------------------------


def test_a_paid_invoice_is_already_paid(client: TestClient, migrated_db: str) -> None:
    script("c1").expect("create_payment", returns=ACTION)
    _, body = pay(client, token())
    ident = uuid.UUID(body["payment"])  # type: ignore[index]

    async def approve() -> None:
        engine = make_engine(migrated_db)
        try:
            async with engine.begin() as conn:
                verdict = Verified(
                    payment_id=ident, result="approved", amount=50_750, currency="EUR"
                )
                await settle(conn, ident, verdict, "c1", 900, NOW)
        finally:
            await engine.dispose()

    asyncio.run(approve())
    assert pay(client, token()) == (422, {"code": "already_paid"})
    assert len(rows(migrated_db)["payments"]) == 1  # type: ignore[arg-type]


@pytest.mark.parametrize("channel", ["nope", "", "CARD"])
def test_a_channel_not_offered_is_no_method_with_no_payment(
    client: TestClient, migrated_db: str, channel: str
) -> None:
    assert pay(client, token(), channel) == (422, {"code": "no_method"})
    assert rows(migrated_db)["payments"] == []


def test_a_channel_that_does_not_take_the_amount_is_no_method(
    client: TestClient, migrated_db: str
) -> None:
    """10 000: the card takes it, the QR (from 49 750) does not."""
    assert pay(client, token(amount=10_000), "qr") == (422, {"code": "no_method"})
    assert rows(migrated_db)["payments"] == []


@pytest.mark.parametrize(
    ("tok", "code"),
    [
        (token(exp=int(NOW.timestamp()) - 1), "expired"),
        (raw_token("[]"), "bad_invoice"),
        ("x.y", "bad_signature"),
        (token(currency="USD"), "bad_currency"),
    ],
)
def test_the_codes_of_the_page_come_first(
    client: TestClient, migrated_db: str, tok: str, code: str
) -> None:
    assert pay(client, tok) == (422, {"code": code})
    assert rows(migrated_db)["payments"] == []


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"[",
        b"{}",
        b'{"token": "x"}',
        b'{"channel": "card"}',
        b'{"token": "x", "channel": 1}',
        b'{"token": "x", "channel": "card", "extra": 1}',
    ],
)
def test_a_body_not_of_its_form_is_bad_signature(
    client: TestClient, migrated_db: str, body: bytes
) -> None:
    response = client.post("/v1/page/payment", content=body)
    assert (response.status_code, response.json()) == (422, {"code": "bad_signature"})
    assert query_scalar(migrated_db, "SELECT count(*) FROM invoices") == 0


def test_the_answer_names_the_payment_written(
    client: TestClient, migrated_db: str
) -> None:
    script("c1").expect("create_payment", returns=ACTION)
    _, body = pay(client, token())
    assert query_scalar(migrated_db, "SELECT id::text FROM payments") == body["payment"]  # type: ignore[index]
    assert json.dumps(body)
