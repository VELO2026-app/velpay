"""The lines of the callbacks velpay refuses, once a minute of a kind (DM-419).

The callback's path is not bounded by address, so what anybody sends to it
without a pause wrote two and three lines each time and pushed the rest out of
the log. The answers and the counter of health stay as they were.
"""

import logging
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agents.boundary import Connections
from app.agents.interface import CallbackRefused, NotOurs
from app.callback_refusals import Refusals
from tests.conftest import MARKER
from tests.fakes import script
from tests.test_callback import REPLY, attempt, call, client, verified

__all__ = ["client"]  # the page's app with a channel of c1

UNCONFIRMED = CallbackRefused(reason="unconfirmed")
FORM = CallbackRefused(reason="form")
EVENT = NotOurs(reference="evt-1")


class Clock:
    at = 5000.0


@pytest.fixture
def clock(client: TestClient) -> Iterator[Clock]:
    """The boundary's clock of the app, in the test's hand."""
    made = Clock()
    boundary = connections(client)
    boundary._clock = lambda: made.at
    yield made


def connections(client: TestClient) -> Connections:
    inner = client.app.app  # type: ignore[attr-defined]
    found = inner.state.page.connections
    assert isinstance(found, Connections)
    return found


@pytest.fixture(autouse=True)
def heard(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app")


def said(caplog: pytest.LogCaptureFixture) -> list[tuple[object, ...]]:
    """Every line of a callback: event, connection, verdict, number."""
    return [
        (r.event, ctx["connection"], ctx["verdict"], ctx.get("refused"))  # type: ignore[attr-defined]
        for r in caplog.records
        if (ctx := getattr(r, "ctx", None)) is not None and "verdict" in ctx
    ]


def refuse(client: TestClient, times: int, ident: str = "c1") -> None:
    for _ in range(times):
        if ident == "c1":
            script("c1").expect("parse_callback", returns=UNCONFIRMED)
        assert call(client, ident) == (503, b"")


# -- the count ---------------------------------------------------------------------


def test_the_first_at_once_then_one_a_minute_with_the_number() -> None:
    made = Refusals({"c1"})
    assert made.due("x", "c1", "unconfirmed", 100.0) == 1
    assert made.due("x", "c1", "unconfirmed", 100.0) is None
    assert made.due("x", "c1", "unconfirmed", 159.9) is None
    assert made.due("x", "c1", "unconfirmed", 160.0) == 3
    assert made.due("x", "c1", "unconfirmed", 219.9) is None
    assert made.due("x", "c1", "unconfirmed", 500.0) == 2


def test_lines_connections_and_kinds_count_apart() -> None:
    made = Refusals({"c1", "c2"})
    assert made.due("x", "c1", "unconfirmed", 0.0) == 1
    assert made.due("y", "c1", "unconfirmed", 0.0) == 1
    assert made.due("x", "c2", "unconfirmed", 0.0) == 1
    assert made.due("x", "c1", "not_ours", 0.0) == 1
    assert made.due("x", "c1", "unconfirmed", 0.0) is None


def test_the_unknown_connections_are_one_whatever_their_names() -> None:
    """The names are the sender's: a memory of each would be his to fill."""
    made = Refusals({"c1"})
    assert made.due("x", "a", "unknown_connection", 0.0) == 1
    for number in range(1000):
        assert made.due("x", f"b{number}", "unknown_connection", 0.0) is None
    assert made.due("x", "c1", "unknown_connection", 0.0) == 1  # known, no adapter
    assert len(made._last) == 2


# -- the app -----------------------------------------------------------------------


def test_a_flood_of_callbacks_with_no_signature_is_three_lines(
    client: TestClient, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    refuse(client, 50)
    assert said(caplog) == [
        ("agent.call", "c1", "refused:unconfirmed", 1),
        ("connection.health", "c1", "refused:unconfirmed", 1),
        ("callback.received", "c1", "refused:unconfirmed", 1),
    ]
    caplog.clear()
    clock.at += 60.0
    refuse(client, 2)
    assert [each[3] for each in said(caplog)] == [50, 50, 50]
    assert client.get("/health").json()["details"]["connections"]["c1"] == {
        "state": "healthy",
        "failures": 0,
    }


def test_a_flood_to_connections_nobody_knows_is_two_lines(
    client: TestClient, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    for number in range(50):
        refuse(client, 1, f"x{number}")
    assert said(caplog) == [
        ("agent.call", "x0", "error", 1),
        ("callback.received", "x0", "error", 1),
    ]
    caplog.clear()
    clock.at += 60.0
    refuse(client, 1, "x7")
    assert said(caplog) == [
        ("agent.call", "x7", "error", 50),
        ("callback.received", "x7", "error", 50),
    ]


def test_a_flood_of_one_kind_hides_no_other(
    client: TestClient, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    refuse(client, 5)
    refuse(client, 5, "nobody")
    caplog.clear()
    for _ in range(3):
        script("c1").expect("parse_callback", returns=EVENT).expect(
            "callback_reply", given=EVENT, returns=REPLY
        )
        assert call(client) == (200, b"accept")
    assert said(caplog) == [
        ("agent.call", "c1", "not_ours", 1),
        ("connection.health", "c1", "not_ours", 1),
        ("callback.received", "c1", "not_ours", 1),
        ("agent.call", "c1", "reply", 1),
    ]


def test_what_only_the_holder_of_the_key_makes_has_its_line_each_time(
    client: TestClient, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    """The pair: a callback confirmed and out of form, and one of a payment, in
    the middle of a flood -- no number, none left out."""
    ident = attempt(client)
    refuse(client, 5)
    caplog.clear()
    for _ in range(2):
        script("c1").expect("parse_callback", returns=FORM)
        assert call(client) == (503, b"")
    assert (
        said(caplog)
        == [
            ("agent.call", "c1", "refused:form", None),
            ("connection.health", "c1", "refused:form", None),
            ("callback.received", "c1", "refused:form", None),
        ]
        * 2
    )
    caplog.clear()
    verdict = verified(ident)
    script("c1").expect("parse_callback", returns=verdict)
    script("c1").expect("callback_reply", returns=REPLY)
    assert call(client) == (200, b"accept")
    received = [each for each in said(caplog) if each[0] == "callback.received"]
    assert received == [("callback.received", "c1", "approved", None)]


def test_the_number_is_in_the_line_of_any_server(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Off the test server the fields go by a list (``ALLOWED``): the number is
    on it, nothing of the body or of the sender is there."""
    from tests.conftest import client_for
    from tests.test_invoice_page import CHANNELS, make_app

    app = make_app(tmp_path / "set", migrated_db, CHANNELS, role="prod")
    for each in client_for(app):
        script("c1").expect("parse_callback", returns=UNCONFIRMED)
        assert call(each) == (503, b"")
    assert [line[3] for line in said(caplog)] == [1, 1, 1]
    written = " ".join(
        str(vars(r)) for r in caplog.records if isinstance(r.args, (tuple, dict))
    )
    assert MARKER not in written
    assert not re.search(r"sig-1|testclient", written)
