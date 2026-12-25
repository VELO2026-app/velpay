"""An answer of the agent wrong in the same way on every round is an error of
the log once an hour, not once a round (DM-413).

The payment of ``reconcile.mismatch`` and the ask of
``payment.ask_contradicted`` stay as they are until a person looks: asked
every half a minute, each wrote its line each time -- thousands a day that
hide every other. The first is written at once; the next in an hour, or after
an answer that was not wrong in that way. Every callback still writes its own:
somebody sent it.
"""

import logging
import uuid
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.agents.interface import OrderOdd, Unknown, Verified
from app.reconcile import ODD_LOG_S
from tests.conftest import execute
from tests.fakes import script
from tests.test_callback import facts, verified
from tests.test_invoice_page import NOW
from tests.test_late_ask import (
    TERM,
    apply,
    asks,
    close,
    declined,
    ended_at,
    make_world,
)
from tests.test_reconcile_fair import LATE, World, payments, status_of
from tests.test_refund_late import callback, client

__all__ = ["client"]  # the fixture of tests/test_refund_late.py: its ticking clock

MISMATCH = "reconcile.mismatch"
CONTRADICTED = "payment.ask_contradicted"


class Clock:
    """The clock of the lines: seconds of the process, a test's to move."""

    def __init__(self) -> None:
        self.at = 1000.0

    def monotonic(self) -> float:
        return self.at


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    made = Clock()
    monkeypatch.setattr("app.reconcile.time", SimpleNamespace(monotonic=made.monotonic))
    return made


@pytest.fixture
def world(tmp_path: Path, migrated_db: str, clock: Clock) -> Iterator[World]:
    made = make_world(tmp_path / "world", migrated_db)
    made.at = LATE
    yield made
    close(made)


@pytest.fixture(autouse=True)
def heard(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)


def said(caplog: pytest.LogCaptureFixture, event: str) -> int:
    return len([r for r in caplog.records if getattr(r, "event", "") == event])


def round_of(
    world: World, ident: uuid.UUID, answer: Verified | Unknown | OrderOdd
) -> None:
    script("c1").expect("status", given=ident, returns=answer)
    if isinstance(answer, OrderOdd):
        script("c1").expect("probe", returns=None)
    world.step()


def wrong(ident: uuid.UUID) -> Verified:
    return verified(ident, amount=1)


def contradicting(url: str) -> uuid.UUID:
    """A payment declined, its callback ask open: "no such order" from the
    agent contradicts the success it signed."""
    ident = declined(url)
    execute(
        url,
        "INSERT INTO payment_asks (payment_id, invoice_id, kind, due_at,"
        " created_at) SELECT id, invoice_id, 'callback',"
        " '2026-12-08T10:02:00Z', '2026-12-08T10:02:00Z' FROM payments",
    )
    return ident


# -- the answer not the payment's ---------------------------------------------------


def test_a_mismatch_on_every_round_is_a_line_an_hour(
    world: World, migrated_db: str, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """The first round -- a line; the rounds after -- none, to the second
    before the hour; at the hour -- one. The payment waits all along."""
    [ident] = payments(migrated_db, ("c1", 0))
    seen = []
    for after in (0, 30, 60, ODD_LOG_S - 1, ODD_LOG_S, ODD_LOG_S + 30):
        clock.at = 1000.0 + after
        round_of(world, ident, wrong(ident))
        seen.append(said(caplog, MISMATCH))
    assert seen == [1, 1, 1, 1, 2, 2]
    [first, _] = [r for r in caplog.records if getattr(r, "event", "") == MISMATCH]
    assert first.levelname == "ERROR"
    assert first.ctx == {"connection": "c1", "payment": str(ident)}  # type: ignore[attr-defined]
    assert status_of(migrated_db, ident) == "pending"
    assert facts(migrated_db) == []


def test_a_mismatch_come_back_is_a_line_again(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The answer was right in between: the next wrong one is news."""
    [ident] = payments(migrated_db, ("c1", 0))
    round_of(world, ident, wrong(ident))
    round_of(world, ident, verified(ident, "pending"))
    assert said(caplog, MISMATCH) == 1
    round_of(world, ident, wrong(ident))
    assert said(caplog, MISMATCH) == 2


def test_an_odd_answer_and_a_mismatch_have_each_its_moment(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Neither silences the other; an odd answer says nothing of the order, so
    the same mismatch after it is no news."""
    [ident] = payments(migrated_db, ("c1", 0))
    round_of(world, ident, wrong(ident))
    round_of(world, ident, OrderOdd(ident))
    odd = [
        r
        for r in caplog.records
        if getattr(r, "event", "").startswith("reconcile.order_odd")
    ]
    assert (said(caplog, MISMATCH), len(odd)) == (1, 1)
    round_of(world, ident, wrong(ident))
    assert said(caplog, MISMATCH) == 1


def test_each_payment_has_its_own_line(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    one, two = payments(migrated_db, ("c1", 0), ("c1", 1))
    for ident in (one, two):
        script("c1").expect("status", given=ident, returns=wrong(ident))
    world.step()
    assert said(caplog, MISMATCH) == 2


def test_the_memory_leaves_with_the_payment(world: World, migrated_db: str) -> None:
    """Ended by a callback: no answer of the agent comes to forget it by. The
    pair: while it is started, it is remembered."""
    [ident] = payments(migrated_db, ("c1", 0))
    round_of(world, ident, wrong(ident))
    assert [*world.reconciler._wrong_logged] == [(ident, "mismatch")]
    assert apply(migrated_db, ident, verified(ident), world.at) == "applied"
    world.step()
    assert world.reconciler._wrong_logged == {}


# -- no such order after a signed success ------------------------------------------


def test_a_contradiction_on_every_round_is_a_line_an_hour(
    world: World, migrated_db: str, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """The ask of the callback stays open, asked on every round."""
    ident = contradicting(migrated_db)
    world.at = NOW + 2 * TERM
    seen = []
    for after in (0, 30, ODD_LOG_S - 1, ODD_LOG_S):
        clock.at = 1000.0 + after
        round_of(world, ident, Unknown(payment_id=ident))
        seen.append(said(caplog, CONTRADICTED))
    assert seen == [1, 1, 1, 2]
    assert asks(migrated_db) == [("callback", None), ("control", "unknown")]
    assert status_of(migrated_db, ident) == "declined"


def test_a_contradiction_come_back_is_a_line_again(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Wrong in another way in between: each way has its own moment, and the
    other is forgotten."""
    ident = contradicting(migrated_db)
    world.at = NOW + 2 * TERM
    unknown = Unknown(payment_id=ident)
    round_of(world, ident, unknown)
    round_of(world, ident, wrong(ident))
    assert (said(caplog, CONTRADICTED), said(caplog, MISMATCH)) == (1, 1)
    round_of(world, ident, unknown)
    assert (said(caplog, CONTRADICTED), said(caplog, MISMATCH)) == (2, 1)


def test_every_callback_writes_its_contradiction(
    client: TestClient, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The way of the callback is not limited: two callbacks, two lines; each
    is taken, the ask kept."""
    ident = ended_at(client, migrated_db, "declined")
    for count in (1, 2):
        taken = callback(client, verified(ident), now=Unknown(payment_id=ident))
        assert taken == (200, b"accept")
        assert said(caplog, CONTRADICTED) == count
    assert ("callback", None) in asks(migrated_db)


def test_the_line_of_a_contradiction_is_not_written_for_an_unknown_order(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The pair: no signed success -- "no such order" is an answer."""
    ident = declined(migrated_db)
    world.at = NOW + 2 * TERM + timedelta(seconds=1)
    round_of(world, ident, Unknown(payment_id=ident))
    assert said(caplog, CONTRADICTED) == 0
    assert asks(migrated_db) == [("control", "unknown")]
