"""A callback the agent confirms, of no payment of velpay (DM-370), and the
counter of health no callback moves.

``NotOurs`` -- another kind of event, an order of another site of the
merchant: taken with the adapter's reply, one line, nothing written. The agent
is the strict fake: a reply it did not plan is red.
"""

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents.boundary import ConnectionFailedError
from app.agents.interface import CallbackRefused, NotOurs
from tests.conftest import query_scalar
from tests.fakes import script
from tests.test_agent_log import (
    CALLBACK,
    OTHER,
    PAYMENT,
    Log,
    lines,
    run,
)
from tests.test_callback import REPLY, attempt, call, client, verified

__all__ = ["client"]  # the fixture

EVENT = NotOurs(reference="evt-1")
ROWS = (
    "SELECT (SELECT count(*) FROM invoices) || ',' || (SELECT count(*) FROM payments)"
    " || ',' || (SELECT count(*) FROM status_log) || ',' ||"
    " (SELECT count(*) FROM facts) || ',' || (SELECT count(*) FROM payment_asks)"
)


def test_an_event_of_no_payment_is_taken_and_writes_nothing(
    client: TestClient, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Twice (twin REPEAT): the adapter's own reply each time, a line of the
    record, not an alarm, and not a row more than the payment's own. Changed
    by DM-419: the second within a minute is counted, not written."""
    attempt(client)
    before = query_scalar(migrated_db, ROWS)
    caplog.set_level(logging.INFO)
    caplog.clear()
    for _ in range(2):
        script("c1").expect("parse_callback", returns=EVENT).expect(
            "callback_reply", given=EVENT, returns=REPLY
        )
        assert call(client) == (200, b"accept")
    assert query_scalar(migrated_db, ROWS) == before == "1,1,3,1,0"
    found = lines(caplog, "callback.received")
    assert [(x["verdict"], x["outcome"]) for x in found] == [
        ("not_ours", "ignored"),
    ]
    assert [r for r in caplog.records if r.levelno > logging.INFO] == []
    assert "evt-1" not in caplog.text


def test_an_event_the_agent_does_not_confirm_is_not_taken(client: TestClient) -> None:
    script("c1").expect("parse_callback", returns=CallbackRefused(reason="unconfirmed"))
    assert call(client) == (503, b"")


def test_an_event_whose_reply_breaks_is_not_taken(client: TestClient) -> None:
    script("c1").expect("parse_callback", returns=EVENT).expect(
        "callback_reply", raises=RuntimeError("x")
    )
    assert call(client) == (503, b"")


@pytest.mark.parametrize(
    ("result", "level"),
    [
        ("approved", "WARNING"),
        ("declined", "INFO"),
        ("expired", "INFO"),
        ("pending", "INFO"),
    ],
)
def test_money_of_no_payment_is_a_warning_any_other_outcome_is_not(
    client: TestClient, caplog: pytest.LogCaptureFixture, result: str, level: str
) -> None:
    """A reference of velpay's own form with no row: of an ``approved`` the
    line is the only trace."""
    verdict = verified(OTHER, result)
    script("c1").expect("parse_callback", returns=verdict).expect(
        "callback_reply", given=verdict, returns=REPLY
    )
    with caplog.at_level(logging.INFO):
        assert call(client) == (200, b"accept")
    assert [
        r.levelname
        for r in caplog.records
        if getattr(r, "event", "") == "callback.unknown_payment"
    ] == [level]


def test_a_parse_that_waits_past_its_timeout_is_not_counted(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """DM-370 (the finding of DM-287): the adapter's parse awaits something;
    cut at the timeout, answered 503, the signature never confirmed -- not
    the connection's error, however many."""
    attempt(client)
    with caplog.at_level(logging.INFO):
        for _ in range(3):
            script("c1").expect("parse_callback", hangs=True)
            assert call(client) == (503, b"")
    assert client.get("/health").json()["details"]["connections"] == {
        "c1": {"state": "healthy", "failures": 0}
    }
    assert [
        (x["counted"], x["reason"], x["verdict"])
        for x in lines(caplog, "connection.health")
    ] == [(False, "unfinished_parse", "TimeoutError")] * 3


# -- the counter ---------------------------------------------------------------------


@pytest.fixture
def log(tmp_path: Path) -> Iterator[Log]:
    made = Log(tmp_path / "set", raw=False)
    yield made
    run(made.client.aclose())


def down(log: Log, times: int) -> None:
    for _ in range(times):
        script("c1").expect("status", raises=RuntimeError("down"))
        with pytest.raises(ConnectionFailedError):
            run(log.connections.status("c1", PAYMENT))


@pytest.mark.parametrize(
    ("failures", "state"), [(2, "healthy"), (3, "unhealthy")], ids=["up", "down"]
)
def test_no_callback_takes_anything_off_the_counter(
    log: Log, caplog: pytest.LogCaptureFixture, failures: int, state: str
) -> None:
    """On the test server anyone can sign a callback: neither a verified one,
    nor one not ours, nor the reply to either sets the counter back or brings
    a connection up. The pair: the agent's own answer does."""
    down(log, failures)
    caplog.clear()
    c = log.connections
    verdict = verified(PAYMENT)
    with caplog.at_level(logging.INFO):
        for told in (verdict, EVENT):
            script("c1").expect("parse_callback", returns=told)
            script("c1").expect("callback_reply", given=told, returns=REPLY)
            assert run(c.parse_callback("c1", CALLBACK)) == told
            assert run(c.callback_reply("c1", told)) == REPLY
    assert c.details()["c1"] == {"state": state, "failures": failures}
    assert [
        (x["counted"], x["reason"]) for x in lines(caplog, "connection.health")
    ] == [(False, "not_ours")]
    script("c1").expect("status", returns=verdict)
    run(c.status("c1", PAYMENT))
    assert c.details()["c1"] == {"state": "healthy", "failures": 0}
