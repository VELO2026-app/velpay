"""A late payment is not lost when the agent does not send its callback again
(DM-319, migration 0006).

The agent sends a callback once, on our ``503`` as after ``accept`` (TZ 13.2,
v0.16). Before, a signed ``approved`` over an unpaid end that could not be
confirmed at once was ``503`` and nothing else: the reconciliation asks only
``created`` and ``pending``, so the money the agent took was never paid.
Now the payment has asks (``payment_asks``):

* ``callback`` -- opened with the ``confirm`` of such a callback, in its
  transaction, before the agent is asked; the callback is taken once it is
  written (the gate, fork 3);
* ``control`` -- opened by every unpaid end, due at the order's term (or the
  end, if later) plus the length of that term (fork 4).

The reconciliation asks each open ask due (``_DUE_ASKS``); only the agent's
status asked after the ask was opened ends it (fork 6): ``approved`` -- paid,
``invoice.paid`` (or ``invoice.overpaid``), every ask ended; an unpaid end --
ended; ``Unknown`` -- a ``control`` ask ended, a ``callback`` one left and an
error (fork 5); anything else -- left. Their number due goes to ``/health``
(``confirm``) from the database on every step.

The agent is the strict fake: a ``status`` the test did not plan is red, and
one planned and not made is red too -- "asked" and "not asked" are measured.
"""

import asyncio
import logging
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.agents.interface import OrderOdd, Unknown, Verified
from app.database import make_engine
from app.ledger import end_asks
from app.settle import settle
from tests.conftest import execute, query_scalar
from tests.fakes import script
from tests.test_callback import REPLY, attempt, call, verified
from tests.test_invoice_page import NOW, token
from tests.test_reconcile_fair import World, payments, status_of
from tests.test_refund_late import callback, client, open_asks

__all__ = ["client"]  # the fixture of tests/test_refund_late.py: its ticking clock

TERM = timedelta(seconds=900)
"""``attempt.lifetime_s`` of the connections of the tests."""
PAID = "invoice.paid"


@pytest.fixture
def world(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    """The reconciliation over ``c1`` (healthy) and ``c2`` (switched off, no
    adapter) -- the same base as the app's."""
    made = make_world(tmp_path / "world", migrated_db)
    yield made
    close(made)


def make_world(root: Path, url: str) -> World:
    made = World(root, url)
    made.at = NOW + timedelta(minutes=10)
    return made


def close(made: World) -> None:
    asyncio.run(made.client.aclose())
    asyncio.run(made.engine.dispose())


def confirm(world: World, connection: str = "c1") -> object:
    """``confirm`` of the connection's line of ``/health``, ``None`` with none."""
    return world.connections.details()[connection].get("confirm")  # type: ignore[union-attr]


def fact_types(url: str) -> list[str]:
    found = query_scalar(
        url,
        "SELECT coalesce(string_agg(type, ',' ORDER BY seq), '') FROM facts"
        " WHERE kind = 'invoice'",
    )
    return [kind for kind in str(found).split(",") if kind]


def asks(url: str) -> list[tuple[str, str | None]]:
    """Every ask, ``(kind, ended_by)``, by kind."""

    async def go() -> list[tuple[str, str | None]]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                found = await conn.execute(
                    text("SELECT kind, ended_by FROM payment_asks ORDER BY kind, id")
                )
                return [(str(row[0]), row[1]) for row in found]
        finally:
            await engine.dispose()

    return asyncio.run(go())


def apply(
    url: str,
    ident: uuid.UUID,
    outcome: Verified | Unknown | OrderOdd,
    at: datetime,
    asked_at: datetime | None = None,
    connection: str = "c1",
) -> str:
    async def go() -> str:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                return await settle(
                    conn, ident, outcome, connection, 900, at, asked_at=asked_at
                )
        finally:
            await engine.dispose()

    return asyncio.run(go())


def ended_at(client: TestClient, url: str, result: str) -> uuid.UUID:
    """A payment of the app the agent's signed callback took to ``result``."""
    ident = attempt(client)
    assert callback(client, verified(ident, result)) == (200, b"accept")
    assert status_of(url, ident) == result
    return ident


# -- the finding: a confirmation that fails -----------------------------------------


@pytest.mark.parametrize("end", ["expired", "failed", "declined"])
def test_approved_over_an_unpaid_end_with_check_failing_is_paid_later(
    client: TestClient, tmp_path: Path, migrated_db: str, end: str
) -> None:
    """The test of the card: ``Approved`` over ``end``, Check Status fails --
    the ask is there, ``/health`` 1; a restart; the next step -- ``Approved``
    -- paid, the asks ended."""
    ident = ended_at(client, migrated_db, end)
    taken = callback(client, verified(ident), raises=RuntimeError("down"))
    assert taken == (200, b"accept")
    assert open_asks(migrated_db) == ["callback", "control"]
    assert PAID not in fact_types(migrated_db)

    first = make_world(tmp_path / "first", migrated_db)
    try:
        script("c1").expect("status", given=ident, raises=RuntimeError("still down"))
        first.step()
        assert confirm(first) == 1  # the control ask is not due yet
        assert open_asks(migrated_db) == ["callback", "control"]
    finally:
        close(first)

    restarted = make_world(tmp_path / "restarted", migrated_db)
    try:
        assert confirm(restarted) is None  # nothing in memory: the base has it
        script("c1").expect("status", given=ident, returns=verified(ident))
        restarted.step()
        assert status_of(migrated_db, ident) == "approved"
        assert fact_types(migrated_db).count(PAID) == 1
        assert asks(migrated_db) == [("callback", "approved"), ("control", "approved")]
        assert confirm(restarted) is None
    finally:
        close(restarted)


def test_the_agent_is_told_accept_once_the_ask_is_kept(
    client: TestClient, migrated_db: str
) -> None:
    """Fork 3: the ask written, the callback is taken whatever the agent's
    present -- the reply of the adapter goes out (the strict fake plans it)."""
    ident = ended_at(client, migrated_db, "declined")
    assert callback(client, verified(ident), now=verified(ident, "pending")) == (
        200,
        b"accept",
    )
    assert open_asks(migrated_db) == ["callback", "control"]


def test_no_ask_written_is_503(
    client: TestClient, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database fails on the ask: not taken, nothing of it written; the
    control ask of the end is the net (``test_a_late_approved_...``)."""
    ident = ended_at(client, migrated_db, "declined")

    async def broken(*_: object, **__: object) -> bool:
        raise OSError("the database is gone")

    monkeypatch.setattr("app.payments.open_ask", broken)
    script("c1").expect("parse_callback", returns=verified(ident))
    assert call(client) == (503, b"")
    assert open_asks(migrated_db) == ["control"]


def test_the_same_callback_twice_keeps_one_ask(
    client: TestClient, migrated_db: str
) -> None:
    """Twin REPEAT: two callbacks, one ask of their kind; each asks the agent."""
    ident = ended_at(client, migrated_db, "declined")
    for _ in range(2):
        taken = callback(client, verified(ident), raises=RuntimeError("down"))
        assert taken == (200, b"accept")
    assert asks(migrated_db) == [("callback", None), ("control", None)]


def test_an_unpaid_present_ends_the_asks_of_the_callback(
    client: TestClient, migrated_db: str
) -> None:
    """The agent says now the payment is not paid (refunded): the callback
    taken, its ask ended -- and the control ask too, opened before."""
    ident = ended_at(client, migrated_db, "declined")
    taken = callback(client, verified(ident), now=verified(ident, "declined"))
    assert taken == (200, b"accept")
    assert asks(migrated_db) == [("callback", "unpaid"), ("control", "unpaid")]


# -- the reconciliation of the asks --------------------------------------------------


def declined(url: str, connection: str = "c1") -> uuid.UUID:
    """A ``pending`` payment (made at ``NOW``, no action) the agent's
    callback ended ``declined`` a minute later: its control ask due at
    ``NOW`` + 2 terms."""
    [ident] = payments(url, (connection, 0))
    outcome = Verified(
        payment_id=ident, result="declined", amount=50_750, currency="EUR"
    )
    assert (
        apply(url, ident, outcome, NOW + timedelta(minutes=1), connection=connection)
        == "applied"
    )
    return ident


def test_a_control_ask_is_not_due_before_its_term_and_margin(
    world: World, migrated_db: str
) -> None:
    """Fork 4: due at the term (``NOW`` + 900 s, later than the end) plus the
    length of the term -- ``NOW`` + 1800 s. A microsecond before: not asked,
    not in ``/health``; at the connection's next step: asked. Changed by
    DM-371: that step is ``every_s`` later; asked at the very moment -- the
    test below."""
    ident = declined(migrated_db)
    world.at = NOW + 2 * TERM - timedelta(microseconds=1)
    world.step()  # the strict fake: no status planned
    assert confirm(world) is None
    world.at = NOW + 2 * TERM + timedelta(seconds=30)
    script("c1").expect("status", given=ident, returns=verified(ident, "declined"))
    world.step()
    assert asks(migrated_db) == [("control", "unpaid")]


def test_a_late_approved_without_any_callback_is_paid_by_the_control_ask(
    world: World, migrated_db: str
) -> None:
    """The rest of the hole (fork 4): no callback reached velpay; the control
    ask finds the money -- a late payment, paid (TZ 9.6)."""
    ident = declined(migrated_db)
    world.at = NOW + 2 * TERM
    script("c1").expect("status", given=ident, returns=verified(ident))
    world.step()
    assert status_of(migrated_db, ident) == "approved"
    assert fact_types(migrated_db) == ["invoice.attempt_failed", PAID]
    assert asks(migrated_db) == [("control", "approved")]


@pytest.mark.parametrize("answer", ["pending", "odd", "error", "mismatch"])
def test_an_ask_ends_only_by_an_answer_understood(
    world: World, migrated_db: str, answer: str
) -> None:
    ident = declined(migrated_db)
    world.at = NOW + 2 * TERM
    plan = script("c1")
    if answer == "pending":
        plan.expect("status", given=ident, returns=verified(ident, "pending"))
    elif answer == "odd":
        plan.expect("status", given=ident, returns=OrderOdd(payment_id=ident))
        plan.expect("probe", returns=None)
    elif answer == "error":
        plan.expect("status", given=ident, raises=RuntimeError("down"))
    else:
        plan.expect("status", given=ident, returns=verified(ident, "approved", 1))
    world.step()
    assert asks(migrated_db) == [("control", None)]
    assert status_of(migrated_db, ident) == "declined"
    assert confirm(world) == 1


def test_unknown_ends_a_control_ask_and_keeps_a_callback_one(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Fork 5: "no such order" -- the control ask is answered; a signed
    success and "no such order" contradict: the callback ask stays, an
    error."""
    ident = declined(migrated_db)
    execute(  # the one payment of the base; NOW + 2 min
        migrated_db,
        "INSERT INTO payment_asks (payment_id, invoice_id, kind, due_at,"
        " created_at) SELECT id, invoice_id, 'callback',"
        " '2026-12-08T10:02:00Z', '2026-12-08T10:02:00Z' FROM payments",
    )
    world.at = NOW + 2 * TERM
    script("c1").expect("status", given=ident, returns=Unknown(payment_id=ident))
    with caplog.at_level(logging.ERROR, logger="app.settle"):
        world.step()
    assert asks(migrated_db) == [("callback", None), ("control", "unknown")]
    assert [
        r.ctx  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == "payment.ask_contradicted"
    ] == [{"payment": str(ident), "connection": "c1"}]
    assert confirm(world) == 1


def test_an_older_answer_does_not_end_a_newer_ask(migrated_db: str) -> None:
    """Fork 6: the agent's ``declined`` asked before the ask was opened ends
    nothing; asked after it, it ends it."""
    ident = declined(migrated_db)  # its control ask opened at NOW + 1 min
    before = NOW + timedelta(seconds=30)
    after = NOW + timedelta(minutes=2)
    outcome = verified(ident, "declined")
    assert apply(migrated_db, ident, outcome, NOW + 2 * TERM, asked_at=before) == "kept"
    assert asks(migrated_db) == [("control", None)]
    assert apply(migrated_db, ident, outcome, NOW + 2 * TERM, asked_at=after) == "kept"
    assert asks(migrated_db) == [("control", "unpaid")]


def test_a_callback_does_not_end_an_ask(migrated_db: str) -> None:
    """Fork 6: a signed callback is a message of the past -- its ``declined``
    ends no ask."""
    ident = declined(migrated_db)
    assert (
        apply(migrated_db, ident, verified(ident, "declined"), NOW + 2 * TERM) == "kept"
    )
    assert asks(migrated_db) == [("control", None)]


def test_asks_of_a_connection_down_wait_for_the_next_step(
    world: World, migrated_db: str
) -> None:
    """DM-290 for the asks: the first question fails, the connection is down
    for the rest of the step -- the second is not asked (the strict fake);
    the next step asks it.

    Changed by DM-393: first of all -- the one the connection went down on is
    asked last."""
    [one, two] = payments(migrated_db, ("c1", 0), ("c1", 1))
    for ident in (one, two):
        apply(
            migrated_db, ident, verified(ident, "declined"), NOW + timedelta(minutes=1)
        )
    world.at = NOW + 2 * TERM + timedelta(seconds=1)
    script("c1").expect("status", given=one, raises=RuntimeError("down"))
    world.step()
    assert confirm(world) == 2
    script("c1").expect("status", given=two, returns=verified(two, "declined"))
    script("c1").expect("status", given=one, returns=verified(one, "declined"))
    world.step()
    assert confirm(world) is None


def test_an_ask_on_a_connection_without_adapter_is_in_health(
    world: World, migrated_db: str
) -> None:
    """``c2`` is switched off and has no secrets: its asks cannot be asked --
    they wait, counted in its line of ``/health``."""
    declined(migrated_db, "c2")
    world.at = NOW + 2 * TERM
    world.step()  # the strict fake: nothing asked
    assert confirm(world, "c2") == 1


def test_each_unpaid_end_opens_a_control_ask(world: World, migrated_db: str) -> None:
    """The ways to an unpaid end, each with its control ask: the agent's
    answer (above), ``Unknown`` past the term (``pending -> expired``)."""
    [lost] = payments(migrated_db, ("c1", 0))
    world.at = NOW + TERM + timedelta(seconds=1)
    script("c1").expect("status", given=lost, returns=Unknown(payment_id=lost))
    world.step()
    assert status_of(migrated_db, lost) == "expired"
    assert asks(migrated_db) == [("control", None)]


def test_the_page_s_own_failure_opens_a_control_ask(
    client: TestClient, migrated_db: str
) -> None:
    """The agent's ``create_payment`` failed: ``created -> failed`` by the
    page, its control ask opened."""
    script("c1").expect("create_payment", raises=RuntimeError("down"))
    response = client.post(
        "/v1/page/payment", json={"token": token(), "channel": "card"}
    )
    assert response.json() == {"code": "agent_unavailable"}
    assert asks(migrated_db) == [("control", None)]


# -- the race and the order of locks ------------------------------------------------


def test_a_callback_and_the_reconciliation_at_once_pay_once(migrated_db: str) -> None:
    """A third holder keeps the invoice; the confirmation of a callback and
    the reconciliation's answer, both ``approved`` asked after the ask was
    opened, wait on it; it lets go -- one ``approved``, one ``invoice.paid``,
    the asks ended once."""
    ident = declined(migrated_db)
    asked = NOW + timedelta(minutes=5)

    async def go() -> list[str]:
        engines = [make_engine(migrated_db) for _ in range(3)]
        try:
            async with engines[0].begin() as holder:
                await holder.execute(
                    text("SELECT 1 FROM invoices WHERE key = 'k-0' FOR UPDATE")
                )

                async def one(engine: object) -> str:
                    async with engine.begin() as conn:  # type: ignore[attr-defined]
                        return await settle(
                            conn,
                            ident,
                            verified(ident),
                            "c1",
                            900,
                            asked,
                            asked_at=asked,
                        )

                tasks = [asyncio.create_task(one(e)) for e in engines[1:]]
                await asyncio.sleep(0.3)
                assert not any(task.done() for task in tasks)
            return sorted(await asyncio.gather(*tasks))
        finally:
            for engine in engines:
                await engine.dispose()

    assert asyncio.run(go()) == ["applied", "kept"]
    assert status_of(migrated_db, ident) == "approved"
    assert fact_types(migrated_db).count(PAID) == 1
    assert asks(migrated_db) == [("control", "approved")]


def test_an_ask_is_ended_only_after_the_invoice_is_held(migrated_db: str) -> None:
    """The order of locks (app/models.py): invoice -> payment -> asks. A
    holder that follows it -- the invoice, then the ask ended -- and the
    answer of the reconciliation at the same time: no deadlock, one ending;
    a path that took the ask before the invoice would build one."""
    ident = declined(migrated_db)
    asked = NOW + timedelta(minutes=5)

    async def go() -> str:
        engines = [make_engine(migrated_db) for _ in range(2)]
        try:
            async with engines[0].begin() as holder:
                await holder.execute(
                    text("SELECT 1 FROM invoices WHERE key = 'k-0' FOR UPDATE")
                )
                await holder.execute(
                    text("SELECT 1 FROM payments WHERE id = :id FOR UPDATE"),
                    {"id": ident},
                )

                async def answer() -> str:
                    async with engines[1].begin() as conn:
                        return await settle(
                            conn,
                            ident,
                            verified(ident, "declined"),
                            "c1",
                            900,
                            asked,
                            asked_at=asked,
                        )

                task = asyncio.create_task(answer())
                await asyncio.sleep(0.3)
                await end_asks(
                    holder,
                    payment_id=ident,
                    by="unpaid",
                    kinds=("control",),
                    asked_at=asked,
                    at=asked,
                )
            return await task
        finally:
            for engine in engines:
                await engine.dispose()

    try:
        assert asyncio.run(go()) == "kept"
    except DBAPIError as error:  # pragma: no cover -- the defect it builds
        pytest.fail(f"the order of locks is broken: {error}")
    assert asks(migrated_db) == [("control", "unpaid")]


# -- the rules of the table, in the database ----------------------------------------


def test_an_ask_ends_once_and_is_never_deleted_before_the_term(
    migrated_db: str,
) -> None:
    ident = declined(migrated_db)
    assert ident  # the one payment, the one ask of the base
    with pytest.raises(DBAPIError, match="only ends, and once"):
        execute(migrated_db, "UPDATE payment_asks SET kind = 'callback'")
    with pytest.raises(DBAPIError, match="only ends, and once"):
        execute(migrated_db, "UPDATE payment_asks SET due_at = now()")
    execute(
        migrated_db,
        "UPDATE payment_asks SET ended_at = now(), ended_by = 'unpaid'",
    )
    with pytest.raises(DBAPIError, match="only ends, and once"):
        execute(
            migrated_db,
            "UPDATE payment_asks SET ended_at = now(), ended_by = 'approved'",
        )
    with pytest.raises(DBAPIError, match="before the term of keeping"):
        execute(migrated_db, "DELETE FROM payment_asks")
    with pytest.raises(DBAPIError, match="TRUNCATE of payment_asks is refused"):
        execute(migrated_db, "TRUNCATE payment_asks")
    assert asks(migrated_db) == [("control", "unpaid")]


def test_one_open_ask_of_a_kind_to_a_payment(migrated_db: str) -> None:
    declined(migrated_db)  # the one payment, its control ask open
    with pytest.raises(DBAPIError, match="ix_payment_asks_payment_id"):
        execute(
            migrated_db,
            "INSERT INTO payment_asks (payment_id, invoice_id, kind, due_at,"
            " created_at) SELECT id, invoice_id, 'control', now(), now()"
            " FROM payments",
        )


OUT_OF_FORM = {
    "a kind not of the two": (
        "'once', NULL",
        "ck_payment_asks_kind",
    ),
    "an end with no moment": ("'control', 'approved'", "ck_payment_asks_ended"),
    "an end not of the three": ("'control', 'later'", "ck_payment_asks_ended"),
}


@pytest.mark.parametrize("case", list(OUT_OF_FORM))
def test_an_ask_out_of_form_is_refused(migrated_db: str, case: str) -> None:
    payments(migrated_db, ("c1", 0))
    statements = {
        "a kind not of the two": (
            "INSERT INTO payment_asks (payment_id, invoice_id, kind, due_at,"
            " created_at) SELECT id, invoice_id, 'once', now(), now() FROM payments"
        ),
        "an end with no moment": (
            "INSERT INTO payment_asks (payment_id, invoice_id, kind, due_at,"
            " created_at, ended_by) SELECT id, invoice_id, 'control', now(), now(),"
            " 'approved' FROM payments"
        ),
        "an end not of the three": (
            "INSERT INTO payment_asks (payment_id, invoice_id, kind, due_at,"
            " created_at, ended_at, ended_by) SELECT id, invoice_id, 'control',"
            " now(), now(), now(), 'later' FROM payments"
        ),
    }
    with pytest.raises(DBAPIError, match=OUT_OF_FORM[case][1]):
        execute(migrated_db, statements[case])


def test_the_reply_of_a_taken_callback_is_the_adapter_s(
    client: TestClient, migrated_db: str
) -> None:
    """Pair of ``test_no_ask_written_is_503``: the same callback with the
    database up -- the adapter's reply, not the core's ``503``."""
    ident = ended_at(client, migrated_db, "declined")
    taken = callback(client, verified(ident), raises=RuntimeError("down"))
    assert taken == (200, REPLY.body)
