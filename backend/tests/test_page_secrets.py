"""What opens the agent's form of an order is in no line of the log (DM-373):
the address of its page, the values of an action's ``params``.

The fence: a marked address and marked tokens go through every path that ends
in a line -- the raw body of each call, the agent's words, a creation thrown
away, a failure of the database -- and the whole log, as the server writes it,
``/health`` and the texts of the errors are searched for them. Each "is not
there" stands with what is there instead.
"""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.agents.boundary import ConnectionFailedError
from app.agents.interface import (
    CallbackRefused,
    OrderOdd,
    PageAction,
    RawRequest,
    Verified,
    note,
)
from app.database import make_pool
from app.payments import AttemptNotKeptError
from primer_report import JsonFormatter
from tests.conftest import TEST_ENV, client_for, execute, query_scalar
from tests.fakes import REPEATING_AGENTS, script
from tests.test_agent_log import PAYMENT, REQUEST, Log, lines
from tests.test_invoice_page import CHANNELS, make_app, token

HOST = "pay.fake-agent.example"
SECRET = "Zq7pageTOKEN"  # noqa: S105 -- a mark, invented
URL = f"https://{HOST}/page?vkh={SECRET}#x"
SHORT = "s3cr"
"""A token too short for the rule of the runs: known by the action alone."""
LONG = "form_a1B2c3D4e5F6_opens_G7"
ORDER = "ord_1234567890abcdefghij"
EMBEDDED = PageAction(
    kind="embedded",
    params={"client": LONG, "deep": [{"k": SHORT}], "two": "of us", "pub": "wordsonly"},
    agent_order=ORDER,
)
FRAME = PageAction(kind="frame", url=URL, agent_order=ORDER)
MARKS = (SECRET, LONG, SHORT, "vkh=")


@pytest.fixture(autouse=True)
def release(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRIMER_RELEASE", TEST_ENV["PRIMER_RELEASE"])
    monkeypatch.setenv("PRIMER_COMMIT", TEST_ENV["PRIMER_COMMIT"])


def written(caplog: pytest.LogCaptureFixture) -> str:
    """The log as the server writes it, tracebacks too, and every field."""
    formatter = JsonFormatter("velpay")
    return "\n".join(
        formatter.format(r) + str(r.__dict__.get("ctx")) for r in caplog.records
    )


def clean(shown: str) -> None:
    for mark in MARKS:
        assert mark not in shown, mark


@pytest.fixture(params=[True, False], ids=["test server", "production"])
def log(
    request: pytest.FixtureRequest, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> Iterator[Log]:
    caplog.set_level(logging.DEBUG)
    made = Log(tmp_path / "log", raw=request.param, agents=REPEATING_AGENTS)
    yield made
    asyncio.run(made.client.aclose())


def says(
    log: Log, body: object, status: str = "Done", code: str = "1"
) -> Callable[[], Awaitable[None]]:
    """The fake's call to its agent, whose answer is ``body``."""

    async def run() -> None:
        log.client._transport = httpx.MockTransport(
            lambda _: httpx.Response(200, content=json.dumps(body))
        )
        await log.client.post("https://agent.example/api")
        note(status, code)

    return run


def raw_of(log: Log, caplog: pytest.LogCaptureFixture) -> object:
    """The body in the last line of a call; on production there is none."""
    line = lines(caplog, "agent.call")[-1]
    if not log.connections._raw:
        assert "raw" not in line
        return None
    return json.loads(str(line["raw"]))


# -- each call -----------------------------------------------------------------------

BODY = {
    "url": URL,
    "id": ORDER,
    "ref": str(PAYMENT),
    "form_key": LONG,
    "small": SHORT,
    "note": f"open {URL} or {LONG} now",
    "short": f"open {SHORT} now",
    "two": "of us",
    "inside": "k=wordsonly;",
    "list": [{"deep": f"{SHORT}"}, 1.50, True, None],
    "status": "waiting_for_its_payment",
}


@pytest.mark.parametrize("action", [FRAME, EMBEDDED], ids=["frame", "embedded"])
def test_a_creation_says_the_host_and_never_the_address(
    log: Log, caplog: pytest.LogCaptureFixture, action: PageAction
) -> None:
    script("c1").expect("create_payment", returns=action, runs=says(log, BODY))
    assert asyncio.run(log.connections.create_payment("c1", REQUEST)) == action
    [line] = lines(caplog, "agent.call")
    assert line["agent_order"] == ORDER
    assert line.get("page_host") == (HOST if action is FRAME else None)
    assert line["verdict"] == f"page:{action.kind}"
    shown = raw_of(log, caplog)
    small = SHORT if action is FRAME else "***"
    if shown is not None:
        assert shown == {
            "url": f"https://{HOST}/***",
            "id": ORDER,
            "ref": str(PAYMENT),
            "form_key": "***",
            "small": small,
            "note": f"open https://{HOST}/*** or *** now",
            "short": f"open {small} now",
            "two": "of us" if action is FRAME else "***",
            "inside": "k=wordsonly;" if action is FRAME else "k=***;",
            "list": [{"deep": small}, 1.5, True, None],
            "status": "waiting_for_its_payment",
        }
        assert "1.5," in str(line["raw"])
    for mark in MARKS if action is EMBEDDED else (SECRET, LONG, "vkh="):
        assert mark not in written(caplog), mark


@pytest.mark.parametrize(
    ("action", "host"),
    [
        (
            PageAction(kind="frame", url=f"https://evil.example/{SECRET}"),
            "evil.example",
        ),
        (PageAction(kind="frame", url=f"https://x:{SECRET}@{HOST}/"), HOST),
        (
            PageAction(kind="frame", url="https://a1b2c3d4e5f6g7h8i9j0.example/"),
            "***",
        ),
        (PageAction(kind="frame", url=f"https://[{SECRET}"), None),
        (PageAction(kind="embedded", params={"k": SHORT}, agent_order=SHORT), None),
        (PageAction(kind="embedded", params={"k": SHORT}), None),
    ],
    ids=["off host", "credentials", "a token for a host", "broken", "id", "no id"],
)
def test_an_action_thrown_away_leaves_nothing_of_itself(
    log: Log,
    caplog: pytest.LogCaptureFixture,
    action: PageAction,
    host: str | None,
) -> None:
    """Off the agent's hosts, or its id out of form: the page gets nothing,
    and neither does the log -- a short value of ``params`` too, known from
    the action itself."""
    body = {"small": SHORT if action.params else "x", "url": URL}
    script("c1").expect("create_payment", returns=action, runs=says(log, body))
    with pytest.raises(ConnectionFailedError) as failed:
        asyncio.run(log.connections.create_payment("c1", REQUEST))
    [line] = lines(caplog, "agent.call")
    assert line.get("page_host") == host
    assert "agent_order" not in line
    clean(written(caplog) + str(failed.value) + repr(failed.value))
    clean(json.dumps(log.connections.details()))
    shown = raw_of(log, caplog)
    if shown is not None:
        assert isinstance(shown, dict)
        assert shown["url"] == f"https://{HOST}/***"


def test_a_creation_that_raised_leaves_no_address_and_no_token(
    log: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """No action in the boundary's hands: the form of a token alone."""
    body = {"url": URL, "form_key": LONG, "reason": "Duplicate Order ID"}
    script("c1").expect(
        "create_payment", raises=RuntimeError(f"{URL} {LONG}"), runs=says(log, body)
    )
    with pytest.raises(ConnectionFailedError) as failed:
        asyncio.run(log.connections.create_payment("c1", REQUEST))
    clean(written(caplog) + str(failed.value))
    shown = raw_of(log, caplog)
    if shown is not None:
        assert shown == {
            "url": f"https://{HOST}/***",
            "form_key": "***",
            "reason": "Duplicate Order ID",
        }


def test_a_status_and_a_callback_leave_no_address_and_no_token(
    log: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """The agent's object of an order carries its page all the way; a
    callback refused has no payment the boundary could know."""
    body = {**BODY, "small": "x", "short": "x", "list": []}
    c = log.connections
    told = Verified(PAYMENT, "approved", 1, "EUR", ORDER)
    script("c1").expect("status", returns=told, runs=says(log, body))
    script("c1").expect("status", returns=OrderOdd(PAYMENT), runs=says(log, body))
    script("c1").expect("parse_callback", returns=told)
    script("c1").expect("parse_callback", returns=CallbackRefused(reason="form"))
    raw = RawRequest({}, json.dumps(body).encode())
    asyncio.run(c.status("c1", PAYMENT, ORDER))
    shown = [raw_of(log, caplog)]
    asyncio.run(c.status("c1", PAYMENT, ORDER))
    shown.append(raw_of(log, caplog))
    asyncio.run(c.parse_callback("c1", raw))
    shown.append(raw_of(log, caplog))
    for each in shown:
        if each is not None:
            assert isinstance(each, dict)
            assert each["url"] == f"https://{HOST}/***"
            assert (each["id"], each["ref"]) == (ORDER, str(PAYMENT))
    asyncio.run(c.parse_callback("c1", raw))
    refused = raw_of(log, caplog)
    if refused is not None:
        assert isinstance(refused, dict)
        assert (refused["id"], refused["ref"]) == ("***", "***")
    clean(written(caplog))


def test_the_agent_s_words_are_searched_too(
    log: Log, caplog: pytest.LogCaptureFixture
) -> None:
    """``agent_status`` and ``reason_code`` are the agent's texts, on
    production's server as well."""
    script("c1").expect(
        "create_payment",
        returns=EMBEDDED,
        runs=says(log, {}, f"{SHORT} at {URL}", SHORT),
    )
    asyncio.run(log.connections.create_payment("c1", REQUEST))
    [line] = lines(caplog, "agent.call")
    assert (line["agent_status"], line["reason_code"]) == (
        f"*** at https://{HOST}/***",
        "***",
    )
    clean(written(caplog))


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        ("a1" + "b" * 17, "a1" + "b" * 17),
        ("a1" + "b" * 18, "***"),
        ("b" * 40, "b" * 40),
        ("a1bbbbbbb bbbbbbbbbbbbb", "a1bbbbbbb bbbbbbbbbbbbb"),
        (f"x{'1' * 25}\t{'2' * 5}", "***\t22222"),
        ("HTTPS://Pay.Example/a?b", "https://pay.example/***"),
        ("ftp://u:p@h.example:21/x", "https://h.example/***"),
        ("https://[broken/x", "https://***/***"),
        ("1https://h.example/x", "https://h.example/***"),
        ("a:b://h.example/x,c://i.example", "a:https://h.example/***"),
        (f"see({URL})", f"see(https://{HOST}/***"),
        (str(PAYMENT), str(PAYMENT)),
        (str(PAYMENT).replace("1", "2"), "***"),
        (ORDER, ORDER),
        (ORDER + "x", "***"),
        ("AStatusWithNoDigitAtAll", "AStatusWithNoDigitAtAll"),
    ],
)
def test_the_rule_of_a_text(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, said: str, shown: str
) -> None:
    """19 characters and 20, a digit or none, an address in every form, and
    the two exceptions, whole -- by the value of a field and by its name."""
    log = Log(tmp_path / "log", raw=True, agents=REPEATING_AGENTS)
    body = {"v": said, "n": {said: 1}}
    script("c1").expect("status", returns=OrderOdd(PAYMENT), runs=says(log, body))
    with caplog.at_level(logging.INFO):
        asyncio.run(log.connections.status("c1", PAYMENT, ORDER))
    assert raw_of(log, caplog) == {"v": shown, "n": {shown: 1}}
    asyncio.run(log.client.aclose())


def test_an_id_with_a_value_of_the_action_inside_is_not_hidden(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The id is the one way to the order in the agent's cabinet."""
    action = PageAction(
        kind="embedded", params={"key": "abcdefghij"}, agent_order=ORDER
    )
    log = Log(tmp_path / "log", raw=True, agents=REPEATING_AGENTS)
    script("c1").expect("create_payment", returns=action, runs=says(log, {"i": ORDER}))
    with caplog.at_level(logging.INFO):
        asyncio.run(log.connections.create_payment("c1", REQUEST))
    assert raw_of(log, caplog) == {"i": ORDER}
    asyncio.run(log.client.aclose())


def test_a_long_body_of_anyone_is_read_in_the_time_of_its_length(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A callback nobody signed: 300 000 letters that never become an
    address -- by the square of the length it would stand for minutes, and
    the boundary's timeout does not cover its own line."""
    log = Log(tmp_path / "log", raw=True, agents=REPEATING_AGENTS)
    body = json.dumps({"v": "a" * 300_000, "w": "a:" * 100_000}).encode()
    script("c1").expect("parse_callback", returns=CallbackRefused(reason="unconfirmed"))
    started = time.monotonic()
    with caplog.at_level(logging.INFO):
        asyncio.run(log.connections.parse_callback("c1", RawRequest({}, body)))
    assert time.monotonic() - started < 5
    assert json.loads(body) == raw_of(log, caplog)
    asyncio.run(log.client.aclose())


def test_velpay_s_own_words_of_a_line_stay(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The closed list of the fields not searched: a kind of an error as
    long as a token is still the kind."""

    class Broken20CharactersOrMoreError(Exception):
        pass

    log = Log(tmp_path / "log", raw=False, agents=REPEATING_AGENTS)
    script("c1").expect("status", raises=Broken20CharactersOrMoreError())
    with pytest.raises(ConnectionFailedError):
        asyncio.run(log.connections.status("c1", PAYMENT, ORDER))
    [line] = lines(caplog, "agent.call")
    assert line["error_class"] == "Broken20CharactersOrMoreError"
    assert (line["order"], line["agent_order"]) == (str(PAYMENT), ORDER)
    asyncio.run(log.client.aclose())


# -- the database --------------------------------------------------------------------


@pytest.mark.parametrize("role", ["test", "prod"])
@pytest.mark.parametrize("action", [FRAME, EMBEDDED], ids=["frame", "embedded"])
def test_a_write_the_database_refuses_leaves_nothing_in_the_log(
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    role: str,
    action: PageAction,
) -> None:
    """The finding of the gate: the error of a refused row holds the row.
    The page gets a 500 as before; the log -- the kind and the payment."""
    caplog.set_level(logging.DEBUG)
    execute(
        migrated_db,
        "ALTER TABLE payment_actions ADD CONSTRAINT boom CHECK (kind = '-') NOT VALID",
    )
    app = make_app(
        tmp_path / "set", migrated_db, CHANNELS, role=role, agents=REPEATING_AGENTS
    )
    for client in client_for(app):
        script("c1").expect("create_payment", returns=action)
        response = client.post(
            "/v1/page/payment", json={"token": token(), "channel": "card"}
        )
        assert response.status_code == 500
        health = client.get("/health").text
    shown = written(caplog)
    assert "request.failed" in shown
    assert AttemptNotKeptError.__name__ in shown
    clean(shown + response.text + health)
    [line] = lines(caplog, "payment.attempt_not_kept")
    [call] = lines(caplog, "agent.call")
    assert line == {
        "connection": "c1",
        "payment": call["order"],
        "error_class": "IntegrityError",
    }


@pytest.mark.parametrize(
    "error",
    [PoolTimeoutError("no connection"), OSError("the network"), ConnectionResetError()],
    ids=lambda error: type(error).__name__,
)
def test_a_write_the_database_did_not_get_says_so(
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    """DM-410: the third step finds no connection, or loses it -- the order is
    at the agent, and the one line that says whose it is was missing. The page
    gets a 500 as before; the payment stays ``created`` for the
    reconciliation."""
    caplog.set_level(logging.INFO)
    app = make_app(tmp_path / "set", migrated_db, CHANNELS, agents=REPEATING_AGENTS)

    async def broken(*_: object, **__: object) -> None:
        raise error

    for client in client_for(app):
        script("c1").expect("create_payment", returns=FRAME)
        with monkeypatch.context() as patched:
            patched.setattr("app.payments.write_agent_order", broken)
            response = client.post(
                "/v1/page/payment", json={"token": token(), "channel": "card"}
            )
        assert response.status_code == 500
    [line] = lines(caplog, "payment.attempt_not_kept")
    [call] = lines(caplog, "agent.call")
    assert line == {
        "connection": "c1",
        "payment": call["order"],
        "error_class": type(error).__name__,
    }
    assert query_scalar(migrated_db, "SELECT status FROM payments") == "created"
    clean(written(caplog))


def test_a_page_that_goes_well_leaves_nothing_in_the_log(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The whole way at every level: the page has the address, twice, the log
    has its host."""
    caplog.set_level(logging.DEBUG)
    app = make_app(
        tmp_path / "set", migrated_db, CHANNELS, role="test", agents=REPEATING_AGENTS
    )

    def pay(client: TestClient) -> str:
        response = client.post(
            "/v1/page/payment", json={"token": token(), "channel": "card"}
        )
        return str(response.text)

    for client in client_for(app):
        script("c1").expect("create_payment", returns=FRAME)
        assert URL in pay(client)
        assert URL in pay(client)
    shown = written(caplog)
    assert HOST in shown
    clean(shown)


def test_the_pool_s_errors_hold_no_parameter(migrated_db: str) -> None:
    async def go() -> str:
        engine = make_pool(migrated_db)
        try:
            async with engine.connect() as conn:
                with pytest.raises(DBAPIError) as failed:
                    await conn.execute(
                        text("SELECT CAST(:v AS text) / 0"), {"v": SECRET}
                    )
                return str(failed.value)
        finally:
            await engine.dispose()

    shown = asyncio.run(go())
    assert "SELECT CAST" in shown
    assert SECRET not in shown
