"""The readers of the feed that wait hold no connection of the pool, and there
are eight of them at most (DM-410).

Before, each request with ``wait`` held a connection of the pool for its whole
time: twenty of them -- a product started again a few times, its old requests
still waiting -- and the payment page answered 500 to a person who pays. Now
one connection of the process, outside the pool, listens for all; one reader
more lets go of the one that waited longest, whose answer is that of its time
out (contract 4.2: ``200``, no facts).
"""

import asyncio
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

import app.feed as feed
from app.database import make_engine
from app.feed import WAITING_MOST, Readers
from app.main import create_app
from tests.conftest import (
    TEST_ENV,
    client_for,
    execute,
    make_settings,
    query_scalar,
)
from tests.fakes import script
from tests.test_feed import AUTH, PAID, ack, read, seqs, write
from tests.test_invoice_page import CHANNELS, make_app, token
from tests.test_payment_page import ACTION, pay

EMPTY = {"facts": [], "more": False}
LISTENS = "SELECT count(*) FROM pg_stat_activity WHERE query LIKE 'LISTEN%'"


class Reading(threading.Thread):
    """One ``GET /v1/facts`` of a product: its answer and how long it took."""

    def __init__(self, client: TestClient, wait: int) -> None:
        super().__init__()
        self._client, self._wait = client, wait
        self.code, self.took = 0, 0.0
        self.body: dict[str, object] = {}

    def run(self) -> None:
        started = time.monotonic()
        answer = self._client.get(f"/v1/facts?limit=10&wait={self._wait}", headers=AUTH)
        self.took = time.monotonic() - started
        self.code, self.body = answer.status_code, answer.json()


def waiting(client: TestClient, count: int, wait: int) -> list[Reading]:
    """``count`` readers, each begun after the one before it waits."""
    made = [Reading(client, wait) for _ in range(count)]
    for each in made:
        each.start()
        time.sleep(0.05)
    return made


def listening(url: str) -> None:
    """Until the app listens: a few tries, never for ever."""
    for _ in range(100):
        if query_scalar(url, LISTENS) == 1:
            return
        time.sleep(0.05)
    pytest.fail("the app does not listen")


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    """The app with a channel; nothing in its feed to read."""
    for each in client_for(make_app(tmp_path / "set", migrated_db, CHANNELS)):
        read(each)
        ack(each, 1)
        listening(migrated_db)
        yield each


# -- the pool ----------------------------------------------------------------------


@pytest.mark.usefixtures("narrow")
def test_readers_that_wait_leave_the_pool_to_the_payments(
    client: TestClient, migrated_db: str
) -> None:
    """The race of the card, on a pool of two connections: eight wait, a fact
    comes and a person pays at the same moment -- the payment passes, every
    reader has the fact."""
    readers = waiting(client, WAITING_MOST, 10)
    script("c1").expect("create_payment", returns=ACTION)
    fact = threading.Thread(target=write, args=(migrated_db, PAID))
    fact.start()
    assert pay(client, token())[0] == 200
    fact.join()
    for each in readers:
        each.join(15)
        assert each.code == 200
        assert 2 in seqs(each.body)
        assert each.took < 5


@pytest.fixture
def narrow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.database.POOL_SIZE", 2)
    monkeypatch.setattr("app.database.POOL_OVERFLOW", 0)


def test_the_app_listens_on_one_connection_however_many_wait(
    client: TestClient, migrated_db: str
) -> None:
    readers = waiting(client, 5, 1)
    assert query_scalar(migrated_db, LISTENS) == 1
    for each in readers:
        each.join(15)
        assert (each.code, each.body) == (200, EMPTY)
    assert query_scalar(migrated_db, LISTENS) == 1


# -- the place ---------------------------------------------------------------------


def test_eight_wait_and_the_ninth_lets_the_oldest_go(client: TestClient) -> None:
    """The first of nine answers as if its time were out; the other eight,
    the newest among them, wait to the end of theirs."""
    assert WAITING_MOST == 8
    readers = waiting(client, 9, 3)
    for each in readers:
        each.join(15)
        assert (each.code, each.body) == (200, EMPTY)
    assert readers[0].took < 1.5
    assert all(each.took >= 2.9 for each in readers[1:])


def test_eight_wait_whole(client: TestClient) -> None:
    """The pair: at the bound nobody is let go -- and a request that does not
    wait takes no place."""
    readers = waiting(client, 8, 2)
    for _ in range(3):
        assert read(client, wait=0) == EMPTY
    for each in readers:
        each.join(15)
        assert (each.code, each.body) == (200, EMPTY)
    assert all(each.took >= 1.9 for each in readers)


def test_a_request_that_finds_facts_takes_no_place(
    client: TestClient, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``wait`` given and a fact there: answered at once, nobody let go."""

    async def never(*_: object) -> None:
        raise AssertionError("it waited")

    write(migrated_db, PAID)
    monkeypatch.setattr(Readers, "wait", never)
    assert seqs(read(client, wait=5)) == [2]


def run(what: Callable[[Readers], Awaitable[None]]) -> None:
    async def go() -> None:
        await what(Readers("postgresql+asyncpg://nobody@127.0.0.1:1/none"))

    asyncio.run(go())


def test_a_place_is_free_once_its_reader_has_left() -> None:
    """One that waits all along, and many more than eight after it, each come
    and gone: nobody is let go; the pair -- eight that stay, and one more."""

    async def what(readers: Readers) -> None:
        long = readers.enter()
        await readers.wait(long, 0)
        for _ in range(3 * WAITING_MOST):
            one = readers.enter()
            await readers.wait(one, 0)
            assert not one.let_go
            readers.leave(one)
        assert not long.let_go
        readers.leave(long)
        stay = [readers.enter() for _ in range(WAITING_MOST)]
        for each in stay:
            await readers.wait(each, 0)
        assert not any(each.let_go for each in stay)
        await readers.wait(readers.enter(), 0)
        assert [each.let_go for each in stay] == [True] + [False] * 7

    run(what)


def test_one_that_waits_again_keeps_its_place() -> None:
    """Woken by a fact another reader's acknowledgement took away, it waits on
    as the oldest it was; let go, it takes no place of anyone."""

    async def what(readers: Readers) -> None:
        stay = [readers.enter() for _ in range(WAITING_MOST)]
        for each in stay:
            await readers.wait(each, 0)
        await readers.wait(stay[0], 0)
        await readers.wait(readers.enter(), 0)
        assert [each.let_go for each in stay] == [True] + [False] * 7
        await readers.wait(stay[0], 5)  # at once
        assert [each.let_go for each in stay] == [True] + [False] * 7

    run(what)


# -- nothing missed ----------------------------------------------------------------


def test_a_fact_between_the_read_and_the_waiting_is_not_missed(
    client: TestClient, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first read finds nothing; the fact is committed and its
    notification heard before the reader waits: it does not wait."""
    issue = feed._issue
    first = True

    async def late(conn: AsyncConnection, limit: int) -> object:
        nonlocal first
        if not first:
            return await issue(conn, limit)
        first = False
        await asyncio.to_thread(write, migrated_db, PAID)
        await asyncio.sleep(0.5)
        return [], False

    monkeypatch.setattr(feed, "_issue", late)
    [reader] = waiting(client, 1, 10)
    reader.join(15)
    assert seqs(reader.body) == [2]
    assert reader.took < 5


def test_a_notification_with_nothing_to_read_waits_on(
    client: TestClient, migrated_db: str
) -> None:
    """Woken for nothing, it waits the rest of its time, no more."""
    [reader] = waiting(client, 1, 2)
    execute(migrated_db, "SELECT pg_notify('velpay_facts', '')")
    reader.join(15)
    assert (reader.code, reader.body) == (200, EMPTY)
    assert 1.9 <= reader.took < 4


# -- the connection that listens ---------------------------------------------------

KILL = (
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE query LIKE 'LISTEN%'"
)


def events(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    return [
        (r.levelname, getattr(r, "event", ""))
        for r in caplog.records
        if getattr(r, "event", "").startswith("feed.listener")
    ]


def test_a_connection_lost_is_said_and_made_again(
    client: TestClient, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A fact of the time nobody listened is read once it is back; the next
    wakes as before."""
    caplog.set_level(logging.INFO, logger="app.feed")
    [reader] = waiting(client, 1, 10)
    execute(migrated_db, KILL)
    write(migrated_db, PAID)
    reader.join(15)
    assert seqs(reader.body) == [2]
    assert reader.took < 5
    listening(migrated_db)
    assert events(caplog) == [
        ("ERROR", "feed.listener_down"),
        ("INFO", "feed.listener_up"),
    ]
    ack(client, 2)
    [reader] = waiting(client, 1, 10)
    write(migrated_db, PAID)
    reader.join(15)
    assert seqs(reader.body) == [3]
    assert reader.took < 5


def test_with_nobody_listening_a_reader_answers_at_its_time(
    migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Late, not lost: what the database holds at the end of ``wait``."""

    async def deaf(self: Readers, engine: AsyncEngine) -> None:
        raise ConnectionError

    monkeypatch.setattr(Readers, "_listen", deaf)
    for client in client_for(create_app(make_settings(TEST_ENV), migrated_db)):
        read(client)
        ack(client, 1)
        [reader] = waiting(client, 1, 2)
        write(migrated_db, PAID)
        reader.join(15)
    assert seqs(reader.body) == [2]
    assert 1.9 <= reader.took < 4


def test_a_database_down_is_one_line_not_one_a_try(
    unreachable_url: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(feed, "LISTENER_RETRY_S", 0.01)
    tries = 0
    listen = Readers._listen

    async def counted(self: Readers, engine: AsyncEngine) -> None:
        nonlocal tries
        tries += 1
        await listen(self, engine)

    monkeypatch.setattr(Readers, "_listen", counted)

    async def go() -> None:
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.5):
                await Readers(unreachable_url).run()

    asyncio.run(go())
    assert tries > 3
    assert events(caplog) == [("ERROR", "feed.listener_down")]


def test_a_connection_whose_other_end_is_gone_is_found(
    migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No word and no end: the question of every ``LISTENER_CHECK_S`` is not
    answered in time -- the connection is dropped, an error, not waited for.
    The pair: one that answers is asked again and again."""
    monkeypatch.setattr(feed, "LISTENER_CHECK_S", 0.05)
    monkeypatch.setattr(feed, "CONNECT_TIMEOUT_S", 0.2)
    asked = 0

    async def silent(engine: AsyncEngine, answers: int) -> None:
        async with engine.connect() as conn:
            raw = await conn.get_raw_connection()
            kind = type(raw.driver_connection)
        execute_ = kind.execute  # type: ignore[union-attr]

        async def say(self: object, query: str, *args: object) -> object:
            nonlocal asked
            if query != "SELECT 1":
                return await execute_(self, query, *args)
            asked += 1
            if asked > answers:
                await asyncio.sleep(60)
            return "SELECT 1"

        monkeypatch.setattr(kind, "execute", say)

    async def go() -> None:
        engine = make_engine(migrated_db)
        await silent(engine, answers=3)
        async with asyncio.timeout(5):
            with pytest.raises(TimeoutError):
                await Readers(migrated_db)._listen(engine)
        async with engine.connect() as conn:
            left = await conn.scalar(text(LISTENS))
        assert left == 0
        await engine.dispose()

    asyncio.run(go())
    assert asked == 4


def test_the_app_leaves_no_connection_behind(tmp_path: Path, migrated_db: str) -> None:
    for _ in client_for(make_app(tmp_path / "set", migrated_db, CHANNELS)):
        listening(migrated_db)
    assert cast(int, query_scalar(migrated_db, LISTENS)) == 0
