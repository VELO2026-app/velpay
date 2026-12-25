"""The readers of the feed that push each other out are seen (DM-415).

Over eight that wait, the oldest is let go and answers at once (DM-410). A
product that reads the feed from more places than that asks again at once and
pushes the next one out: a hundred answers and more a second, each a
transaction, and nothing said why the database is busy. Now a line of the log
at most once a minute, and a line of the Panel -- but not for the one request
that a restart of the product leaves behind.
"""

import json
import logging
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.feed import Released
from tests.conftest import query_scalar
from tests.test_feed import AUTH, PAID, ack, read, seqs, write
from tests.test_feed_waiting import client, waiting

__all__ = ["client"]  # the app with a channel, listening, its feed read

LINE = (
    "More than 8 readers wait for the payment facts at the same time, so they push"
    " each other out and keep the database busy. Let the product read the feed from"
    " one place."
)


class Clock:
    def __init__(self) -> None:
        self.at = 5000.0

    def monotonic(self) -> float:
        return self.at


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    made = Clock()
    monkeypatch.setattr("app.feed.time", SimpleNamespace(monotonic=made.monotonic))
    return made


@pytest.fixture(autouse=True)
def heard(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app.feed")


def lines(caplog: pytest.LogCaptureFixture) -> list[tuple[str, object]]:
    return [
        (r.levelname, getattr(r, "ctx", None))
        for r in caplog.records
        if getattr(r, "event", "") == "feed.readers_over"
    ]


# -- the count ---------------------------------------------------------------------


def test_the_first_is_said_at_once_and_then_once_a_minute(
    clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """Each line with the number since the last one, itself counted."""
    released = Released()
    released.add()
    assert lines(caplog) == [("WARNING", {"limit": 8, "released": 1})]
    for after in (0.0, 1.0, 59.9):
        clock.at = 5000.0 + after
        released.add()
    assert len(lines(caplog)) == 1
    clock.at = 5060.0
    released.add()
    assert lines(caplog)[1:] == [("WARNING", {"limit": 8, "released": 4})]
    clock.at = 5119.9
    released.add()
    assert len(lines(caplog)) == 2
    clock.at = 9000.0
    released.add()
    assert lines(caplog)[2:] == [("WARNING", {"limit": 8, "released": 2})]


def test_the_panel_hears_of_the_ninth_within_a_minute(clock: Clock) -> None:
    """Eight may be the requests a restart left behind; nine come back."""
    released = Released()
    assert not released.over()
    for _ in range(8):
        released.add()
        assert not released.over()
    clock.at += 59.9
    released.add()
    assert released.over()


def test_nine_in_more_than_a_minute_are_not_heard(clock: Clock) -> None:
    released = Released()
    for _ in range(30):
        released.add()
        clock.at += 7.5  # the ninth is exactly 60 s after the first
    assert not released.over()
    for _ in range(9):
        released.add()
        clock.at += 7.4
    assert released.over()


def test_the_panel_forgets_an_hour_after_the_last(clock: Clock) -> None:
    released = Released()
    for _ in range(9):
        released.add()
    clock.at += 3000.0
    released.add()  # one alone does not prolong it
    clock.at = 5000.0 + 3599.9
    assert released.over()
    clock.at = 5000.0 + 3600.0
    assert not released.over()


# -- the app -----------------------------------------------------------------------


def warned(client: TestClient) -> object:
    health = client.get("/health").json()
    assert health["status"] == "ok"
    return health.get("warnings", [])


def steady(client: TestClient) -> list[int]:
    """Nine readers of a product, each asking again as soon as it is answered,
    for a second and a half: how many answers each got."""
    until = time.monotonic() + 1.5
    answers = [0] * 9

    def go(number: int) -> None:
        while time.monotonic() < until:
            assert read(client, wait=1) == {"facts": [], "more": False}
            answers[number] += 1

    threads = [threading.Thread(target=go, args=(n,)) for n in range(9)]
    for each in threads:
        each.start()
    for each in threads:
        each.join(15)
    return answers


def test_nine_readers_all_the_time_are_a_line_and_a_warning(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Many answers, one line -- the first, of one let go --, and nothing of a
    reader in it."""
    assert sum(steady(client)) > 30
    assert lines(caplog) == [("WARNING", {"limit": 8, "released": 1})]
    [line] = [r for r in caplog.records if "readers wait" in r.getMessage()]
    assert line.getMessage() == "more than 8 readers wait for facts: 1 let go"
    assert AUTH["Authorization"].split()[1] not in json.dumps(str(line.__dict__))
    assert warned(client) == [LINE]
    assert client.get("/ready").status_code == 200


def test_eight_readers_all_the_time_are_no_line(
    client: TestClient, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Woken by a fact, answered, and waiting again -- eight are the bound;
    a request that does not wait, or finds a fact, takes no place."""
    for number in range(2, 5):
        readers = waiting(client, 8, 10)
        for _ in range(3):
            read(client, wait=0)
        write(migrated_db, PAID)
        for each in readers:
            each.join(15)
        assert [seqs(each.body) for each in readers] == [[number]] * 8
        assert seqs(read(client, wait=5)) == [number]
        ack(client, number)
    assert lines(caplog) == []
    assert warned(client) == []


def test_a_ninth_for_a_moment_is_a_line_and_no_warning(
    client: TestClient, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The oldest is let go, the newest waits (DM-410); the database holds
    nothing of it."""
    readers = waiting(client, 9, 2)
    for each in readers:
        each.join(15)
    assert readers[0].took < 1.5
    assert all(each.took >= 1.9 for each in readers[1:])
    assert lines(caplog) == [("WARNING", {"limit": 8, "released": 1})]
    assert warned(client) == []
    assert query_scalar(migrated_db, "SELECT count(*) FROM facts") == 1
