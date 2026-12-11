"""The one function of an outcome (DM-260, ``app.settle``): the grid of the
gate -- the outcome x the payment's status x the invoice's -> the transitions,
their journal rows and the fact -- measured in the database.

The invoice is 50 000 EUR, the payment 50 750 EUR charged (fee 750) through
``c1``; the facts carry the invoice's amount (contract 5.4).
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.agents.interface import RESULTS, Unknown, Verified
from app.database import make_engine
from app.ledger import create_invoice, create_payment, transition
from app.models import THREE_YEARS_S
from app.settle import CODES, settle

AT = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
LATER = AT + timedelta(minutes=5)
ASKED = AT + timedelta(minutes=4)
"""When the agent's status was asked: after every status ``make`` writes
(at most ``AT`` + 2 s), before ``LATER`` the outcome is applied at."""
LIFETIME_S = 900
IAT = 1_765_000_000
PAID_DATA = {"amount": 50_000, "currency": "EUR"}

# The way from created to each status of a payment, by the table of DM-256.
PAYMENT_WAY = {
    "created": [],
    "pending": ["pending"],
    "approved": ["pending", "approved"],
    "declined": ["pending", "declined"],
    "cancelled": ["pending", "cancelled"],
    "expired": ["pending", "expired"],
    "failed": ["failed"],
}
INVOICE_WAY = {"open": [], "paid": ["paid"], "expired": ["expired"]}


async def _make(url: str, payment_status: str, invoice_status: str) -> uuid.UUID:
    engine = make_engine(url)
    try:
        async with engine.begin() as conn:
            invoice_id = await create_invoice(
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
            assert invoice_id is not None
            payment_id = await create_payment(
                conn,
                invoice_id=invoice_id,
                channel="card",
                connection="c1",
                charge=50_750,
                fee=750,
                currency="EUR",
                at=AT,
            )
            before = "created"
            for step, after in enumerate(PAYMENT_WAY[payment_status]):
                moment = AT + timedelta(seconds=step + 1)
                await transition(
                    conn, "payment", payment_id, invoice_id, before, after, moment
                )
                before = after
            for after in INVOICE_WAY[invoice_status]:
                await transition(
                    conn, "invoice", invoice_id, invoice_id, "open", after, AT
                )
        return payment_id
    finally:
        await engine.dispose()


def make(
    url: str, payment_status: str = "pending", invoice_status: str = "open"
) -> uuid.UUID:
    return asyncio.run(_make(url, payment_status, invoice_status))


def apply(
    url: str,
    payment_id: uuid.UUID,
    outcome: Verified | Unknown,
    connection: str = "c1",
    at: datetime = LATER,
    asked_at: datetime | None = None,
) -> str:
    async def go() -> str:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                return await settle(
                    conn,
                    payment_id,
                    outcome,
                    connection,
                    LIFETIME_S,
                    at,
                    asked_at=asked_at,
                )
        finally:
            await engine.dispose()

    return asyncio.run(go())


def state(url: str) -> dict[str, object]:
    async def go() -> dict[str, object]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                payment = (
                    await conn.execute(text("SELECT status FROM payments"))
                ).scalar_one()
                invoice = (
                    await conn.execute(text("SELECT status FROM invoices"))
                ).scalar_one()
                journal = (
                    (
                        await conn.execute(
                            JOURNAL,
                            {"at": LATER},
                        )
                    )
                    .scalars()
                    .all()
                )
                facts = (
                    await conn.execute(
                        text("SELECT type, data FROM facts ORDER BY seq")
                    )
                ).all()
                return {
                    "payment": payment,
                    "invoice": invoice,
                    "journal": list(journal),
                    "facts": [tuple(f) for f in facts],
                }
        finally:
            await engine.dispose()

    return asyncio.run(go())


def verified(
    payment_id: uuid.UUID, result: str, amount: int = 50_750, currency: str = "EUR"
) -> Verified:
    assert result in RESULTS
    return Verified(
        payment_id=payment_id,
        result=result,
        amount=amount,
        currency=currency,
    )


JOURNAL = text(
    "SELECT entity || ':' || coalesce(from_status, '-') || '>' || to_status"
    " FROM status_log WHERE at = :at ORDER BY id"
)
UNPAID = ("declined", "cancelled", "expired", "failed")


# -- approved -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("payment", "invoice", "journal", "after_invoice", "fact"),
    [
        (
            "created",
            "open",
            [
                "payment:created>pending",
                "payment:pending>approved",
                "invoice:open>paid",
            ],
            "paid",
            "invoice.paid",
        ),
        (
            "pending",
            "open",
            ["payment:pending>approved", "invoice:open>paid"],
            "paid",
            "invoice.paid",
        ),
        ("pending", "paid", ["payment:pending>approved"], "paid", "invoice.overpaid"),
        (
            "pending",
            "expired",
            ["payment:pending>approved", "invoice:expired>paid"],
            "paid",
            "invoice.paid",
        ),
        *[
            (
                end,
                "open",
                [f"payment:{end}>approved", "invoice:open>paid"],
                "paid",
                "invoice.paid",
            )
            for end in UNPAID
        ],
        *[
            (end, "paid", [f"payment:{end}>approved"], "paid", "invoice.overpaid")
            for end in UNPAID
        ],
        *[
            (
                end,
                "expired",
                [f"payment:{end}>approved", "invoice:expired>paid"],
                "paid",
                "invoice.paid",
            )
            for end in UNPAID
        ],
    ],
)
def test_approved(
    migrated_db: str,
    payment: str,
    invoice: str,
    journal: list[str],
    after_invoice: str,
    fact: str,
) -> None:
    """Changed by DM-288: the outcome is the agent's status asked at
    ``ASKED``, after every end ``make`` writes -- an ``approved`` over an
    unpaid end counts only so; without it, ``test_refund_late.py``."""
    ident = make(migrated_db, payment, invoice)
    outcome = verified(ident, "approved")
    assert apply(migrated_db, ident, outcome, asked_at=ASKED) == "applied"
    data: dict[str, object] = dict(PAID_DATA)
    if fact == "invoice.overpaid":
        data["payment"] = str(ident)
    assert state(migrated_db) == {
        "payment": "approved",
        "invoice": after_invoice,
        "journal": journal,
        "facts": [(fact, data)],
    }


@pytest.mark.parametrize("invoice", ["open", "paid", "expired"])
def test_approved_again_is_nothing(migrated_db: str, invoice: str) -> None:
    ident = make(migrated_db, "approved", invoice)
    assert apply(migrated_db, ident, verified(ident, "approved")) == "kept"
    assert state(migrated_db)["journal"] == []
    assert state(migrated_db)["facts"] == []


# -- the unpaid ends ------------------------------------------------------------------


@pytest.mark.parametrize("result", UNPAID)
@pytest.mark.parametrize("payment", ["created", "pending"])
@pytest.mark.parametrize("invoice", ["open", "paid", "expired"])
def test_an_unpaid_end(
    migrated_db: str, result: str, payment: str, invoice: str
) -> None:
    ident = make(migrated_db, payment, invoice)
    assert apply(migrated_db, ident, verified(ident, result)) == "applied"
    journal = [f"payment:pending>{result}"]
    if payment == "created":
        journal = ["payment:created>pending", *journal]
    assert state(migrated_db) == {
        "payment": result,
        "invoice": invoice,
        "journal": journal,
        "facts": [("invoice.attempt_failed", {"code": CODES[result]})],
    }


def test_the_codes_of_the_unpaid_ends() -> None:
    assert CODES == {
        "declined": "declined",
        "cancelled": "cancelled",
        "expired": "attempt_expired",
        "failed": "declined",
    }


@pytest.mark.parametrize("result", UNPAID)
def test_the_same_end_again_is_nothing(migrated_db: str, result: str) -> None:
    ident = make(migrated_db, result)
    assert apply(migrated_db, ident, verified(ident, result)) == "kept"
    assert state(migrated_db)["facts"] == []


@pytest.mark.parametrize(
    ("payment", "result"),
    [
        *[(a, b) for a in UNPAID for b in UNPAID if a != b],
        *[("approved", b) for b in UNPAID],
    ],
)
def test_an_end_the_table_does_not_allow_is_nothing(
    migrated_db: str, payment: str, result: str
) -> None:
    ident = make(migrated_db, payment)
    assert apply(migrated_db, ident, verified(ident, result)) == "kept"
    assert state(migrated_db)["journal"] == []
    assert state(migrated_db)["facts"] == []
    assert state(migrated_db)["payment"] == payment


# -- pending --------------------------------------------------------------------------


def test_pending_moves_a_created_payment(migrated_db: str) -> None:
    ident = make(migrated_db, "created")
    assert apply(migrated_db, ident, verified(ident, "pending")) == "applied"
    assert state(migrated_db) == {
        "payment": "pending",
        "invoice": "open",
        "journal": ["payment:created>pending"],
        "facts": [],
    }


@pytest.mark.parametrize("payment", ["pending", "approved", *UNPAID])
def test_pending_otherwise_is_nothing(migrated_db: str, payment: str) -> None:
    ident = make(migrated_db, payment)
    assert apply(migrated_db, ident, verified(ident, "pending")) == "kept"
    assert state(migrated_db)["journal"] == []


# -- Unknown --------------------------------------------------------------------------


@pytest.mark.parametrize("payment", ["created", "pending"])
def test_unknown_before_the_lifetime_is_nothing(migrated_db: str, payment: str) -> None:
    ident = make(migrated_db, payment)
    at = AT + timedelta(seconds=LIFETIME_S - 1)
    assert apply(migrated_db, ident, Unknown(ident), at=at) == "kept"
    assert state(migrated_db)["payment"] == payment
    assert state(migrated_db)["facts"] == []


@pytest.mark.parametrize(
    ("payment", "after", "code"),
    [
        ("pending", "expired", "attempt_expired"),
        ("created", "failed", "agent_unavailable"),
    ],
)
def test_unknown_after_the_lifetime_ends_the_attempt(
    migrated_db: str, payment: str, after: str, code: str
) -> None:
    ident = make(migrated_db, payment)
    at = AT + timedelta(seconds=LIFETIME_S)
    assert apply(migrated_db, ident, Unknown(ident), at=at) == "applied"
    assert state(migrated_db)["payment"] == after
    assert state(migrated_db)["facts"] == [("invoice.attempt_failed", {"code": code})]


@pytest.mark.parametrize("payment", ["approved", *UNPAID])
def test_unknown_of_an_ended_payment_is_nothing(migrated_db: str, payment: str) -> None:
    ident = make(migrated_db, payment)
    at = AT + timedelta(days=1)
    assert apply(migrated_db, ident, Unknown(ident), at=at) == "kept"
    assert state(migrated_db)["payment"] == payment


# -- what is not the payment's ------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "currency", "connection"),
    [
        (50_000, "EUR", "c1"),
        (50_751, "EUR", "c1"),
        (50_750, "USD", "c1"),
        (50_750, "EUR", "c2"),
    ],
)
@pytest.mark.parametrize("result", ["approved", "declined", "pending"])
def test_a_verdict_not_of_the_payment_writes_nothing(
    migrated_db: str, amount: int, currency: str, connection: str, result: str
) -> None:
    """On any outcome, not only approved."""
    ident = make(migrated_db, "pending" if result != "pending" else "created")
    outcome = verified(ident, result, amount, currency)
    assert apply(migrated_db, ident, outcome, connection=connection) == "mismatch"
    assert state(migrated_db)["journal"] == []
    assert state(migrated_db)["facts"] == []


def test_an_unknown_payment_writes_nothing(migrated_db: str) -> None:
    make(migrated_db)
    other = uuid.UUID("00000000-0000-4000-8000-0000000000ff")
    assert apply(migrated_db, other, verified(other, "approved")) == "unknown_payment"
    assert state(migrated_db)["facts"] == []


# -- the alarm of an outcome not taken -------------------------------------------------


def _ignored(caplog: pytest.LogCaptureFixture) -> list[object]:
    return [
        getattr(r, "ctx", None)
        for r in caplog.records
        if getattr(r, "event", "") == "payment.outcome_ignored"
    ]


@pytest.mark.parametrize("payment", ["approved", *UNPAID])
def test_a_repeat_raises_no_alarm(
    migrated_db: str, caplog: pytest.LogCaptureFixture, payment: str
) -> None:
    """Repeats are the norm (TZ 13.2): kept in silence."""
    ident = make(migrated_db, payment)
    with caplog.at_level(logging.WARNING):
        assert apply(migrated_db, ident, verified(ident, payment)) == "kept"
    assert _ignored(caplog) == []


def test_an_outcome_against_the_table_is_logged(
    migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Pair: approved, then the agent says declined -- kept, and said."""
    ident = make(migrated_db, "approved")
    with caplog.at_level(logging.WARNING):
        assert apply(migrated_db, ident, verified(ident, "declined")) == "kept"
    assert _ignored(caplog) == [
        {"payment": str(ident), "status": "approved", "result": "declined"}
    ]
