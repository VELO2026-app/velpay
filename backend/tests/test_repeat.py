"""A creation repeated for the id of its order (DM-370, migration 0009).

The agent here knows its orders by its own id alone (``REPEATING_AGENTS``).
The id is lost when the answer to the creation never comes, or when the
database fails before it is written. The reconciliation has the creation
repeated -- the same key, the same request, field by field as it was -- keeps
the id, and asks by it. The agent is the strict fake: a repeat with another
request, or one more than planned, is red.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.agents.boundary import ConnectionFailedError
from app.agents.interface import (
    TRACE,
    Ordered,
    OrderOdd,
    PageAction,
    PaymentRequest,
    Unknown,
    Verified,
)
from app.agents.registry import find
from app.database import make_engine
from app.ledger import keep_agent_order, write_agent_order
from app.settle import settle
from tests.conftest import MARKER, execute, query_scalar
from tests.fakes import AGENTS, REPEATING_AGENTS, script
from tests.test_agent_log import PAYMENT, REQUEST, Log, lines
from tests.test_agent_order import facts, journal, kept
from tests.test_attempt_reuse import query
from tests.test_invoice_page import NOW, token
from tests.test_reconcile_fair import World, payments, status_of
from tests.test_refund_late import app_client, no_reconciliation

__all__ = ["no_reconciliation"]  # the fixture

ORDER = "ord_test_a1"
URL = "https://pay.fake-agent.example/p"
FAILED = ("invoice.attempt_failed", '{"code": "agent_unavailable"}')
EXPIRED = ("invoice.attempt_failed", '{"code": "attempt_expired"}')
MINUTE = timedelta(minutes=1)
TERM = timedelta(seconds=900)
CONTROL = 2 * TERM + MINUTE
"""When the ``control`` ask of an attempt failed at once is surely due."""


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from app_client(tmp_path / "set", migrated_db, REPEATING_AGENTS)


@pytest.fixture
def world(tmp_path: Path, migrated_db: str) -> Iterator[World]:
    made = World(tmp_path / "world", migrated_db, agents=REPEATING_AGENTS)
    yield made
    asyncio.run(made.client.aclose())
    asyncio.run(made.engine.dispose())


def asked_first() -> PaymentRequest:
    """The request of the last creation, as the agent got it."""
    found = [given for name, given in script("c1").taken if name == "create_payment"]
    assert isinstance(found[-1], PaymentRequest)
    return found[-1]


def lost(client: TestClient, key: str = "k-1") -> PaymentRequest:
    """An attempt whose answer never came: ``failed``, its ask open."""
    script("c1").expect("create_payment", raises=RuntimeError("lost"))
    response = client.post(
        "/v1/page/payment", json={"token": token(key=key), "channel": "card"}
    )
    assert response.json() == {"code": "agent_unavailable"}
    return asked_first()


def broken(client: TestClient, url: str) -> PaymentRequest:
    """An attempt the agent answered and the database did not keep:
    ``created``, no action, no id."""
    boom = "ADD CONSTRAINT boom CHECK (kind = 'none') NOT VALID"
    execute(url, f"ALTER TABLE payment_actions {boom}")
    script("c1").expect(
        "create_payment",
        returns=PageAction(kind="external", url=URL, agent_order=ORDER),
    )
    response = client.post(
        "/v1/page/payment", json={"token": token(), "channel": "card"}
    )
    assert response.status_code == 500
    execute(url, "ALTER TABLE payment_actions DROP CONSTRAINT boom")
    assert kept(url) == [None]
    assert journal(url) == ["->created"]
    return asked_first()


def ordered(request: PaymentRequest, order: str = ORDER) -> Ordered:
    return Ordered(payment_id=request.payment_id, agent_order=order)


def told(request: PaymentRequest, result: str) -> Verified:
    return Verified(request.payment_id, result, request.charge, "EUR")  # type: ignore[arg-type]


def step(world: World, after: timedelta) -> None:
    world.at = NOW + after
    world.step()


def open_asks(url: str) -> object:
    return query_scalar(url, "SELECT count(*) FROM payment_asks WHERE ended_at IS NULL")


def answered(status: int) -> Callable[[], Awaitable[None]]:
    """The agent's HTTP status of the call running, as the hook of the core's
    client notes it."""

    async def note() -> None:
        trace = TRACE.get()
        assert trace is not None
        trace.http_status = status

    return note


# -- the id found --------------------------------------------------------------------


def test_an_answer_lost_is_finished_by_the_agent_s_own_id(
    client: TestClient, world: World, migrated_db: str
) -> None:
    """The very request of the attempt, though the configuration of this
    process is another; then the status by the id; the ask ended. The next
    step asks nobody (twin REPEAT)."""
    request = lost(client)
    ident = request.payment_id
    script("c1").expect("repeat", given=request, returns=ordered(request))
    script("c1").expect(
        "status", given=(ident, ORDER), returns=told(request, "expired")
    )
    step(world, CONTROL)
    assert kept(migrated_db) == [ORDER]
    assert status_of(migrated_db, ident) == "failed"
    assert open_asks(migrated_db) == 0
    assert facts(migrated_db) == [FAILED]
    step(world, CONTROL + MINUTE)


def test_a_write_lost_is_finished_by_the_agent_s_own_id(
    client: TestClient, world: World, migrated_db: str
) -> None:
    request = broken(client, migrated_db)
    ident = request.payment_id
    script("c1").expect("repeat", given=request, returns=ordered(request))
    script("c1").expect(
        "status", given=(ident, ORDER), returns=told(request, "pending")
    )
    step(world, 2 * MINUTE)
    assert kept(migrated_db) == [ORDER]
    assert status_of(migrated_db, ident) == "pending"
    script("c1").expect(
        "status", given=(ident, ORDER), returns=told(request, "expired")
    )
    step(world, TERM + 5 * MINUTE)
    assert journal(migrated_db)[-1] == "pending>expired"
    assert facts(migrated_db) == [EXPIRED]


def test_an_agent_that_knows_velpay_s_id_is_asked_as_before(
    tmp_path: Path, migrated_db: str
) -> None:
    """The pair: the same loss, no repeat -- the strict fake plans none."""
    for client in app_client(tmp_path / "set", migrated_db, AGENTS):
        request = broken(client, migrated_db)
    world = World(tmp_path / "world", migrated_db, agents=AGENTS)
    script("c1").expect(
        "status", given=request.payment_id, returns=told(request, "expired")
    )
    step(world, 2 * MINUTE)
    asyncio.run(world.client.aclose())
    asyncio.run(world.engine.dispose())
    assert kept(migrated_db) == [None]
    assert status_of(migrated_db, request.payment_id) == "expired"


# -- the agent has no such order -----------------------------------------------------


def test_a_creation_the_agent_refuses_ends_by_the_term(
    client: TestClient, world: World, migrated_db: str
) -> None:
    """Within the term kept, past it closed: the agent's answer (TZ 10.9)."""
    request = broken(client, migrated_db)
    none = Unknown(request.payment_id)
    script("c1").expect("repeat", given=request, returns=none)
    step(world, 2 * MINUTE)
    assert status_of(migrated_db, request.payment_id) == "created"
    assert facts(migrated_db) == []
    script("c1").expect("repeat", given=request, returns=none)
    step(world, TERM + MINUTE)
    assert status_of(migrated_db, request.payment_id) == "failed"
    assert facts(migrated_db) == [FAILED]
    assert kept(migrated_db) == [None]


def test_a_creation_the_agent_refuses_ends_the_control_ask(
    client: TestClient, world: World, migrated_db: str
) -> None:
    request = lost(client)
    script("c1").expect("repeat", given=request, returns=Unknown(request.payment_id))
    step(world, CONTROL)
    assert open_asks(migrated_db) == 0
    assert facts(migrated_db) == [FAILED]


# -- nothing learnt ------------------------------------------------------------------


def odd_of(world: World) -> object:
    return world.connections.details()["c1"].get("odd")  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "how",
    [
        {"raises": RuntimeError("x")},
        {"runs": answered(500), "raises": RuntimeError("x")},
        {"runs": answered(429), "raises": RuntimeError("x")},
        {"returns": "odd"},
        {"returns": Ordered(PAYMENT, ORDER)},
        {"returns": "bad"},
        {"returns": PageAction(kind="external", url=URL, agent_order=ORDER)},
    ],
    ids=["silent", "500", "429", "odd", "another payment", "bad id", "an action"],
)
def test_nothing_learnt_closes_nothing_and_counts_nothing(
    client: TestClient,
    world: World,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    how: dict[str, object],
) -> None:
    """Past the term: not closed, asked again on the next round, in ``odd``
    and an error of the log; the counter of health does not move."""
    request = broken(client, migrated_db)
    odd = OrderOdd(request.payment_id)
    given = {"odd": odd, "bad": ordered(request, "a b")}
    if how.get("returns") in ("odd", "bad"):
        how = {"returns": given[str(how["returns"])]}
    for after in (TERM + MINUTE, TERM + 2 * MINUTE):
        script("c1").expect("repeat", given=request, **how)
        step(world, after)
    assert status_of(migrated_db, request.payment_id) == "created"
    assert kept(migrated_db) == [None]
    assert facts(migrated_db) == []
    assert odd_of(world) == 1
    assert [
        r.levelname
        for r in caplog.records
        if getattr(r, "event", "") == "reconcile.not_asked_overdue"
    ] == ["ERROR"]
    details = world.connections.details()["c1"]
    assert isinstance(details, dict)
    assert (details["state"], details["failures"]) == ("healthy", 0)
    script("c1").expect("repeat", given=request, returns=ordered(request))
    script("c1").expect(
        "status",
        given=(request.payment_id, ORDER),
        returns=told(request, "expired"),
    )
    step(world, TERM + 3 * MINUTE)
    assert odd_of(world) is None
    assert status_of(migrated_db, request.payment_id) == "expired"


@pytest.mark.parametrize(("status", "asked"), [(None, 1), (500, 2)])
def test_only_silence_takes_the_connection_down_for_the_step(
    client: TestClient, world: World, status: int | None, asked: int
) -> None:
    """An error the agent answers with may be the one it keeps under the key
    of this order alone: the next payment is asked all the same."""
    for key in ("k-1", "k-2"):
        lost(client, key)
    before = len(script("c1").taken)
    for _ in range(asked):
        script("c1").expect(
            "repeat",
            raises=RuntimeError("x"),
            runs=None if status is None else answered(status),
        )
    step(world, CONTROL)
    assert len(script("c1").taken) - before == asked


def test_a_payment_that_kept_no_request_is_not_repeated(
    world: World, migrated_db: str
) -> None:
    """The strict fake plans no call at all."""
    [ident] = payments(migrated_db, ("c1", 1))
    world.step()
    assert status_of(migrated_db, ident) == "pending"
    assert odd_of(world) == 1


def test_an_id_another_payment_has_is_not_kept(
    client: TestClient,
    world: World,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Two payments the agent gives one id for: the first keeps it, the
    second is left, an error once an hour."""
    first, second = lost(client, "k-1"), lost(client, "k-2")
    script("c1").expect("repeat", given=first, returns=ordered(first))
    script("c1").expect(
        "status", given=(first.payment_id, ORDER), returns=told(first, "expired")
    )
    script("c1").expect("repeat", given=second, returns=ordered(second))
    step(world, CONTROL)
    script("c1").expect("repeat", given=second, returns=ordered(second))
    step(world, CONTROL + MINUTE)
    assert kept(migrated_db) == [ORDER, None]
    assert open_asks(migrated_db) == 1
    found = [
        (r.levelname, r.ctx)  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == "payment.agent_order_taken"
    ]
    assert found == [
        (
            "ERROR",
            {
                "connection": "c1",
                "payment": str(second.payment_id),
                "agent_order": ORDER,
            },
        )
    ]


# -- races ---------------------------------------------------------------------------


def test_the_page_s_second_transaction_and_the_repeat_keep_one_id(
    migrated_db: str,
) -> None:
    """The page holds the invoice and the payment and writes its id; the
    reconciliation waits on the invoice, then finds it: the page's stays."""
    [ident] = payments(migrated_db, ("c1", 1))

    async def go() -> str | None:
        engine = make_engine(migrated_db)
        try:
            async with engine.connect() as page, engine.connect() as other:
                await page.execute(text("SELECT 1 FROM invoices FOR UPDATE"))

                async def repeat() -> str | None:
                    found = await keep_agent_order(other, ident, "late")
                    await other.commit()
                    return found

                task = asyncio.create_task(repeat())
                await asyncio.sleep(0.3)
                assert not task.done()
                await page.execute(text("SELECT 1 FROM payments FOR UPDATE"))
                assert await write_agent_order(page, ident, ORDER)
                await page.commit()
                return await asyncio.wait_for(task, 10)
        finally:
            await engine.dispose()

    assert asyncio.run(go()) == ORDER
    assert kept(migrated_db) == [ORDER]


def test_two_payments_with_one_id_repeated_at_once(migrated_db: str) -> None:
    one, two = payments(migrated_db, ("c1", 1), ("c1", 2))

    async def go() -> tuple[object, object]:
        engine = make_engine(migrated_db)
        try:
            async with engine.connect() as a, engine.connect() as b:
                first = await keep_agent_order(a, one, ORDER)
                task = asyncio.create_task(keep_agent_order(b, two, ORDER))
                await asyncio.sleep(0.3)
                assert not task.done()
                await a.commit()
                second = await asyncio.wait_for(task, 10)
                await b.commit()
                return first, second
        finally:
            await engine.dispose()

    assert asyncio.run(go()) == (ORDER, None)


def test_a_callback_while_the_repeated_order_is_asked_is_one_transition(
    client: TestClient, world: World, migrated_db: str
) -> None:
    """The id kept, the agent asked by it; its callback comes before its
    answer: one move, one fact."""
    request = broken(client, migrated_db)
    ident = request.payment_id

    async def callback() -> None:
        engine = make_engine(migrated_db)
        async with engine.begin() as conn:
            verdict = Verified(ident, "approved", request.charge, "EUR", ORDER)
            assert await settle(conn, ident, verdict, "c1", 900, world.at) == "applied"
        await engine.dispose()

    script("c1").expect("repeat", given=request, returns=ordered(request))
    script("c1").expect(
        "status",
        given=(ident, ORDER),
        returns=told(request, "approved"),
        runs=callback,
    )
    step(world, 2 * MINUTE)
    assert journal(migrated_db) == ["->created", "created>pending", "pending>approved"]
    assert [kind for kind, _ in facts(migrated_db)] == ["invoice.paid"]


# -- the request kept ----------------------------------------------------------------


def test_the_request_kept_is_what_the_agent_was_asked_and_no_more(
    client: TestClient, migrated_db: str
) -> None:
    """Every field written out: nothing of a person, no secret, no id of the
    invoice's token."""
    lost(client)
    [(found,)] = query(migrated_db, "SELECT request FROM payments")
    assert found == {
        "method": "m-card",
        "lang": "en",
        "item_name": "Balance top-up",
        "callback_url": "https://pay.instance.test/v1/callback/c1",
        "lifetime_s": 900,
    }
    assert MARKER not in json.dumps(found)


@pytest.mark.parametrize("change", ["NULL", "'{}'"])
def test_the_request_is_never_changed(
    client: TestClient, migrated_db: str, change: str
) -> None:
    lost(client)
    with pytest.raises(DBAPIError, match="may change its status only"):
        execute(migrated_db, f"UPDATE payments SET request = {change}")  # noqa: S608


@pytest.mark.parametrize("value", ["'[]'", "'1'", "'null'"])
def test_a_request_is_an_object(migrated_db: str, value: str) -> None:
    payments(migrated_db, ("c1", 1))
    with pytest.raises(DBAPIError, match="ck_payments_request"):
        execute(
            migrated_db,
            "INSERT INTO payments SELECT gen_random_uuid(), invoice_id, channel,"  # noqa: S608
            " connection, charge, fee, currency, 'created', created_at, created_at,"
            f" NULL, {value} FROM payments",
        )


# -- the boundary --------------------------------------------------------------------


@pytest.fixture
def log(tmp_path: Path) -> Iterator[Log]:
    made = Log(tmp_path / "log", raw=True, agents=REPEATING_AGENTS)
    yield made
    asyncio.run(made.client.aclose())


def test_an_action_without_the_id_is_no_payment(log: Log) -> None:
    """An agent asked by its own id alone gives it with every action, or the
    payment could not be finished: the page gets no form."""
    script("c1").expect("create_payment", returns=PageAction("external", {}, URL))
    with pytest.raises(ConnectionFailedError) as failed:
        asyncio.run(log.connections.create_payment("c1", REQUEST))
    assert failed.value.kind == "agent_order"


@pytest.mark.parametrize("ident", ["c1", "c2"], ids=["offered", "finishing"])
def test_a_repeat_goes_to_either_connection_and_is_a_line(
    log: Log, caplog: pytest.LogCaptureFixture, ident: str
) -> None:
    script(ident).expect("repeat", given=REQUEST, returns=Ordered(PAYMENT, ORDER))
    with caplog.at_level(logging.INFO):
        found = asyncio.run(log.connections.repeat(ident, REQUEST))
    assert found == Ordered(PAYMENT, ORDER)
    [line] = lines(caplog, "agent.call")
    assert (line["call"], line["verdict"]) == ("repeat", "ordered")
    assert (line["order"], line["agent_order"]) == (str(PAYMENT), ORDER)
    assert "page_host" not in line


def test_a_repeat_that_goes_well_takes_nothing_off_the_counter(log: Log) -> None:
    script("c1").expect("status", raises=RuntimeError("down"))
    with pytest.raises(ConnectionFailedError):
        asyncio.run(log.connections.status("c1", PAYMENT, ORDER))
    script("c1").expect("repeat", returns=Ordered(PAYMENT, ORDER))
    asyncio.run(log.connections.repeat("c1", REQUEST))
    assert log.connections.details()["c1"] == {"state": "healthy", "failures": 1}


def test_a_repeat_that_hangs_is_cut(tmp_path: Path) -> None:
    from tests.fakes import agents_with

    made = Log(tmp_path / "log", raw=True, agents=agents_with({}, repeats=True))
    script("c1").expect("repeat", hangs=True)
    with pytest.raises(ConnectionFailedError) as failed:
        asyncio.run(made.connections.repeat("c1", REQUEST))
    assert (failed.value.kind, failed.value.answered) == ("TimeoutError", False)
    asyncio.run(made.client.aclose())


def test_the_registry_wants_a_word_of_the_repeat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "zzrepeat"
    (root / "zzone").mkdir(parents=True)
    (root / "__init__.py").write_text("", encoding="utf-8")
    (root / "zzone" / "words.txt").write_text("zzone\n", encoding="utf-8")
    (root / "zzone" / "__init__.py").write_text(
        "from dataclasses import replace\n"
        "from tests.fakes import FAKE\n"
        "AGENT_TYPE = replace(FAKE, name='zzone', repeats_creation='yes')\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(RuntimeError, match="repeats_creation is not a bool"):
        find([str(root)], "zzrepeat")
