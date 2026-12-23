"""The code of a reason of a ``Declined`` (DM-283), on [C] "Codes of
responses", wiki.wayforpay.com/en/view/852131, saved as a file by the owner
on 2026-12-10:

* 1125 "Cardholder canceled the request" -- "Transaction was cancelled by
  the user": ``cancelled``;
* 1124 "Cardholder session expired" -- "User session expired": ``expired``;
* every other code of a ``Declined`` -- the bank's, the merchant's, the
  agent's, one not on the page, an empty one -- ``declined``; the codes the
  page leaves in doubt (1132, 1108, 1151) too, until the stand (DM-263).

The code is read with ``Declined`` alone: ``Approved`` is a payment whatever
its code. The callback and Check Status read it the same way. Every outcome
expected is a literal of the table of the gate, and the last tests follow the
verdict to the fact the product reads.
"""

import uuid
from datetime import timedelta
from decimal import Decimal

import pytest

from app.agents.interface import CallbackRefused, Verified
from tests.agents.wayforpay.test_adapter import (
    FILE,
    PAYMENT,
    answering,
    callback,
    found,
    make,
    raw,
    run,
    statuses,
)
from tests.conftest import query_scalar
from tests.test_settle import LATER, apply
from tests.test_settle import make as make_payment


def parsed(**changed: object) -> object:
    adapter, _ = make()
    return run(adapter.parse_callback(raw(callback(**changed))))


def outcome(**changed: object) -> str:
    verdict = parsed(**changed)
    assert isinstance(verdict, Verified)
    return verdict.result


# -- the table --------------------------------------------------------------------


def reasons() -> dict[tuple[str, str], str]:
    """The rows of the data by the status and the code."""
    return {
        (row.when["status"], row.when["reason"]): row.then
        for row in FILE.outcomes.rows
        if set(row.when) == {"status", "reason"}
    }


def test_the_table_of_reasons_is_the_two_codes_of_the_page() -> None:
    """Changed by DM-371: read in the rows of the data, first of the table."""
    assert reasons() == {
        ("Declined", "1125"): "cancelled",
        ("Declined", "1124"): "expired",
    }


def test_no_code_of_a_reason_is_a_payment() -> None:
    """Only ``Approved`` is ``approved`` (TZ 13.3), and only by its status."""
    assert [r for r in reasons().values() if r == "approved"] == []
    assert [s for s, r in statuses().items() if r == "approved"] == ["Approved"]


# -- Declined -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "result"),
    [
        ("1125", "cancelled"),
        (1125, "cancelled"),
        ("1124", "expired"),
        (1124, "expired"),
        ("1101", "declined"),
        ("1104", "declined"),
        ("1122", "declined"),
        ("1132", "declined"),
        ("1108", "declined"),
        ("1151", "declined"),
        ("9999", "declined"),
        ("", "declined"),
        ("1125.0", "declined"),
    ],
)
def test_a_declined_is_its_reason_s_outcome(code: object, result: str) -> None:
    """A number of JSON and a string are the same text; a code not on the
    page, an empty one or another text of a number is the bank's kind of
    unpaid end -- never an error of the form."""
    assert outcome(transactionStatus="Declined", reasonCode=code) == result


def test_a_declined_without_its_code_is_not_confirmed() -> None:
    """No ``reasonCode`` -- a field of the signature missing: as before
    DM-283, nothing of it is the agent's. Its pair: an empty code is
    ``declined`` (above)."""
    body = callback(transactionStatus="Declined", reasonCode="1125")
    del body["reasonCode"]
    adapter, _ = make()
    verdict = run(adapter.parse_callback(raw(body)))
    assert verdict == CallbackRefused(reason="unconfirmed")


# -- every other status ---------------------------------------------------------------


@pytest.mark.parametrize("code", ["1125", "1124", "1101", ""])
def test_approved_is_a_payment_whatever_its_code(code: str) -> None:
    assert outcome(transactionStatus="Approved", reasonCode=code) == "approved"


@pytest.mark.parametrize(
    ("status", "result"),
    [
        ("Expired", "expired"),
        ("Refunded", "declined"),
        ("Voided", "declined"),
        ("RefundInProcessing", "declined"),
        ("Pending", "pending"),
        ("InProcessing", "pending"),
        ("inProcessing", "pending"),
        ("WAIT_FOR_KEEP", "pending"),
        ("WaitingAuthComplete", "pending"),
    ],
)
def test_the_code_is_not_read_with_another_status(status: str, result: str) -> None:
    for code in ("1125", "1124"):
        assert outcome(transactionStatus=status, reasonCode=code) == result


# -- Check Status ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "result"),
    [("1125", "cancelled"), (1124, "expired"), ("1101", "declined")],
)
def test_check_status_reads_the_reason_as_the_callback_does(
    code: object, result: str
) -> None:
    adapter, _ = make(answering(found(transactionStatus="Declined", reasonCode=code)))
    verdict = run(adapter.status(PAYMENT))
    assert isinstance(verdict, Verified)
    assert (verdict.payment_id, verdict.result, verdict.amount, verdict.currency) == (
        PAYMENT,
        result,
        50_750,
        "UAH",
    )


# -- to the fact the product reads ------------------------------------------------


def verdict_of(ident: uuid.UUID, status: str, code: str) -> Verified:
    """The adapter's verdict of a callback of the payment ``ident`` of
    ``tests.test_settle`` (50 750 EUR)."""
    found = parsed(
        orderReference=str(ident),
        currency="EUR",
        amount=Decimal("507.5"),
        transactionStatus=status,
        reasonCode=code,
    )
    assert isinstance(found, Verified)
    return found


def facts(url: str) -> object:
    return query_scalar(
        url,
        "SELECT coalesce(json_agg(json_build_array(type, data) ORDER BY seq),"
        " '[]') FROM facts WHERE kind = 'invoice'",
    )


@pytest.mark.parametrize(
    ("code", "fact"), [("1125", "cancelled"), ("1124", "attempt_expired")]
)
def test_the_person_s_end_is_its_code_in_the_fact_once(
    migrated_db: str, code: str, fact: str
) -> None:
    """The same callback twice: one transition, one fact (REPEAT)."""
    ident = make_payment(migrated_db)
    verdict = verdict_of(ident, "Declined", code)
    assert apply(migrated_db, ident, verdict) == "applied"
    assert apply(migrated_db, ident, verdict) == "kept"
    assert facts(migrated_db) == [["invoice.attempt_failed", {"code": fact}]]


def test_a_refusal_of_the_bank_stays_declined_in_the_fact(migrated_db: str) -> None:
    ident = make_payment(migrated_db)
    apply(migrated_db, ident, verdict_of(ident, "Declined", "1101"))
    assert facts(migrated_db) == [["invoice.attempt_failed", {"code": "declined"}]]


def test_a_payment_after_the_person_cancelled_is_paid(migrated_db: str) -> None:
    """Cancelled, then the agent says Approved, asked after the cancel was
    written: money taken is never lost. Changed by DM-288: an ``approved``
    over an unpaid end counts only as the agent's status asked after it."""
    ident = make_payment(migrated_db)
    apply(migrated_db, ident, verdict_of(ident, "Declined", "1125"))
    approved = verdict_of(ident, "Approved", "1100")
    asked, later = LATER + timedelta(seconds=1), LATER + timedelta(seconds=2)
    assert apply(migrated_db, ident, approved, at=later, asked_at=asked) == "applied"
    assert facts(migrated_db) == [
        ["invoice.attempt_failed", {"code": "cancelled"}],
        ["invoice.paid", {"amount": 50_000, "currency": "EUR"}],
    ]


def test_a_cancel_after_the_payment_changes_nothing(migrated_db: str) -> None:
    ident = make_payment(migrated_db)
    apply(migrated_db, ident, verdict_of(ident, "Approved", "1100"))
    assert apply(migrated_db, ident, verdict_of(ident, "Declined", "1125")) == "kept"
    assert facts(migrated_db) == [
        ["invoice.paid", {"amount": 50_000, "currency": "EUR"}]
    ]
