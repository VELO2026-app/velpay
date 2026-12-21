"""A refund or a void of the agent is no way to a payment (DM-288).

An agent's refund, void or refund in progress comes to velpay as the unpaid
end ``declined``; an unpaid end may still become ``approved`` -- money the
agent took is never lost (DM-256, TZ 9.6). A success the agent could not
deliver before the merchant refunded comes after the refund: a message of
the past. The
finding of the audit (velpay@5ef7cec, finding 2): that old success made
``invoice.paid`` of money given back.

The rule (the gate of DM-288): ``approved`` over an unpaid end is taken only
from the agent's status asked after that end was written --
``app.settle.settle`` with ``asked_at`` later than the payment's
``status_changed_at``; else ``confirm``, nothing written. The callback asks
the agent's present status (``status``, through the boundary) and settles
that; the reconciliation gives the moment it asked.

Changed by DM-319: the agent sends a callback once (TZ 13.2, v0.16), on a
``503`` as after ``accept``. An ``approved`` over an unpaid end opens the
payment's ``callback`` ask before the agent is asked; whatever the agent
answers, the callback is taken, and the ask stays until an answer velpay
understands (``tests/test_late_ask.py``). The tests below that said "not
taken, the agent sends it again" now say "taken, the ask open".

Changed by DM-280: a refund of a paid payment is not taken whatever its
amount -- of part of it as of all -- before the amount is compared: taken,
never ``503``.

The agent is the strict fake: a ``status`` the test did not plan is red, and
one planned and not made is red too. The fake's verdicts are the core's
outcomes, as the adapter of the first agent gives them: a refund, a void, a
refund in progress and a decline are ``declined``, a success is
``approved`` (the adapter's table of statuses, read from the agent's page
by its own tests). The clock of the app ticks: each
reading is a millisecond after the last, as time goes in production.
"""

import asyncio
import itertools
import logging
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.interface import OrderOdd, Unknown, Verified
from app.agents.registry import Known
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
from tests.fakes import AGENTS, PATIENT_AGENTS, connection, profile, script, write_set
from tests.test_callback import REPLY, attempt, call, verified
from tests.test_invoice_page import CHANNELS, NOW, SECRETS, make_app
from tests.test_payment_page import rows
from tests.test_reconcile_fair import LATE, World, payments, status_of
from tests.test_reconcile_fair import verdict as reconciled
from tests.test_settle import AT, UNPAID, apply, make, state

PAID = ("invoice.paid", {"amount": 50_000, "currency": "EUR"})
ATTEMPT_FAILED = ("invoice.attempt_failed", {"code": "declined"})


def ticking() -> Callable[[], datetime]:
    """A clock from ``NOW``, a millisecond later at each reading."""
    steps = itertools.count()
    return lambda: NOW + timedelta(milliseconds=next(steps))


@pytest.fixture(autouse=True)
def no_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The app's own reconciliation is not under test here (DM-347): its
    step on a timer is no event a test orders. The reconciliation of this
    file is ``World``'s, step by step."""

    async def idle(self: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("app.reconcile.Reconciler.run", idle)


def app_client(
    root: Path, url: str, agents: Mapping[str, Known] = AGENTS
) -> Iterator[TestClient]:
    root = write_set(root, {"c1": connection()}, {"p1": profile(*CHANNELS)})
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": SECRETS,
        }
    )
    yield from client_for(create_app(settings, url, agents, clock=ticking()))


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from app_client(tmp_path / "set", migrated_db)


@pytest.fixture
def patient_client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    """The app whose fake asks ``status`` under the core's timeout: the test
    does work in the database inside that call (DM-347)."""
    yield from app_client(tmp_path / "set", migrated_db, PATIENT_AGENTS)


def callback(
    client: TestClient,
    told: Verified,
    now: Verified | Unknown | OrderOdd | None = None,
    raises: BaseException | None = None,
    hangs: bool = False,
    reply: bool = True,
) -> tuple[int, bytes]:
    """One callback the adapter verifies as ``told``; ``now`` -- the agent's
    status the core is to ask (``None``: it is not to ask); ``reply`` --
    whether the core is to take it."""
    plan = script("c1").expect("parse_callback", returns=told)
    if now is not None or raises is not None or hangs:
        plan.expect(
            "status", given=told.payment_id, returns=now, raises=raises, hangs=hangs
        )
    if reply:
        plan.expect("callback_reply", given=told, returns=REPLY)
    return call(client)


def ended(client: TestClient) -> uuid.UUID:
    """A payment the agent's refund (its ``declined``) ended."""
    ident = attempt(client)
    assert callback(client, verified(ident, "declined")) == (200, b"accept")
    return ident


def open_asks(url: str) -> list[str]:
    """The kinds of the open asks, in order (DM-319)."""
    found = query_scalar(
        url,
        "SELECT coalesce(string_agg(kind, ',' ORDER BY kind), '')"
        " FROM payment_asks WHERE ended_at IS NULL",
    )
    return [kind for kind in str(found).split(",") if kind]


def events(caplog: pytest.LogCaptureFixture, event: str) -> list[object]:
    return [
        getattr(r, "ctx", None)
        for r in caplog.records
        if getattr(r, "event", "") == event
    ]


# -- the finding of the audit and its pair -------------------------------------------


def test_refunded_then_approved_is_not_paid(
    client: TestClient, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The audit's sequence: a refund (``declined``), then the old success
    again; the agent says the order is refunded now. The
    callback is taken -- what was written is the truth -- and no
    ``invoice.paid``."""
    ident = ended(client)
    with caplog.at_level(logging.WARNING):
        answer = callback(client, verified(ident), now=verified(ident, "declined"))
    assert answer == (200, b"accept")
    assert rows(migrated_db) == {
        "payments": [("card", "c1", 50_750, 750, "EUR", "declined")],
        "journal": ["->created", "created>pending", "pending>declined"],
        "facts": [ATTEMPT_FAILED],
    }
    assert events(caplog, "callback.superseded") == [
        {"connection": "c1", "payment": str(ident), "now": "declined"}
    ]


def test_declined_then_approved_confirmed_is_paid(
    client: TestClient, migrated_db: str
) -> None:
    """The pair: a decline, then a success, and the agent says the order
    is paid now -- a late payment, paid (DM-256, TZ 9.6)."""
    ident = ended(client)
    answer = callback(client, verified(ident), now=verified(ident, "approved"))
    assert answer == (200, b"accept")
    assert rows(migrated_db) == {
        "payments": [("card", "c1", 50_750, 750, "EUR", "approved")],
        "journal": [
            "->created",
            "created>pending",
            "pending>declined",
            "declined>approved",
        ],
        "facts": [ATTEMPT_FAILED, PAID],
    }


def test_declined_then_approved_agent_now_refunded_is_not_paid(
    client: TestClient, migrated_db: str
) -> None:
    """A decline, then a success, and the agent refunded it since: its
    refund never came to velpay, the present says it -- no payment."""
    ident = ended(client)
    answer = callback(client, verified(ident), now=verified(ident, "declined"))
    assert answer == (200, b"accept")
    assert rows(migrated_db)["facts"] == [ATTEMPT_FAILED]
    assert rows(migrated_db)["payments"] == [
        ("card", "c1", 50_750, 750, "EUR", "declined")
    ]


# -- every unpaid end ----------------------------------------------------------------


@pytest.mark.parametrize("end", UNPAID)
@pytest.mark.parametrize(
    ("invoice", "fact"),
    [
        ("open", "invoice.paid"),
        ("expired", "invoice.paid"),
        ("paid", "invoice.overpaid"),
    ],
)
def test_each_unpaid_end_then_confirmed_approved_is_paid(
    migrated_db: str, end: str, invoice: str, fact: str
) -> None:
    """``make`` writes the end at ``AT`` + 2 s at the latest; asked at
    ``AT`` + 3 s, the agent's ``approved`` is the payment's."""
    ident = make(migrated_db, end, invoice)
    approved = verified(ident, "approved")
    asked = AT + timedelta(seconds=3)
    assert apply(migrated_db, ident, approved, asked_at=asked) == "applied"
    found = state(migrated_db)
    assert found["payment"] == "approved"
    assert found["invoice"] == "paid"
    assert [f[0] for f in found["facts"]] == [fact]  # type: ignore[attr-defined]


@pytest.mark.parametrize("end", UNPAID)
@pytest.mark.parametrize("invoice", ["open", "expired", "paid"])
def test_approved_over_unpaid_without_asking_writes_nothing(
    migrated_db: str, end: str, invoice: str
) -> None:
    """A callback's ``approved`` (no ``asked_at``) over an unpaid end:
    ``confirm``, no transition, no journal row, no fact."""
    ident = make(migrated_db, end, invoice)
    assert apply(migrated_db, ident, verified(ident, "approved")) == "confirm"
    assert state(migrated_db) == {
        "payment": end,
        "invoice": invoice,
        "journal": [],
        "facts": [],
    }


@pytest.mark.parametrize("seconds", [0, 1, 2])
def test_asked_at_the_moment_of_the_end_is_not_after_it(
    migrated_db: str, seconds: int
) -> None:
    """``declined`` is written at ``AT`` + 2 s (``make``: pending at + 1 s):
    asked at that moment or before is not after it -- ``confirm``; a moment
    later, ``applied``."""
    ident = make(migrated_db, "declined")
    approved = verified(ident, "approved")
    asked = AT + timedelta(seconds=seconds)
    assert apply(migrated_db, ident, approved, asked_at=asked) == "confirm"
    assert state(migrated_db)["payment"] == "declined"
    later = AT + timedelta(seconds=2, microseconds=1)
    assert apply(migrated_db, ident, approved, asked_at=later) == "applied"
    assert state(migrated_db)["payment"] == "approved"


def test_approved_over_pending_needs_no_asking(migrated_db: str) -> None:
    """The rule is the unpaid ends': ``pending -> approved`` of a callback is
    taken as before."""
    ident = make(migrated_db, "pending")
    assert apply(migrated_db, ident, verified(ident, "approved")) == "applied"
    assert state(migrated_db)["payment"] == "approved"


# -- the callback not taken ----------------------------------------------------------


@pytest.mark.parametrize(
    "now",
    ["pending", "unknown", "odd"],
)
def test_check_failing_or_odd_is_taken_and_asked_on(
    client: TestClient, migrated_db: str, now: str
) -> None:
    """The agent's present is not an end: taken, nothing of the payment
    written, the ask open (DM-319)."""
    ident = ended(client)
    answers: dict[str, Verified | Unknown | OrderOdd] = {
        "pending": verified(ident, "pending"),
        "unknown": Unknown(payment_id=ident),
        "odd": OrderOdd(payment_id=ident),
    }
    answer = answers[now]
    assert callback(client, verified(ident), now=answer) == (200, b"accept")
    assert rows(migrated_db)["facts"] == [ATTEMPT_FAILED]
    assert open_asks(migrated_db) == ["callback"] + (
        [] if now == "unknown" else ["control"]
    )
    assert rows(migrated_db)["journal"] == [
        "->created",
        "created>pending",
        "pending>declined",
    ]


def test_check_raising_is_taken_and_asked_on(
    client: TestClient, migrated_db: str
) -> None:
    ident = ended(client)
    taken = callback(client, verified(ident), raises=RuntimeError("down"))
    assert taken == (200, b"accept")
    assert rows(migrated_db)["facts"] == [ATTEMPT_FAILED]
    assert open_asks(migrated_db) == ["callback", "control"]


def test_check_timing_out_is_taken_and_asked_on(
    client: TestClient, migrated_db: str
) -> None:
    """The boundary's timeout of ``status`` (the fake's 0.3 s): taken, the
    ask open."""
    ident = ended(client)
    assert callback(client, verified(ident), hangs=True) == (200, b"accept")
    assert rows(migrated_db)["facts"] == [ATTEMPT_FAILED]
    assert open_asks(migrated_db) == ["callback", "control"]


@pytest.mark.parametrize(
    ("amount", "currency"), [(50_000, "EUR"), (50_751, "EUR"), (50_750, "USD")]
)
def test_a_check_not_of_its_payment_is_taken_and_asked_on(
    client: TestClient,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    amount: int,
    currency: str,
) -> None:
    ident = ended(client)
    odd = verified(ident, "approved", amount, currency)
    with caplog.at_level(logging.ERROR):
        answer = callback(client, verified(ident), now=odd)
    assert answer == (200, b"accept")
    assert rows(migrated_db)["facts"] == [ATTEMPT_FAILED]
    assert open_asks(migrated_db) == ["callback", "control"]
    assert events(caplog, "callback.mismatch") == [
        {"connection": "c1", "payment": str(ident)}
    ]


def test_status_changed_after_asking_is_taken_and_asked_on(
    tmp_path: Path, migrated_db: str
) -> None:
    """The question is not after the end: the clock of the app stands
    (``NOW`` at every reading), so the end and the question are one moment
    -- as a clock set back would make them. Nothing written; taken, the ask
    open: the reconciliation asks again when its clock is past the end."""
    app = make_app(tmp_path / "set", migrated_db, CHANNELS)
    for fixed in client_for(app):
        ident = ended(fixed)
        told = verified(ident)
        answer = callback(fixed, told, now=verified(ident, "approved"))
        assert answer == (200, b"accept")
        assert rows(migrated_db)["facts"] == [ATTEMPT_FAILED]
        assert open_asks(migrated_db) == ["callback", "control"]


def test_another_approval_while_asking_is_taken_once(
    patient_client: TestClient, migrated_db: str
) -> None:
    """While the agent is asked, another callback's question pays the
    payment: this one finds it ``approved`` -- taken, nothing written, one
    ``invoice.paid``. Changed by DM-347: the other question's transaction
    runs inside the fake's ``status``; under its 0.3 s a loaded runner
    cancelled it midway -- no ``invoice.paid``, the test red on its own
    fixture (9 of 500 under load). The fake asks under the core's timeout
    now (``PATIENT_AGENTS``); the order and the check are the same."""
    client = patient_client
    ident = ended(client)

    async def another() -> None:
        engine = make_engine(migrated_db)
        try:
            async with engine.begin() as conn:
                found = await settle(
                    conn,
                    ident,
                    verified(ident),
                    "c1",
                    900,
                    NOW + timedelta(hours=1),
                    asked_at=NOW + timedelta(minutes=59),
                )
                assert found == "applied"
        finally:
            await engine.dispose()

    plan = script("c1").expect("parse_callback", returns=verified(ident))
    plan.expect("status", given=ident, returns=verified(ident), runs=another)
    plan.expect("callback_reply", given=verified(ident), returns=REPLY)
    assert call(client) == (200, b"accept")
    assert rows(migrated_db)["facts"] == [ATTEMPT_FAILED, PAID]


# -- repeats -------------------------------------------------------------------------


def test_approved_and_refunded_twice_ask_nothing(
    client: TestClient, migrated_db: str
) -> None:
    """Twin REPEAT: a repeat of the end, a repeat of the payment -- no
    question to the agent (the strict fake plans none), nothing written."""
    ident = ended(client)
    assert callback(client, verified(ident, "declined")) == (200, b"accept")
    assert callback(client, verified(ident), now=verified(ident)) == (200, b"accept")
    for _ in range(2):
        assert callback(client, verified(ident)) == (200, b"accept")
    assert rows(migrated_db)["facts"] == [ATTEMPT_FAILED, PAID]


def test_approved_after_the_payment_and_a_refund_changes_nothing(
    client: TestClient, migrated_db: str
) -> None:
    """A success, then a refund: ``approved`` is final (a refund is a
    socket), the refund is taken and writes nothing -- as before DM-288."""
    ident = attempt(client)
    assert callback(client, verified(ident)) == (200, b"accept")
    assert callback(client, verified(ident, "declined")) == (200, b"accept")
    assert rows(migrated_db)["facts"] == [PAID]


@pytest.mark.parametrize("amount", [20_000, 50_750], ids=["part", "all"])
def test_a_refund_callback_of_a_paid_payment_is_taken_whatever_its_amount(
    client: TestClient,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    amount: int,
) -> None:
    """DM-280: a success, then the agent's refund of part of it or of all:
    taken (``accept``, never ``503``), nothing written, no
    ``callback.mismatch`` -- the line of an outcome not taken, ``amount``
    ``differs`` for the part. The agent is not asked (the strict fake plans
    no ``status``)."""
    ident = attempt(client)
    assert callback(client, verified(ident)) == (200, b"accept")
    with caplog.at_level(logging.INFO):
        refund = verified(ident, "declined", amount)
        assert callback(client, refund) == (200, b"accept")
    assert rows(migrated_db)["facts"] == [PAID]
    assert events(caplog, "callback.mismatch") == []
    line: dict[str, str] = {
        "payment": str(ident),
        "status": "approved",
        "result": "declined",
    }
    if amount != 50_750:
        line["amount"] = "differs"
    assert events(caplog, "payment.outcome_ignored") == [line]
    [received] = [
        ctx
        for ctx in events(caplog, "callback.received")
        if isinstance(ctx, dict) and ctx.get("verdict") == "declined"
    ]
    assert isinstance(received, dict) and received["outcome"] == "kept"


# -- the reconciliation --------------------------------------------------------------


def _end_at(url: str, ident: uuid.UUID, at: datetime) -> Callable[[], Awaitable[None]]:
    """The agent's refund settled at ``at``, as its callback does."""

    async def run() -> None:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                found = await settle(
                    conn, ident, reconciled(ident, "declined"), "c1", 900, at
                )
                assert found == "applied"
        finally:
            await engine.dispose()

    return run


def test_reconcile_answer_before_the_end_is_stale(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The race of the gate: the step asks a ``pending`` payment (a success
    at ``LATE``); the callback of a refund writes ``declined`` a second
    later, and the agent's answer comes a second after that; the step asked
    before the end -- nothing written, ``reconcile.stale``. Changed by
    DM-347: the end is written inside the fake's ``status`` -- the world's
    fake asks under the core's timeout (``world``)."""
    [ident] = payments(migrated_db, ("c1", 0))
    after = LATE + timedelta(seconds=1)
    end = _end_at(migrated_db, ident, after)

    async def meanwhile() -> None:
        await end()
        world.at = LATE + timedelta(seconds=2)  # the agent answers after it

    script("c1").expect(
        "status",
        given=ident,
        returns=reconciled(ident, "approved"),
        runs=meanwhile,
    )
    with caplog.at_level(logging.WARNING, logger="app.reconcile"):
        world.step()
    assert status_of(migrated_db, ident) == "declined"
    assert events(caplog, "reconcile.stale") == [
        {"connection": "c1", "payment": str(ident)}
    ]


def test_reconcile_answer_after_the_end_is_taken(
    world: World, migrated_db: str
) -> None:
    """The other order: the end is written a second before the question --
    the agent's success is the present, a late payment. Changed by DM-347:
    the end is written inside the fake's ``status``; under 0.3 s a loaded
    runner cancelled it (2 of 100) -- the world's fake asks under the core's
    timeout (``world``)."""
    [ident] = payments(migrated_db, ("c1", 0))
    before = LATE - timedelta(seconds=1)
    script("c1").expect(
        "status",
        given=ident,
        returns=reconciled(ident, "approved"),
        runs=_end_at(migrated_db, ident, before),
    )
    world.step()
    assert status_of(migrated_db, ident) == "approved"


@pytest.fixture
def world(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    """Changed by DM-347: its fake asks ``status`` under the core's timeout --
    each test of it does work in the database inside that call."""
    made = World(tmp_path / "set", migrated_db, agents=PATIENT_AGENTS)
    yield made
    asyncio.run(made.client.aclose())
    asyncio.run(made.engine.dispose())


# -- the race of two confirmed approvals ---------------------------------------------


def test_two_confirmed_approvals_one_transition(migrated_db: str) -> None:
    """A third holder keeps the invoice's row; two answers ``approved``, both
    asked after the end, wait on it; it lets go -- one transition, one
    ``invoice.paid``, the second ``kept``. Without the lock of the invoice
    both would read ``declined`` and write twice."""
    ident = make(migrated_db, "declined")
    asked = AT + timedelta(seconds=3)

    async def go() -> list[str]:
        engines = [make_engine(migrated_db) for _ in range(3)]
        try:
            async with engines[0].begin() as holder:
                await holder.execute(
                    text("SELECT 1 FROM invoices WHERE key = 'k-1' FOR UPDATE")
                )

                async def one(engine: AsyncEngine) -> str:
                    async with engine.begin() as conn:
                        return await settle(
                            conn,
                            ident,
                            verified(ident, "approved"),
                            "c1",
                            900,
                            AT + timedelta(seconds=4),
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
    found = state(migrated_db)
    assert found["payment"] == "approved"
    assert [f[0] for f in found["facts"]] == ["invoice.paid"]  # type: ignore[attr-defined]
