"""The body of a request is bounded before it is read (DM-316).

The audit (2026-12-15, finding 3): velpay read a body of any size whole; 20
connections with a body of 1 MiB each slowed a neighbour's invoice from 8 ms
to over a second on the one worker. ``app.body_limit.BodyLimit`` holds
``MAX_BODY_BYTES`` (65 536) on every path: a ``Content-Length`` over it, or a
body that grows over it as it comes, is ``413 {"code": "too_large"}`` -- the
rest not received, the handler not called; within it the handler gets the
body whole, in one message.

Two layers: the middleware alone, over a recording application and a
``receive`` that counts what was taken from it -- "not read" is measured; and
the app itself on each of its paths -- nothing written, no call of the agent
(the strict fake), the counter of health still, no raw body in the log of the
test server.
"""

import asyncio
import json
import logging
import re
import socket
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from app.body_limit import BodyLimit, CloseOutside
from app.config import MAX_BODY_BYTES
from tests.conftest import client_for, query_scalar
from tests.test_feed import AUTH
from tests.test_invoice_page import CHANNELS, make_app, token

LIMIT = 65_536
"""The owner's number (2026-12-15), written out: ``MAX_BODY_BYTES``."""
CHUNK = 16_384
REFUSAL = b'{"code":"too_large"}'


def test_the_limit_is_the_owner_s() -> None:
    assert MAX_BODY_BYTES == LIMIT


# -- the middleware alone ------------------------------------------------------------


class World:
    """``BodyLimit`` over an application that records what it got, and a
    ``receive`` that gives ``body`` in chunks and counts the ones taken."""

    def __init__(
        self, body: bytes, length: int | None = None, chunk: int = CHUNK
    ) -> None:
        self.chunks = [body[i : i + chunk] for i in range(0, len(body), chunk)] or [b""]
        self.taken = 0
        self.got: list[Message] | None = None
        self.sent: list[Message] = []
        headers = [] if length is None else [(b"content-length", str(length).encode())]
        self.scope: Scope = {
            "type": "http",
            "method": "POST",
            "path": "/v1/page/invoice",
            "headers": headers,
        }
        self.at = datetime(2026, 12, 15, tzinfo=UTC)
        self.limit = BodyLimit(self.app, LIMIT, clock=lambda: self.at)

    async def receive(self) -> Message:
        index = self.taken
        self.taken += 1
        if index >= len(self.chunks):
            return {"type": "http.disconnect"}
        return {
            "type": "http.request",
            "body": self.chunks[index],
            "more_body": index < len(self.chunks) - 1,
        }

    async def app(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.got = [await receive()]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def _send(self, message: Message) -> None:
        self.sent.append(message)

    def run(self) -> int:
        asyncio.run(self.limit(self.scope, self.receive, self._send))
        return int(self.sent[0]["status"])


def test_a_body_one_byte_over_the_limit_is_413_and_not_read() -> None:
    """The test of the card: ``LIMIT`` + 1 bytes with no length -- 413 at
    the chunk that passes the limit: the handler is never called."""
    world = World(b"x" * (LIMIT + 1))
    assert world.run() == 413
    assert world.got is None
    assert world.sent[1]["body"] == REFUSAL


def test_a_content_length_over_the_limit_reads_nothing() -> None:
    world = World(b"x" * (LIMIT + 1), length=LIMIT + 1)
    assert world.run() == 413
    assert world.taken == 0
    assert world.got is None


def test_a_content_length_over_the_limit_with_a_short_body_reads_nothing() -> None:
    world = World(b"x", length=10 * LIMIT)
    assert world.run() == 413
    assert world.taken == 0


def test_a_stream_without_length_over_the_limit_is_413() -> None:
    """10 MiB in chunks of 16 KiB, no length: the fifth chunk passes the
    limit -- five taken of 640, the rest never received."""
    world = World(b"x" * (10 * 1024 * 1024))
    assert world.run() == 413
    assert world.taken == 5
    assert world.got is None


def test_a_body_of_exactly_the_limit_goes_its_way() -> None:
    world = World(b"x" * LIMIT, length=LIMIT)
    assert world.run() == 200
    assert world.got is not None


def test_the_handler_gets_the_whole_body_in_one_message() -> None:
    body = bytes(range(256)) * (LIMIT // 256)
    world = World(body, chunk=1000)
    assert world.run() == 200
    assert world.got == [{"type": "http.request", "body": body}]


def test_after_the_body_receive_is_the_server_s() -> None:
    """A client gone after its body: the handler sees it, as before."""
    world = World(b"{}")

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        world.got = [await receive(), await receive()]
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    world.limit.app = app
    assert world.run() == 200
    assert world.got == [
        {"type": "http.request", "body": b"{}"},
        {"type": "http.disconnect"},
    ]


def lines(caplog: pytest.LogCaptureFixture) -> list[object]:
    return [
        r.ctx  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "") == "request.too_large"
    ]


def test_the_line_of_refusals_is_one_a_minute_with_their_number(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Fork 4 of the gate: the first refusal at once; the next line not
    before 60 s, with the refusals since the last one, this one counted;
    nothing of the request in it."""
    world = World(b"x" * (LIMIT + 1), length=LIMIT + 1)
    start = world.at
    with caplog.at_level(logging.WARNING, logger="app.body_limit"):
        for second in (0, 1, 30):
            world.at = start + timedelta(seconds=second)
            world.sent = []
            world.run()
        assert len(lines(caplog)) == 1
        world.at = start + timedelta(seconds=60)
        world.sent = []
        world.run()
    assert lines(caplog) == [
        {"limit": LIMIT, "refused": 1},
        {"limit": LIMIT, "refused": 3},
    ]


# -- the app, its paths --------------------------------------------------------------


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


ROWS = (
    "SELECT (SELECT count(*) FROM invoices) || ',' || (SELECT count(*) FROM"
    " payments) || ',' || (SELECT count(*) FROM facts) || ',' || (SELECT"
    " count(*) FROM status_log)"
)

PATHS = {
    "the invoice": ("/v1/page/invoice", {}),
    "the payment": ("/v1/page/payment", {}),
    "the attempt": ("/v1/page/attempt", {}),
    "the callback": ("/v1/callback/c1", {}),
    "the acknowledgement": ("/v1/facts/ack", AUTH),
}


def big(size: int) -> bytes:
    """A body of the form a handler reads -- JSON -- of ``size`` bytes."""
    head = b'{"token":"'
    return head + b"x" * (size - len(head) - 2) + b'"}'


@pytest.mark.parametrize("path", list(PATHS))
def test_every_path_is_bounded(
    client: TestClient,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    path: str,
) -> None:
    """One byte over: 413 and its code, nothing written, the agent not
    called (the strict fake), no line of a call, the counter of health
    still, the body nowhere in the log of the test server."""
    route, headers = PATHS[path]
    before = query_scalar(migrated_db, ROWS)
    with caplog.at_level(logging.DEBUG):
        response = client.post(route, content=big(LIMIT + 1), headers=headers)
    assert response.status_code == 413
    assert response.content == REFUSAL
    assert response.headers["x-request-id"]
    assert query_scalar(migrated_db, ROWS) == before
    events = [getattr(r, "event", "") for r in caplog.records]
    assert "agent.call" not in events
    assert "connection.health" not in events
    assert not any("x" * 1000 in r.getMessage() for r in caplog.records)
    health = client.get("/health").json()["details"]["connections"]["c1"]
    assert health == {"state": "healthy", "failures": 0}


def test_a_stream_without_length_is_bounded_in_the_app(client: TestClient) -> None:
    def chunks() -> Iterator[bytes]:
        for _ in range(8):
            yield b"x" * CHUNK + b" "

    response = client.post("/v1/page/invoice", content=chunks())
    assert "content-length" not in {k.lower() for k in response.request.headers}
    assert response.status_code == 413


def test_a_body_of_exactly_the_limit_reaches_the_page(client: TestClient) -> None:
    """The pair: ``LIMIT`` bytes -- the handler reads it and answers by its
    own rule (a token not of the form), not by size."""
    response = client.post("/v1/page/invoice", content=big(LIMIT))
    assert response.status_code == 422
    assert response.json() == {"code": "bad_signature"}


def test_a_body_of_the_form_is_taken(client: TestClient) -> None:
    response = client.post("/v1/page/invoice", json={"token": token()})
    assert response.status_code == 200


def test_a_get_without_a_body_goes_its_way(client: TestClient) -> None:
    assert client.get("/health").status_code == 200


def test_health_holds_the_limit(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["details"]["max_body_bytes"] == LIMIT
    assert body["limits"] == {"max_upload_mb": 1}


def test_the_refusal_is_json_of_its_code() -> None:
    assert json.loads(REFUSAL) == {"code": "too_large"}


# -- one connection, one request from outside ----------------------------------------


def test_an_answer_outside_says_close_and_inside_does_not() -> None:
    """``CloseOutside`` by the proxy's sign (``app.feed.through_proxy``):
    ``Connection: close``, a handler's own ``Connection`` replaced; inside --
    the headers as the handler gave them."""
    for headers, closes in (
        ([(b"x-real-ip", b"203.0.113.7")], True),
        ([(b"x-forwarded-for", b"")], True),
        ([], False),
    ):
        world = World(b"{}")
        world.scope["headers"] = headers

        async def app(scope: Scope, receive: Receive, send: Send) -> None:
            await receive()
            start = {"type": "http.response.start", "status": 200}
            await send({**start, "headers": [(b"connection", b"keep-alive")]})
            await send({"type": "http.response.body", "body": b""})

        world.limit.app = CloseOutside(app)
        assert world.run() == 200
        given = world.sent[0]["headers"]
        if closes:
            assert given == [(b"connection", b"close")]
        else:
            assert given == [(b"connection", b"keep-alive")]


NEXT = b"GET /health HTTP/1.1\r\nHost: a\r\n\r\n"
"""A whole request, sent after the end of one that a ``Content-Length`` too
short declares (the stop of DM-316, case b)."""


KEEP_ALIVE_S = 30
"""How long the test server keeps an idle connection: far longer than
``CLOSE_WAIT_S``, so "not closed" is never an idle close come late (DM-340;
uvicorn's own default is 5 s)."""
CLOSE_WAIT_S = 3.0
"""How long ``talk`` waits for the next byte or the close: the bound of "not
closed". A close comes as an event, in milliseconds; only its absence is told
by this bound (DM-340)."""


@pytest.fixture(params=["httptools", "h11"])
def served(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[int]:
    """The app under uvicorn, as the image runs it (``httptools``) and with
    the other parser of uvicorn; its port. Its idle connections live
    ``KEEP_ALIVE_S`` (DM-340: the test's server alone)."""

    async def idle(self: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr("app.reconcile.Reconciler.run", idle)
    app = make_app(tmp_path / "set", migrated_db, CHANNELS)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=0,
            log_level="error",
            http=request.param,
            timeout_keep_alive=KEEP_ALIVE_S,
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield int(server.servers[0].sockets[0].getsockname()[1])
    server.should_exit = True
    thread.join(timeout=10)


def talk(port: int, data: bytes) -> tuple[list[bytes], bool]:
    """The statuses of the answers on one connection, and whether the server
    closed it.

    Changed by DM-340. The server closes by FIN or by RST: a server that
    closes with bytes of the request still unread in its socket -- the body
    of a refusal by ``Content-Length``, never received (DM-316) -- makes the
    kernel answer with RST (RFC 1122 4.2.2.13). The answer sent before it is
    read all the same; the next read is the reset. Both are the server's
    close, an event: ``talk`` reads until one of them. A reset while the
    request is still being written is the same close: what the server
    answered is read after it. Only the absence of a close is told by time:
    no byte and no close in ``CLOSE_WAIT_S`` -- not closed. A close before
    any answer leaves no status: the caller's expected statuses say red."""
    got = b""
    with socket.create_connection(("127.0.0.1", port)) as conn:
        conn.settimeout(CLOSE_WAIT_S)
        closed = False
        try:
            conn.sendall(data)
        except (BrokenPipeError, ConnectionResetError):
            closed = True  # closed while we wrote: its answer is read below
        try:
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    closed = True  # FIN
                    break
                got += chunk
        except ConnectionResetError:
            closed = True  # RST: closed with the request's bytes unread
        except TimeoutError:
            # No byte and no close in CLOSE_WAIT_S: the answer as it is, and
            # "closed" as found -- false unless the write was reset.
            return _statuses(got), closed
    return _statuses(got), closed


def _statuses(got: bytes) -> list[bytes]:
    return re.findall(rb"HTTP/1\.1 (\d{3})", got)


def short(extra: bytes) -> bytes:
    """``Content-Length`` 10, the 10 bytes, then a whole request."""
    return (
        b"POST /v1/page/invoice HTTP/1.1\r\nHost: a\r\n"
        + extra
        + b"Content-Type: application/json\r\nContent-Length: 10\r\n\r\n"
        + b'{"token":1'
        + NEXT
    )


@pytest.mark.parametrize(
    "proxy", [b"X-Real-IP: 203.0.113.7\r\n", b"X-Forwarded-For: 203.0.113.7\r\n"]
)
def test_a_tail_after_an_outside_request_is_never_a_request(
    served: int, proxy: bytes
) -> None:
    """Case b from outside: one answer (the page's own refusal of the token)
    and the connection closed -- the request after it is not taken."""
    assert talk(served, short(proxy)) == ([b"422"], True)


def test_an_outside_refusal_by_size_closes(served: int) -> None:
    """The refusal from outside: its 413 read, then the connection closed by
    the server -- by FIN, or by RST when the tail of the body was still
    unread in its socket (DM-340: both happen; the RST was taken for a
    failure of the test). A server that does not close: red, every time."""
    body = NEXT + b"x" * (LIMIT + 1 - len(NEXT))
    data = (
        b"POST /v1/page/invoice HTTP/1.1\r\nHost: a\r\nX-Real-IP: 203.0.113.7\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
    )
    assert talk(served, data) == ([b"413"], True)


def test_the_wall_of_the_feed_closes_as_a_path_that_does_not_exist(
    served: int,
) -> None:
    """The feed from outside is a path that does not exist (DM-270), to the
    header: both closed, both 404."""
    head = b"GET %s HTTP/1.1\r\nHost: a\r\nX-Real-IP: 203.0.113.7\r\n\r\n"
    assert talk(served, head % b"/v1/facts?limit=1&wait=0") == ([b"404"], True)
    assert talk(served, head % b"/v1/no-such-path") == ([b"404"], True)


def test_inside_requests_keep_their_connection(served: int) -> None:
    """The pair: no header of the proxy -- the product inside, two requests
    of the form one after the other, both answered, the connection kept."""
    data = (
        b"POST /v1/page/invoice HTTP/1.1\r\nHost: a\r\n"
        b"Content-Type: application/json\r\nContent-Length: 2\r\n\r\n{}" + NEXT
    )
    assert talk(served, data) == ([b"422", b"200"], False)
