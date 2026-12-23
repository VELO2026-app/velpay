"""One live attempt to a channel (DM-281, owner 2026-12-10; contract 6 v0.15).

A choice of the channel of a live attempt -- ``created`` or ``pending``, on a
connection available, its order still alive at the agent -- answers with
that attempt and its action: nothing written, the agent not called. A reload
or a "back" spends nothing. The action is kept by the second transaction of
the attempt, whatever the payment's status by then (``payment_actions``,
migration 0004), with the term the agent was given (``expires_at``).

The agent is the strict fake: a call the test did not plan, or one planned
and not made, is red -- "the agent is not called" is measured, not assumed.

Changed by DM-331: the moment of an attempt is read under the locks of its
first transaction -- the window of ``attempt_open`` and its terms run from
it, not from the start of a request that waited for the invoice.
"""

import asyncio
import json
import threading
import uuid
from collections.abc import Iterator, Mapping
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from starlette.types import ASGIApp

from app.agents.interface import PageAction
from app.agents.registry import Known
from app.database import make_engine
from app.ledger import create_payment, transition
from app.main import create_app
from tests.conftest import MARKER, TEST_ENV, client_for, make_settings, package_tariffs
from tests.fakes import (
    AGENTS,
    PATIENT_AGENTS,
    channel,
    connection,
    profile,
    script,
    write_set,
)
from tests.test_invoice_page import CARD, NOW, QR, token

ACTION = PageAction(kind="external", url="https://pay.fake-agent.example/pay/1")
OTHER = PageAction(kind="frame", url="https://pay.fake-agent.example/pay/2")
APPLE = channel(id="apple", kind="apple_pay", method="m-card")
GOOGLE = channel(id="google", kind="google_pay", method="m-card")
DOWN = channel(id="down", kind="card", method="m-card", connection="c2")
"""A channel of the second connection: the one that goes down."""
LIFETIME = 900
"""``attempt.lifetime_s`` of both connections, unless a test changes it."""


class Clock:
    """The app's clock; a test moves it."""

    def __init__(self) -> None:
        self.at = NOW

    def __call__(self) -> datetime:
        return self.at

    def move(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


def make(
    root: Path,
    url: str,
    clock: Clock,
    channels: list[dict[str, object]],
    lifetime_s: int = LIFETIME,
    agents: Mapping[str, Known] = AGENTS,
) -> ASGIApp:
    """The app over ``c1`` and ``c2``, the profile of ``channels``."""
    used = {str(each.get("connection", "c1")) for each in channels}
    write_set(
        root,
        {ident: connection(lifetime_s=lifetime_s) for ident in sorted(used)},
        {"p1": profile(*channels)},
    )
    secrets = {ident: {"key": f"{MARKER}-{ident}"} for ident in sorted(used)}
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps(secrets),
        }
    )
    return create_app(settings, url, agents, clock=clock)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture(autouse=True)
def no_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reconciliation is not under test here: a clock moved past its
    ``first_s`` would have it ask the agent while the test plans the calls."""

    async def idle(self: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("app.reconcile.Reconciler.run", idle)


@pytest.fixture
def client(tmp_path: Path, migrated_db: str, clock: Clock) -> Iterator[TestClient]:
    channels = [CARD, QR, APPLE, GOOGLE, DOWN]
    yield from client_for(make(tmp_path / "set", migrated_db, clock, channels))


@pytest.fixture
def patient_client(
    tmp_path: Path, migrated_db: str, clock: Clock
) -> Iterator[TestClient]:
    """The app whose fake creates a payment under the core's timeout (10 s):
    the test does work inside that call (DM-347)."""
    channels = [CARD, QR, APPLE, GOOGLE, DOWN]
    app = make(tmp_path / "set", migrated_db, clock, channels, agents=PATIENT_AGENTS)
    yield from client_for(app)


def pay(
    client: TestClient, channel: str = "card", **changed: object
) -> tuple[int, object]:
    response = client.post(
        "/v1/page/payment", json={"token": token(**changed), "channel": channel}
    )
    return response.status_code, response.json()


def query(url: str, sql: str) -> list[tuple[object, ...]]:
    async def go() -> list[tuple[object, ...]]:
        engine = make_engine(url)
        try:
            async with engine.connect() as conn:
                return [tuple(row) for row in await conn.execute(text(sql))]
        finally:
            await engine.dispose()

    return asyncio.run(go())


def counts(url: str) -> tuple[object, object]:
    """Payments and actions."""
    [(payments, actions)] = query(
        url,
        "SELECT (SELECT count(*) FROM payments),"
        " (SELECT count(*) FROM payment_actions)",
    )
    return payments, actions


def opened(
    client: TestClient, channel: str = "card", action: PageAction = ACTION
) -> str:
    """A new attempt of ``channel`` the agent takes; its payment's id."""
    script("c1").expect("create_payment", returns=action)
    status, body = pay(client, channel)
    assert status == 200 and isinstance(body, dict)
    return str(body["payment"])


# -- the same channel ----------------------------------------------------------------


def test_a_second_choice_of_the_channel_is_the_same_attempt(
    client: TestClient, migrated_db: str
) -> None:
    first = opened(client)
    for _ in range(5):  # reloads, "back": the agent is not called again
        assert pay(client) == (
            200,
            {
                "payment": first,
                "action": {
                    "kind": "external",
                    "params": {},
                    "url": "https://pay.fake-agent.example/pay/1",
                },
            },
        )
    assert counts(migrated_db) == (1, 1)


def test_another_channel_is_another_attempt(
    client: TestClient, migrated_db: str
) -> None:
    first = opened(client)
    second = opened(client, "qr", OTHER)
    assert first != second
    assert counts(migrated_db) == (2, 2)


def test_the_action_kept_is_the_agent_s_with_its_term(
    client: TestClient, migrated_db: str
) -> None:
    payment = opened(client, action=OTHER)
    [row] = query(
        migrated_db,
        "SELECT payment_id::text, kind, url, params::text, expires_at, created_at"
        " FROM payment_actions",
    )
    assert row == (
        payment,
        "frame",
        "https://pay.fake-agent.example/pay/2",
        "{}",
        NOW + timedelta(seconds=LIFETIME),
        NOW,
    )


def test_an_attempt_past_its_term_is_not_taken_again(
    client: TestClient, migrated_db: str, clock: Clock
) -> None:
    first = opened(client)
    clock.move(LIFETIME)  # its order is gone at the agent
    second = opened(client, action=OTHER)
    assert first != second
    assert counts(migrated_db) == (2, 2)


def test_an_attempt_just_inside_its_term_is_taken_again(
    client: TestClient, clock: Clock
) -> None:
    """The edge of the one above."""
    first = opened(client)
    clock.move(LIFETIME - 1)
    status, body = pay(client)
    assert status == 200 and isinstance(body, dict) and body["payment"] == first


def test_a_failed_attempt_is_not_taken_again(
    client: TestClient, migrated_db: str
) -> None:
    script("c1").expect("create_payment", raises=RuntimeError("down"))
    assert pay(client) == (422, {"code": "agent_unavailable"})
    second = opened(client)
    assert counts(migrated_db) == (2, 1)
    assert query(
        migrated_db, "SELECT status FROM payments ORDER BY created_at, id"
    ) in (
        [("failed",), ("pending",)],
        [("pending",), ("failed",)],
    )
    assert pay(client)[1] == {
        "payment": second,
        "action": {
            "kind": "external",
            "params": {},
            "url": "https://pay.fake-agent.example/pay/1",
        },
    }


def test_another_charge_is_another_attempt(
    tmp_path: Path, migrated_db: str, clock: Clock
) -> None:
    """The fee changed: the live attempt is not the human's total any more."""
    for app in client_for(make(tmp_path / "a", migrated_db, clock, [CARD])):
        first = opened(app)
    dearer = {**CARD, "fee": {"percent": "2", "fixed": 0, "payer": "person"}}
    for app in client_for(make(tmp_path / "b", migrated_db, clock, [dearer])):
        second = opened(app, action=OTHER)
        assert pay(app)[1] == {
            "payment": second,
            "action": {
                "kind": "frame",
                "params": {},
                "url": "https://pay.fake-agent.example/pay/2",
            },
        }
    assert first != second
    assert query(migrated_db, "SELECT charge FROM payments ORDER BY charge") == [
        (50_750,),
        (51_000,),
    ]


def test_the_term_is_the_one_given_to_the_agent(
    tmp_path: Path, migrated_db: str, clock: Clock
) -> None:
    """``attempt.lifetime_s`` raised after the attempt: its order still dies
    at the term the agent was given -- a new attempt after it."""
    for app in client_for(make(tmp_path / "a", migrated_db, clock, [CARD], 900)):
        first = opened(app)
    clock.move(1000)
    for app in client_for(make(tmp_path / "b", migrated_db, clock, [CARD], 3600)):
        second = opened(app, action=OTHER)
    assert first != second


def test_a_term_lowered_does_not_end_an_order_the_agent_still_has(
    tmp_path: Path, migrated_db: str, clock: Clock
) -> None:
    """The pair: lowered to 60 s, the attempt of 900 s lives on at 120 s."""
    for app in client_for(make(tmp_path / "a", migrated_db, clock, [CARD], 900)):
        first = opened(app)
    clock.move(120)
    for app in client_for(make(tmp_path / "b", migrated_db, clock, [CARD], 60)):
        status, body = pay(app)
        assert status == 200 and isinstance(body, dict) and body["payment"] == first


# -- an attempt with no action -------------------------------------------------------


def no_action(url: str, at: datetime) -> uuid.UUID:
    """An attempt of ``card`` written ``created`` at ``at``, its agent's call
    not answered (or the request broken between its transactions)."""

    async def go() -> uuid.UUID:
        engine = make_engine(url)
        try:
            async with engine.begin() as conn:
                invoice_id = (
                    await conn.execute(
                        text("SELECT id FROM invoices WHERE key = 'k-1'")
                    )
                ).scalar_one()
                return await create_payment(
                    conn,
                    invoice_id=invoice_id,
                    channel="card",
                    connection="c1",
                    charge=50_750,
                    fee=750,
                    currency="EUR",
                    at=at,
                )
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_a_channel_being_opened_is_attempt_open(
    client: TestClient, migrated_db: str
) -> None:
    opened(client, "qr")  # the invoice is registered
    no_action(migrated_db, NOW)
    assert pay(client) == (422, {"code": "attempt_open"})
    assert pay(client) == (422, {"code": "attempt_open"})
    assert counts(migrated_db) == (2, 1)


def test_an_attempt_without_action_past_the_call_holds_no_channel(
    client: TestClient, migrated_db: str, clock: Clock
) -> None:
    """Its request broke between the transactions: the page never got its
    address -- a new attempt of the channel."""
    opened(client, "qr")
    no_action(migrated_db, NOW)
    clock.move(1)  # past the fake's timeout of create_payment (0.3 s)
    opened(client)
    assert counts(migrated_db) == (3, 2)


def test_two_choices_of_one_channel_at_once_make_one_order(
    client: TestClient, migrated_db: str
) -> None:
    """A third holder keeps the invoice's row; two choices of ``card`` wait;
    it lets go: one goes to the agent (the strict fake takes one call), the
    other finds it being opened."""
    opened(client, "qr")
    script("c1").expect("create_payment", returns=ACTION)
    results: list[tuple[int, object]] = []
    locked = threading.Event()
    release = threading.Event()

    def holder() -> None:
        async def go() -> None:
            engine = make_engine(migrated_db)
            try:
                async with engine.begin() as conn:
                    await conn.execute(
                        text("SELECT 1 FROM invoices WHERE key = 'k-1' FOR UPDATE")
                    )
                    locked.set()
                    await asyncio.to_thread(release.wait, 10)
            finally:
                await engine.dispose()

        asyncio.run(go())

    hold = threading.Thread(target=holder)
    hold.start()
    assert locked.wait(10)
    both = [threading.Thread(target=lambda: results.append(pay(client))) for _ in "ab"]
    for each in both:
        each.start()
    both[0].join(0.5)
    assert results == []
    release.set()
    hold.join(10)
    for each in both:
        each.join(10)
    codes = sorted(code for code, _ in results)
    assert codes == [200, 422]
    assert (422, {"code": "attempt_open"}) in results
    assert counts(migrated_db) == (2, 2)


def test_a_choice_that_waited_for_the_invoice_holds_its_channel_while_called(
    patient_client: TestClient, migrated_db: str, clock: Clock
) -> None:
    """DM-331 (review 3, 2.3): the window of ``attempt_open`` is counted from
    the moment the attempt is written under its locks, not from the start of
    the request. A third holder keeps the invoice's row; a choice of ``card``
    waits for it past the fake's timeout of ``create_payment`` (10 s: the
    clock moved 11 s); it is let go, the agent is called -- and while the call
    runs the same channel is chosen again: ``attempt_open``, one order (the
    strict fake plans one call). Before, the window ran from the request's
    start: over, a second attempt and a second order at the agent. The
    attempt's ``created_at`` and its action's term are of that moment.
    Changed by DM-347: the fake waits inside ``create_payment`` for the
    second choice -- under the core's timeout (``patient_client``), never
    cut by 0.3 s; the window is the same timeout, so the clock moves 11 s."""
    client = patient_client
    opened(client, "qr")  # the invoice is registered
    calling = threading.Event()
    answer = threading.Event()

    async def called() -> None:
        calling.set()
        await asyncio.to_thread(answer.wait, 10)

    script("c1").expect("create_payment", returns=ACTION, runs=called)
    locked = threading.Event()
    release = threading.Event()

    def holder() -> None:
        async def go() -> None:
            engine = make_engine(migrated_db)
            try:
                async with engine.begin() as conn:
                    await conn.execute(
                        text("SELECT 1 FROM invoices WHERE key = 'k-1' FOR UPDATE")
                    )
                    locked.set()
                    await asyncio.to_thread(release.wait, 10)
            finally:
                await engine.dispose()

        asyncio.run(go())

    hold = threading.Thread(target=holder)
    hold.start()
    assert locked.wait(10)
    first: list[tuple[int, object]] = []
    waiting = threading.Thread(target=lambda: first.append(pay(client)))
    waiting.start()
    waiting.join(0.5)
    assert first == []  # it waits for the invoice
    clock.move(11)
    release.set()
    hold.join(10)
    assert calling.wait(10)
    try:
        again = pay(client)
    finally:
        answer.set()
        waiting.join(10)
    assert again == (422, {"code": "attempt_open"})
    assert [code for code, _ in first] == [200]
    assert counts(migrated_db) == (2, 2)
    moment = NOW + timedelta(seconds=11)  # read under the invoice's lock
    assert query(
        migrated_db,
        "SELECT p.created_at, a.expires_at FROM payments p"
        " JOIN payment_actions a ON a.payment_id = p.id WHERE p.channel = 'card'",
    ) == [(moment, moment + timedelta(seconds=LIFETIME))]


def test_the_action_is_kept_when_a_callback_came_first(
    patient_client: TestClient, migrated_db: str
) -> None:
    """The agent's callback moves the payment while its call is answered:
    the second transaction finds it ``pending`` -- no transition, the
    action is kept all the same, and a second choice gets it. Changed by
    DM-347: the callback's transaction runs inside the fake's
    ``create_payment`` -- under the core's timeout (``patient_client``),
    never cut by 0.3 s."""
    client = patient_client

    async def callback_first() -> None:
        engine = make_engine(migrated_db)
        try:
            async with engine.begin() as conn:
                row = (
                    await conn.execute(
                        text(
                            "SELECT p.id, p.invoice_id FROM payments p"
                            " JOIN invoices i ON i.id = p.invoice_id"
                            " WHERE p.status = 'created' FOR UPDATE OF i, p"
                        )
                    )
                ).one()
                await transition(
                    conn, "payment", row.id, row.invoice_id, "created", "pending", NOW
                )
        finally:
            await engine.dispose()

    script("c1").expect("create_payment", returns=ACTION, runs=callback_first)
    status, body = pay(client)
    assert status == 200 and isinstance(body, dict)
    assert counts(migrated_db) == (1, 1)
    assert pay(client) == (200, body)
