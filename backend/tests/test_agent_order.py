"""The agent's own id of a payment's order (DM-369, migration 0008).

An agent may know its orders by an id of its own alone. The adapter gives it
with the action of a payment made; the second transaction of the attempt --
its one writer -- keeps it at the payment, once; the boundary gives it back
to ``status``; a verdict that names another order is not of the payment.

The agent is the strict fake (tests/fakes.py): a ``status`` with an id is
planned as the pair ``(payment, id)``, one with none by the payment alone --
"passed" and "not passed" are measured. The ids are invented.

Changed by DM-370: ``NotAsked`` is an answer of an agent that knows its orders
by its own id alone (``REPEATING_AGENTS``), and the reconciliation asks such
a one for the id first -- here a payment that kept no request, so there is
nothing to repeat; the repeat itself is tests/test_repeat.py.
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
from sqlalchemy.ext.asyncio import AsyncConnection

from app.agents.boundary import ConnectionFailedError
from app.agents.interface import (
    NotAsked,
    PageAction,
    RawReply,
    RawRequest,
    Unknown,
    Verified,
)
from app.database import make_engine
from app.ledger import agent_order_of, write_agent_order
from app.settle import settle
from tests.conftest import execute, query_scalar
from tests.fakes import PATIENT_AGENTS, REPEATING_AGENTS, script
from tests.test_agent_log import PAYMENT, REQUEST, Log
from tests.test_attempt_reuse import pay, query
from tests.test_callback import REPLY, call
from tests.test_invoice_page import NOW, token
from tests.test_reconcile_fair import AT, World, payments, status_of
from tests.test_refund_late import app_client, client, no_reconciliation

__all__ = ["client", "no_reconciliation"]  # fixtures: the app, its clock ticking

URL = "https://pay.fake-agent.example/p"
ORDER = "cs_test_a1-B2.c3"
PAID = "invoice.paid"
TERM = timedelta(seconds=900)


def action(order: str | None = ORDER) -> PageAction:
    return PageAction(kind="external", url=URL, agent_order=order)


def verdict(
    ident: uuid.UUID,
    order: str | None = ORDER,
    result: str = "approved",
    amount: int = 50_750,
) -> Verified:
    return Verified(ident, result, amount, "EUR", order)  # type: ignore[arg-type]


def begun(client: TestClient, order: str | None = ORDER) -> uuid.UUID:
    """A payment made by the page, the agent's id ``order``."""
    script("c1").expect("create_payment", returns=action(order))
    status, body = pay(client)
    assert status == 200 and isinstance(body, dict)
    return uuid.UUID(body["payment"])


def kept(url: str) -> list[object]:
    """``agent_order`` of every payment, by their creation."""
    return [
        row[0]
        for row in query(url, "SELECT agent_order FROM payments ORDER BY created_at")
    ]


def facts(url: str) -> list[tuple[object, ...]]:
    return query(
        url, "SELECT type, data::text FROM facts WHERE kind = 'invoice' ORDER BY seq"
    )


def journal(url: str) -> list[object]:
    return [
        row[0]
        for row in query(
            url,
            "SELECT coalesce(from_status, '-') || '>' || to_status FROM status_log"
            " WHERE entity = 'payment' ORDER BY id",
        )
    ]


def keep(url: str, ident: uuid.UUID, order: str) -> None:
    statement = f"UPDATE payments SET agent_order = '{order}' WHERE id = '{ident}'"  # noqa: S608
    execute(url, statement)


def lines(
    caplog: pytest.LogCaptureFixture, event: str
) -> list[tuple[str, dict[str, object]]]:
    return [
        (r.levelname, r.ctx)  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == event
    ]


# -- kept at the payment ---------------------------------------------------------------


def test_the_id_is_kept_and_the_page_never_gets_it(
    client: TestClient, migrated_db: str
) -> None:
    """Written with the action, ``pending`` with it; a second choice of the
    channel is the same attempt (twin REPEAT): the same id, no call."""
    script("c1").expect("create_payment", returns=action())
    first = pay(client)
    assert first[0] == 200
    assert isinstance(first[1], dict)
    assert first[1] == {
        "payment": first[1]["payment"],
        "action": {"kind": "external", "params": {}, "url": URL},
    }
    assert pay(client) == first
    assert kept(migrated_db) == [ORDER]
    assert journal(migrated_db) == ["->created", "created>pending"]


def test_an_agent_with_no_id_leaves_none(client: TestClient, migrated_db: str) -> None:
    begun(client, None)
    assert kept(migrated_db) == [None]
    assert journal(migrated_db) == ["->created", "created>pending"]


def test_a_creation_with_no_answer_leaves_none(
    client: TestClient, migrated_db: str
) -> None:
    script("c1").expect("create_payment", raises=RuntimeError("lost"))
    assert pay(client) == (422, {"code": "agent_unavailable"})
    assert kept(migrated_db) == [None]
    assert journal(migrated_db) == ["->created", "created>failed"]


@pytest.fixture
def patient(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from app_client(tmp_path / "patient", migrated_db, PATIENT_AGENTS)


async def _settled(url: str, told: str | None) -> str:
    """A callback of the one payment in the base, its own transaction."""
    engine = make_engine(url)
    try:
        async with engine.begin() as conn:
            found = await conn.execute(text("SELECT id FROM payments"))
            ident = found.scalar_one()
            at = AT + timedelta(days=30)
            return await settle(conn, ident, verdict(ident, told), "c1", 900, at)
    finally:
        await engine.dispose()


def test_a_callback_before_the_id_is_applied_and_the_id_kept_after(
    patient: TestClient, migrated_db: str
) -> None:
    """The callback comes while the agent still answers the creation: found
    by velpay's payment, applied, its id not written; then the second
    transaction finds the payment ``approved`` -- the id and the action are
    kept, no transition."""
    seen: list[object] = []

    async def first() -> None:
        assert await _settled(migrated_db, ORDER) == "applied"
        engine = make_engine(migrated_db)
        async with engine.connect() as conn:
            seen.append(
                (await conn.execute(text("SELECT agent_order FROM payments"))).scalar()
            )
        await engine.dispose()

    script("c1").expect("create_payment", returns=action(), runs=first)
    assert pay(patient)[0] == 200
    assert seen == [None]
    assert kept(migrated_db) == [ORDER]
    assert journal(migrated_db) == ["->created", "created>pending", "pending>approved"]
    assert [kind for kind, _ in facts(migrated_db)] == [PAID]


def test_the_id_is_in_no_fact(client: TestClient, migrated_db: str) -> None:
    ident = begun(client)
    told = verdict(ident)
    script("c1").expect("parse_callback", returns=told).expect(
        "callback_reply", given=told, returns=REPLY
    )
    assert call(client) == (200, b"accept")
    assert facts(migrated_db) == [(PAID, '{"amount": 50000, "currency": "EUR"}')]


# -- an id another payment has ---------------------------------------------------------


def second(client: TestClient) -> tuple[int, object]:
    """The page of another invoice."""
    response = client.post(
        "/v1/page/payment", json={"token": token(key="k-2"), "channel": "card"}
    )
    return response.status_code, response.json()


def test_an_id_taken_gives_the_page_no_form(
    client: TestClient, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    ident = begun(client)
    script("c1").expect("create_payment", returns=action())
    caplog.clear()
    assert second(client) == (422, {"code": "agent_unavailable"})
    assert kept(migrated_db) == [ORDER, None]
    assert query(
        migrated_db,
        "SELECT status, (SELECT count(*) FROM payment_actions a WHERE"
        " a.payment_id = p.id), (SELECT string_agg(kind, ',') FROM payment_asks k"
        " WHERE k.payment_id = p.id) FROM payments p ORDER BY created_at",
    ) == [("pending", 1, None), ("failed", 0, "control")]
    assert facts(migrated_db) == [
        ("invoice.attempt_failed", '{"code": "agent_unavailable"}')
    ]
    [(level, ctx)] = lines(caplog, "payment.agent_order_taken")
    assert level == "ERROR"
    assert ctx["agent_order"] == ORDER
    assert ctx["connection"] == "c1"
    assert ctx["payment"] != str(ident)
    health = client.get("/health").json()["details"]["connections"]
    assert health["c1"]["failures"] == 0


def test_an_id_taken_after_a_callback_moves_nothing(
    patient: TestClient, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    begun(patient)

    async def first() -> None:
        engine = make_engine(migrated_db)
        async with engine.begin() as conn:
            found = await conn.execute(
                text("SELECT id FROM payments WHERE status = 'created'")
            )
            ident = found.scalar_one()
            at = AT + timedelta(days=30)
            told = verdict(ident, None)
            assert await settle(conn, ident, told, "c1", 900, at) == "applied"
        await engine.dispose()

    script("c1").expect("create_payment", returns=action(), runs=first)
    assert second(patient) == (422, {"code": "agent_unavailable"})
    assert kept(migrated_db) == [ORDER, None]
    assert journal(migrated_db)[2:] == [
        "->created",
        "created>pending",
        "pending>approved",
    ]
    assert [kind for kind, _ in facts(migrated_db)] == [PAID]
    assert [level for level, _ in lines(caplog, "payment.agent_order_taken")] == [
        "ERROR"
    ]


def test_the_same_id_on_another_connection_is_another_order(migrated_db: str) -> None:
    one, two = payments(migrated_db, ("c1", 1), ("c2", 2))
    keep(migrated_db, one, ORDER)
    keep(migrated_db, two, ORDER)
    assert kept(migrated_db) == [ORDER, ORDER]


def test_two_payments_with_one_id_at_once(migrated_db: str) -> None:
    """The second writer waits for the first on the index, then finds the id
    taken; its transaction goes on -- the feed after it, no deadlock."""
    one, two = payments(migrated_db, ("c1", 1), ("c1", 2))
    hold = text(
        "SELECT 1 FROM invoices i JOIN payments p ON p.invoice_id = i.id"
        " WHERE p.id = :id FOR UPDATE"
    )
    feed = text("UPDATE feed SET last_seq = last_seq")

    async def go() -> tuple[bool, bool]:
        engine = make_engine(migrated_db)
        try:
            async with engine.connect() as a, engine.connect() as b:
                await a.execute(hold, {"id": one})
                await b.execute(hold, {"id": two})
                first = await write_agent_order(a, one, ORDER)

                async def other() -> bool:
                    found = await write_agent_order(b, two, ORDER)
                    await b.execute(feed)
                    await b.commit()
                    return found

                task = asyncio.create_task(other())
                await asyncio.sleep(0.3)
                assert not task.done()
                await a.execute(feed)
                await a.commit()
                return first, await asyncio.wait_for(task, 10)
        finally:
            await engine.dispose()

    assert asyncio.run(go()) == (True, False)
    assert sorted(kept(migrated_db), key=str) == [None, ORDER]


# -- another order than the payment's --------------------------------------------------


@pytest.mark.parametrize("result", ["approved", "declined", "pending"])
def test_a_callback_of_another_order_is_not_taken(
    client: TestClient,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    result: str,
) -> None:
    ident = begun(client)
    script("c1").expect("parse_callback", returns=verdict(ident, "other", result))
    assert call(client) == (503, b"")
    assert status_of(migrated_db, ident) == "pending"
    assert facts(migrated_db) == []
    assert kept(migrated_db) == [ORDER]
    assert lines(caplog, "callback.mismatch") == [
        ("ERROR", {"connection": "c1", "payment": str(ident)})
    ]


def test_a_success_of_another_order_over_a_paid_payment_is_no_repeat(
    client: TestClient, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Perhaps a second charge: an error, never a silent ``kept``. The pair:
    the same order again is a repeat."""
    ident = begun(client)
    told = verdict(ident)
    for _ in range(2):
        script("c1").expect("parse_callback", returns=told).expect(
            "callback_reply", given=told, returns=REPLY
        )
        assert call(client) == (200, b"accept")
    assert lines(caplog, "callback.mismatch") == []
    script("c1").expect("parse_callback", returns=verdict(ident, "other"))
    assert call(client) == (503, b"")
    assert len(lines(caplog, "callback.mismatch")) == 1
    assert [kind for kind, _ in facts(migrated_db)] == [PAID]


@pytest.mark.parametrize(
    ("at_payment", "told", "outcome"),
    [
        (ORDER, ORDER, "applied"),
        (ORDER, None, "applied"),
        (None, ORDER, "applied"),
        (None, None, "applied"),
        (ORDER, "other", "mismatch"),
        (ORDER, ORDER.lower(), "mismatch"),
    ],
)
def test_an_id_is_compared_only_with_an_id(
    migrated_db: str, at_payment: str | None, told: str | None, outcome: str
) -> None:
    [ident] = payments(migrated_db, ("c1", 1))
    if at_payment is not None:
        keep(migrated_db, ident, at_payment)
    assert asyncio.run(_settled(migrated_db, told)) == outcome
    assert kept(migrated_db) == [at_payment]


def test_the_amount_is_still_compared(migrated_db: str) -> None:
    [ident] = payments(migrated_db, ("c1", 1))
    keep(migrated_db, ident, ORDER)

    async def go() -> str:
        engine = make_engine(migrated_db)
        async with engine.begin() as conn:
            told = verdict(ident, amount=50_749)
            found = await settle(conn, ident, told, "c1", 900, AT)
        await engine.dispose()
        return found

    assert asyncio.run(go()) == "mismatch"


# -- asked by it -----------------------------------------------------------------------


@pytest.fixture
def world(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    made = World(tmp_path / "world", migrated_db)
    yield made
    asyncio.run(made.client.aclose())
    asyncio.run(made.engine.dispose())


@pytest.fixture
def repeating(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    made = World(tmp_path / "repeating", migrated_db, agents=REPEATING_AGENTS)
    yield made
    asyncio.run(made.client.aclose())
    asyncio.run(made.engine.dispose())


def test_the_reconciliation_asks_by_the_id_and_without_one(
    world: World, migrated_db: str
) -> None:
    """A payment with the agent's id, and one made before the migration."""
    one, two = payments(migrated_db, ("c1", 1), ("c1", 2))
    keep(migrated_db, one, ORDER)
    script("c1").expect("status", given=(one, ORDER), returns=verdict(one))
    script("c1").expect("status", given=two, returns=verdict(two, None))
    world.step()
    assert status_of(migrated_db, one) == status_of(migrated_db, two) == "approved"


def test_a_status_of_another_order_writes_nothing_and_alarms(
    world: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    [ident] = payments(migrated_db, ("c1", 1))
    keep(migrated_db, ident, ORDER)
    script("c1").expect("status", given=(ident, ORDER), returns=verdict(ident, "other"))
    world.step()
    assert status_of(migrated_db, ident) == "pending"
    assert lines(caplog, "reconcile.mismatch") == [
        ("ERROR", {"connection": "c1", "payment": str(ident)})
    ]


def test_the_id_is_read_right_before_the_question(
    tmp_path: Path, migrated_db: str
) -> None:
    """Written after the batch was read -- while the payment before it is
    asked: the question has it."""
    world = World(tmp_path / "world", migrated_db, agents=PATIENT_AGENTS)
    one, two = payments(migrated_db, ("c1", 1), ("c1", 2))

    async def written() -> None:
        engine = make_engine(migrated_db)
        async with engine.begin() as conn:
            assert await write_agent_order(conn, two, ORDER)
        await engine.dispose()

    script("c1").expect(
        "status", given=one, returns=verdict(one, None, "pending"), runs=written
    )
    script("c1").expect("status", given=(two, ORDER), returns=verdict(two))
    try:
        world.step()
    finally:
        asyncio.run(world.client.aclose())
        asyncio.run(world.engine.dispose())
    assert status_of(migrated_db, two) == "approved"


def test_a_callback_and_the_reconciliation_with_an_id_are_one_transition(
    migrated_db: str,
) -> None:
    """The main race of the line, the id kept: both wait for the invoice,
    one applies, the other finds the outcome there."""
    [ident] = payments(migrated_db, ("c1", 1))
    keep(migrated_db, ident, ORDER)

    async def go() -> list[str]:
        engine = make_engine(migrated_db)

        async def one(conn: AsyncConnection, asked: datetime | None) -> str:
            at = AT + timedelta(minutes=5)
            found = await settle(
                conn, ident, verdict(ident), "c1", 900, at, asked_at=asked
            )
            await conn.commit()
            return found

        try:
            async with (
                engine.connect() as hold,
                engine.connect() as a,
                engine.connect() as b,
            ):
                await hold.execute(text("SELECT 1 FROM invoices FOR UPDATE"))
                tasks = [
                    asyncio.create_task(one(a, None)),
                    asyncio.create_task(one(b, AT + timedelta(minutes=4))),
                ]
                await asyncio.sleep(0.3)
                assert not any(task.done() for task in tasks)
                await hold.commit()
                return sorted(await asyncio.gather(*tasks))
        finally:
            await engine.dispose()

    assert asyncio.run(go()) == ["applied", "kept"]
    assert [kind for kind, _ in facts(migrated_db)] == [PAID]


@pytest.mark.parametrize("order", [ORDER, None])
def test_a_late_success_is_confirmed_by_the_id(
    client: TestClient, migrated_db: str, order: str | None
) -> None:
    """``approved`` over an unpaid end: the agent's status asked by the id
    kept, or by velpay's payment alone where there is none -- never by the
    one the callback names."""
    ident = begun(client, order)
    for result in ("declined", "approved"):
        told = verdict(ident, ORDER, result)
        script("c1").expect("parse_callback", returns=told)
        if result == "approved":
            given = (ident, ORDER) if order else ident
            script("c1").expect("status", given=given, returns=verdict(ident, order))
        script("c1").expect("callback_reply", given=told, returns=REPLY)
        assert call(client) == (200, b"accept")
    assert status_of(migrated_db, ident) == "approved"
    assert kept(migrated_db) == [order]


# -- not asked -------------------------------------------------------------------------


def odd_of(world: World) -> object:
    return world.connections.details()["c1"].get("odd")  # type: ignore[union-attr]


def test_an_agent_not_asked_closes_nothing_and_is_no_error(
    repeating: World, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Within the term: left, a warning. Past it: left all the same, an error
    of the log, counted in ``odd``. No ``probe`` (the strict fake plans
    none), no counter moved: an error of the connection before stays one."""
    world = repeating
    [ident] = payments(migrated_db, ("c1", 1))
    script("c1").expect("status", raises=RuntimeError("down"))
    with pytest.raises(ConnectionFailedError):
        asyncio.run(world.connections.status("c1", ident, ORDER))
    world.at = AT + timedelta(minutes=5)
    step = world.step  # the strict fake: nobody is called

    step()
    ctx = {"connection": "c1", "payment": str(ident)}
    assert lines(caplog, "reconcile.not_asked") == [("WARNING", ctx)]
    assert odd_of(world) is None
    world.at = AT + TERM
    world.reconciler._odd_logged.clear()  # an hour of the log passed
    step()
    step()
    assert lines(caplog, "reconcile.not_asked_overdue") == [("ERROR", ctx)]
    assert len(lines(caplog, "reconcile.not_asked")) == 1
    assert odd_of(world) == 1
    assert status_of(migrated_db, ident) == "pending"
    assert facts(migrated_db) == []
    details = world.connections.details()["c1"]
    assert isinstance(details, dict)
    assert (details["state"], details["failures"]) == ("healthy", 1)
    keep(migrated_db, ident, ORDER)
    script("c1").expect("status", given=(ident, ORDER), returns=verdict(ident))
    world.step()
    assert odd_of(world) is None
    assert status_of(migrated_db, ident) == "approved"


def test_a_late_success_not_asked_is_taken_and_its_ask_stays(
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The log says the agent was not asked, never that it knows no order."""
    caplog.set_level(logging.INFO)
    for app in app_client(tmp_path / "set", migrated_db, REPEATING_AGENTS):
        script("c1").expect("create_payment", raises=RuntimeError("lost"))
        assert pay(app) == (422, {"code": "agent_unavailable"})
        [(found,)] = query(migrated_db, "SELECT id FROM payments")
        ident = uuid.UUID(str(found))
        told = verdict(ident)
        script("c1").expect("parse_callback", returns=told)
        script("c1").expect("status", given=ident, returns=NotAsked(ident))
        script("c1").expect("callback_reply", given=told, returns=REPLY)
        assert call(app) == (200, b"accept")
    said = [ctx["verdict"] for _, ctx in lines(caplog, "callback.received")]
    assert said == ["approved", "checked:not_asked"]
    world = World(tmp_path / "late", migrated_db, agents=REPEATING_AGENTS)
    world.at = NOW + timedelta(minutes=10)
    script("c1").expect("repeat", raises=RuntimeError("lost"))
    world.step()
    asyncio.run(world.client.aclose())
    asyncio.run(world.engine.dispose())
    assert status_of(migrated_db, ident) == "failed"
    assert (
        query_scalar(
            migrated_db, "SELECT count(*) FROM payment_asks WHERE ended_at IS NULL"
        )
        == 2
    )


# -- the boundary ----------------------------------------------------------------------


@pytest.fixture(params=[True, False], ids=["test server", "production"])
def log(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Log]:
    made = Log(tmp_path / "log", raw=request.param, agents=REPEATING_AGENTS)
    yield made
    asyncio.run(made.client.aclose())


@pytest.mark.parametrize("order", ["a", "a" * 255, "cs_test_a1", "A-1.b_2"])
def test_an_id_in_form_comes_back(log: Log, order: str) -> None:
    given = PageAction(
        kind="embedded", params={"secret": f"{order}_s", "n": [1]}, agent_order=order
    )
    script("c1").expect("create_payment", returns=given)
    assert asyncio.run(log.connections.create_payment("c1", REQUEST)) == given


@pytest.mark.parametrize(
    ("order", "params"),
    [
        ("", {"a": 1}),
        ("a" * 256, {"a": 1}),
        ("a b", {"a": 1}),
        ("a\n", {"a": 1}),
        ("ключ", {"a": 1}),
        ("https://pay.fake-agent.example/p", {"a": 1}),
        (17, {"a": 1}),
        ("the_secret", {"secret": "the_secret"}),
        ("the_secret", {"form": {"keys": ["x", "the_secret"]}}),
    ],
)
def test_an_id_out_of_form_is_no_payment_and_never_counted(
    log: Log,
    caplog: pytest.LogCaptureFixture,
    order: object,
    params: dict[str, object],
) -> None:
    """Whatever the HTTP status: here the agent answered nothing the client
    saw, which any other failure of a creation counts."""
    given = PageAction(kind="embedded", params=params, agent_order=order)  # type: ignore[arg-type]
    script("c1").expect("create_payment", returns=given)
    with pytest.raises(ConnectionFailedError):
        asyncio.run(log.connections.create_payment("c1", REQUEST))
    assert log.connections.details()["c1"] == {"state": "healthy", "failures": 0}
    [(level, ctx)] = lines(caplog, "connection.health")
    assert (level, ctx["reason"], ctx["counted"]) == ("ERROR", "agent_order", False)
    if isinstance(order, str) and order:
        assert all(order not in str(r.__dict__.get("ctx")) for r in caplog.records)


def test_a_verdict_with_an_id_out_of_form_is_refused(log: Log) -> None:
    script("c1").expect("status", returns=verdict(PAYMENT, "a b"))
    with pytest.raises(ConnectionFailedError):
        asyncio.run(log.connections.status("c1", PAYMENT, ORDER))


def test_the_id_is_in_the_line_of_each_call_that_has_one(
    log: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """On production's server too (``ALLOWED``); a call with none has no such
    field, as before."""
    c = log.connections
    told = verdict(PAYMENT)
    script("c1").expect("create_payment", returns=action())
    script("c1").expect("status", returns=Unknown(PAYMENT))
    script("c1").expect("status", raises=RuntimeError("x"))
    script("c1").expect("parse_callback", returns=told)
    script("c1").expect(
        "callback_reply", returns=RawReply(status=200, headers={}, body=b"")
    )
    script("c1").expect("status", returns=NotAsked(PAYMENT))
    script("c1").expect("status", returns=Unknown(PAYMENT))

    async def go() -> None:
        await c.create_payment("c1", REQUEST)
        await c.status("c1", PAYMENT, ORDER)
        with pytest.raises(ConnectionFailedError):
            await c.status("c1", PAYMENT, ORDER)
        await c.parse_callback("c1", RawRequest({}, b"{}"))
        await c.callback_reply("c1", told)
        await c.status("c1", PAYMENT)
        await c.status("c1", PAYMENT)

    with caplog.at_level(logging.INFO):
        asyncio.run(go())
    found = [ctx for _, ctx in lines(caplog, "agent.call")]
    assert [(x["call"], x["verdict"], x.get("agent_order", "-")) for x in found] == [
        ("create_payment", "page:external", ORDER),
        ("status", "unknown", ORDER),
        ("status", "error", ORDER),
        ("parse_callback", "verified:approved", ORDER),
        ("callback_reply", "reply", ORDER),
        ("status", "not_asked", "-"),
        ("status", "unknown", "-"),
    ]
    assert [
        (ctx["counted"], ctx["reason"])
        for _, ctx in lines(caplog, "connection.health")
        if ctx.get("verdict") == "not_asked"
    ] == [(False, "not_asked")]


# -- the wall, in the database ---------------------------------------------------------


@pytest.mark.parametrize("change", ["'other'", "NULL"])
def test_the_id_is_written_once(migrated_db: str, change: str) -> None:
    [ident] = payments(migrated_db, ("c1", 1))
    keep(migrated_db, ident, ORDER)
    keep(migrated_db, ident, ORDER)  # the same value changes nothing
    with pytest.raises(DBAPIError, match="agent_order of payments is written once"):
        execute(migrated_db, f"UPDATE payments SET agent_order = {change}")  # noqa: S608
    assert kept(migrated_db) == [ORDER]


@pytest.mark.parametrize(
    "field", ["charge = 1", "fee = 1", "currency = 'USD'", "connection = 'c2'"]
)
def test_the_id_opens_no_field_of_money(migrated_db: str, field: str) -> None:
    payments(migrated_db, ("c1", 1))
    with pytest.raises(DBAPIError, match="may change its status only"):
        execute(migrated_db, f"UPDATE payments SET agent_order = 'o-1', {field}")  # noqa: S608
    assert kept(migrated_db) == [None]


@pytest.mark.parametrize("order", ["", "a b", "a" * 256, "a\n", "a/b"])
def test_an_id_out_of_form_is_refused_by_the_database(
    migrated_db: str, order: str
) -> None:
    [ident] = payments(migrated_db, ("c1", 1))
    with pytest.raises(DBAPIError, match="ck_payments_agent_order"):
        keep(migrated_db, ident, order)
    keep(migrated_db, ident, "a" * 255)


def test_another_failure_of_the_write_is_no_id_taken(migrated_db: str) -> None:
    """Only the unique index says "taken"; the wall's refusal goes up."""
    [ident] = payments(migrated_db, ("c1", 1))
    keep(migrated_db, ident, ORDER)

    async def go() -> str | None:
        engine = make_engine(migrated_db)
        try:
            async with engine.connect() as conn:
                with pytest.raises(DBAPIError, match="written once"):
                    await write_agent_order(conn, ident, "other")
                return await agent_order_of(conn, ident)
        finally:
            await engine.dispose()

    assert asyncio.run(go()) == ORDER
