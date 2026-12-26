"""The log does not grow by a line of each request (DM-421, ``app.log_limit``).

The bounds alone, with the clock in the test's hand; the lines of the feed
through the app; and a flood on every kind of path against the image's server
command with its own ``logging.json``, where the lines of its output are
counted.
"""

import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.log_limit import LogLimit, Repeats
from tests.conftest import BACKEND, TEST_ENV, execute
from tests.failing import FAILING_FACTORY, FAILING_MESSAGE, FAILING_PATH
from tests.test_feed import AUTH, client
from tests.test_feed_inside import THROUGH

__all__ = ["client"]  # the app with a channel, its feed read

INVALID = "Invalid HTTP request received."
UPGRADE = "Unsupported upgrade request."
FEED = "/v1/facts?limit=1&wait=0"


class Clock:
    at = 6000.0

    def monotonic(self) -> float:
        return self.at


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    made = Clock()
    instead = SimpleNamespace(monotonic=made.monotonic)
    monkeypatch.setattr("app.log_limit.time", instead)
    monkeypatch.setattr("app.page_limit.time", instead)
    return made


# -- the bounds ----------------------------------------------------------------------


def test_a_kind_is_said_at_once_and_then_once_a_minute(clock: Clock) -> None:
    made = Repeats()
    assert made.due("a") == 1
    clock.at += 59.9
    assert [made.due("a"), made.due("a")] == [None, None]
    assert made.due("b") == 1
    clock.at += 0.1
    assert [made.due("a"), made.due("a")] == [3, None]
    clock.at += 3600.0
    assert made.due("a") == 2


def record(
    msg: str = "GET / failed",
    event: str | None = "request.failed",
    error: BaseException | None = None,
    name: str = "primer_report.logs",
) -> logging.LogRecord:
    info = None if error is None else (type(error), error, None)
    extra = None if event is None else {"event": event}
    return logging.getLogger(name).makeRecord(
        name, logging.ERROR, __file__, 1, msg, (), info, extra=extra
    )


def ctx(found: logging.LogRecord) -> object:
    return found.__dict__.get("ctx")


def test_thirty_failures_have_their_lines_then_one_a_minute(clock: Clock) -> None:
    made = LogLimit()
    first = [record(error=OSError()) for _ in range(30)]
    assert [made.filter(each) for each in first] == [True] * 30
    assert [ctx(each) for each in first] == [None] * 30
    assert [made.filter(record(error=OSError())) for _ in range(9)] == [False] * 9
    clock.at += 59.0
    assert not made.filter(record(error=OSError()))
    clock.at += 1.0
    after = record(error=OSError())
    assert made.filter(after)
    assert ctx(after) == {"skipped": 10}
    assert not made.filter(record(error=OSError()))
    clock.at += 120.0
    for skipped in ({"skipped": 1}, None):
        after = record(error=OSError())
        assert made.filter(after)
        assert ctx(after) == skipped


def test_a_failure_of_another_class_is_not_hidden(clock: Clock) -> None:
    made = LogLimit()
    for _ in range(50):
        made.filter(record(error=OSError()))
    other = record(error=RuntimeError())
    assert made.filter(other)
    assert ctx(other) is None
    assert not made.filter(record(error=OSError()))


@pytest.mark.parametrize("message", [INVALID, UPGRADE])
def test_a_request_not_of_http_is_a_line_a_minute(clock: Clock, message: str) -> None:
    made = LogLimit()
    first = record(message, None, name="uvicorn.error")
    assert made.filter(first)
    assert ctx(first) == {"requests": 1}
    for _ in range(50):
        assert not made.filter(record(message, None, name="uvicorn.error"))
    clock.at += 60.0
    after = record(message, None, name="uvicorn.error")
    assert made.filter(after)
    assert ctx(after) == {"requests": 51}


def test_any_other_line_of_the_server_passes_each_time(clock: Clock) -> None:
    made = LogLimit()
    for message in ("Exception in ASGI application\n", "Shutting down"):
        for _ in range(50):
            found = record(message, None, error=OSError(), name="uvicorn.error")
            assert made.filter(found)
            assert ctx(found) is None


# -- the feed ------------------------------------------------------------------------


def said(caplog: pytest.LogCaptureFixture, event: str) -> list[tuple[str, object]]:
    return [
        (each.levelname, ctx(each))
        for each in caplog.records
        if getattr(each, "event", "") == event
    ]


def test_the_feed_from_outside_is_one_line_whatever_the_path(
    client: TestClient, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    def ask(path: str) -> None:
        response = client.get(path, headers=THROUGH["both"])
        assert (response.status_code, response.json()) == (404, {"detail": "Not Found"})

    ask("/v1/profile")
    for number in range(50):
        ask(f"/v1/facts/{number}")
    clock.at += 60.0
    ask("/v1/facts/last")
    assert said(caplog, "feed.outside") == [
        ("WARNING", {"method": "GET", "path": "/v1/profile", "refused": 1}),
        ("WARNING", {"method": "GET", "path": "/v1/facts/last", "refused": 51}),
    ]


@pytest.mark.parametrize(
    ("state", "cause"),
    [
        ("client_not_migrated", "ProgrammingError"),
        ("client_db_down", "ConnectionRefusedError"),
    ],
)
def test_a_velpay_not_ready_says_why_once_a_minute(
    request: pytest.FixtureRequest,
    state: str,
    cause: str,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client: TestClient = request.getfixturevalue(state)

    def ask(path: str) -> None:
        response = client.get(path, headers=AUTH)
        assert (response.status_code, response.content) == (503, b"")

    for _ in range(5):
        ask(FEED)
        ask("/v1/profile")
    clock.at += 60.0
    ask(FEED)
    assert said(caplog, "feed.not_ready") == [
        ("WARNING", {"error": cause, "refused": 1}),
        ("WARNING", {"error": cause, "refused": 10}),
    ]


def test_a_database_that_fails_within_a_request_is_said_once_a_minute(
    client: TestClient,
    migrated_db: str,
    clock: Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """And another cause in the same minute has its own line."""
    execute(migrated_db, "ALTER TABLE facts RENAME TO facts_gone")
    for _ in range(5):
        assert client.get(FEED, headers=AUTH).status_code == 503
    clock.at += 60.0
    assert client.get(FEED, headers=AUTH).status_code == 503
    execute(migrated_db, "UPDATE alembic_version SET version_num = 'older'")
    assert client.get(FEED, headers=AUTH).status_code == 503
    assert said(caplog, "feed.db_error") == [
        ("ERROR", {"error": "ProgrammingError", "refused": 1}),
        ("ERROR", {"error": "ProgrammingError", "refused": 5}),
    ]
    assert said(caplog, "feed.not_ready") == [
        ("WARNING", {"error": "revision", "refused": 1})
    ]


def test_the_feed_ready_says_nothing(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    assert client.get(FEED, headers=AUTH).status_code == 200
    for event in ("feed.not_ready", "feed.db_error", "feed.outside"):
        assert said(caplog, event) == []


# -- the server ----------------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


class Server:
    """The image's command over velpay with a route that fails; ``lines`` --
    what it wrote, read once it stopped; to a file, for the tracebacks of a flood
    fill a pipe nobody reads and hold the server."""

    def __init__(self, url: str) -> None:
        self.port = free_port()
        self.output = tempfile.TemporaryFile("w+", encoding="utf-8")  # noqa: SIM115
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
        env.update(TEST_ENV, DATABASE_URL=url, VELPAY_CONNECTION_SECRETS="{}")
        command = f"uvicorn --factory {FAILING_FACTORY} --host 127.0.0.1"
        command += f" --port {self.port} --workers 1 --log-config logging.json"
        self.process = subprocess.Popen(
            [sys.executable, "-m", *command.split(), "--no-proxy-headers"],
            cwd=BACKEND,
            env=env,
            stdout=self.output,
            stderr=subprocess.STDOUT,
        )
        self.lines: list[dict[str, object]] = []

    def __enter__(self) -> "Server":
        deadline = time.monotonic() + 20
        while True:
            try:
                httpx.get(f"http://127.0.0.1:{self.port}/ready", timeout=2)
                return self
            except httpx.TransportError:
                if time.monotonic() > deadline or self.process.poll() is not None:
                    self.process.kill()
                    raise
                time.sleep(0.1)

    def __exit__(self, *_: object) -> None:
        self.process.terminate()
        self.process.wait(timeout=20)
        self.output.seek(0)
        self.lines = [json.loads(line) for line in self.output]
        self.output.close()

    def flood(
        self, count: int, status: int, method: str, path: str, **kw: object
    ) -> list[str]:
        """``count`` requests, each answered ``status``: the ids of the answers."""
        with httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=10) as http:
            found = [http.request(method, path, **kw) for _ in range(count)]  # type: ignore[arg-type]
        assert {each.status_code for each in found} == {status}
        return [each.headers["x-request-id"] for each in found]

    def raw(self, data: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            sock.sendall(data)
            return sock.recv(65536).split(b"\r\n")[0]

    def written(self) -> Counter[object]:
        return Counter(each["event"] for each in self.lines)


BACKGROUND = {
    "alembic.runtime.plugins",
    "app.started",
    "uvicorn.error",
    "feed.listening",
    "feed.listener_down",
    "health.check_failed",
}


def test_a_flood_on_every_path_is_a_line_of_each_kind(migrated_db: str) -> None:
    """Every path of the entry: 40 requests each, hundreds in all.

    Changed by DM-424: a refusal of the page and of the feed is a line of its
    own, thirty of a kind -- here three kinds."""
    outside = {"X-Real-IP": "203.0.113.7"}
    with Server(migrated_db) as server:
        assert httpx.get(f"http://127.0.0.1:{server.port}/ready").status_code == 200
        for path in ("/", "/page.js", "/v1/page/texts?lang=en"):
            server.flood(40, 200, "GET", path, headers=outside)
        server.flood(40, 404, "GET", "/v1/page/nothing", headers=outside)
        bad = {"token": "x.y"}
        server.flood(40, 422, "POST", "/v1/page/invoice", json=bad, headers=outside)
        server.flood(40, 413, "POST", "/v1/page/invoice", content=b"x" * 70_000)
        server.flood(40, 503, "POST", "/v1/callback/nobody", content=b"{}")
        server.flood(40, 404, "GET", FEED, headers={**outside, **AUTH})
        server.flood(40, 200, "GET", FEED, headers=AUTH)
        server.flood(40, 401, "GET", FEED)
        for path in ("/health", "/ready"):
            server.flood(40, 200, "GET", path)
        for _ in range(40):
            for data in (
                b"GET /\xff HTTP/1.1\r\nHost: x\r\n\r\n",
                b"FOO / HTTP/1.1\r\nHost: x\r\n\r\n",
                b"GET / HTTP/1.1\r\nHost: x\r\nX-A: a\x01b\r\n\r\n",
            ):
                assert server.raw(data) == b"HTTP/1.1 400 Bad Request"
    said = {k: v for k, v in server.written().items() if k not in BACKGROUND}
    assert said == {
        "request.refused": 3 * 30,
        "request.too_large": 1,
        "agent.call": 1,
        "callback.received": 1,
        "feed.outside": 1,
    }
    [invalid] = [each for each in server.lines if each["msg"] == INVALID]
    assert (invalid["level"], invalid["ctx"]) == ("warning", {"requests": 1})
    others = [each["msg"] for each in server.lines if each["event"] == "uvicorn.error"]
    assert "Application startup complete." in others
    assert "Application shutdown complete." in others


def test_a_flood_over_the_page_s_bound_is_one_line(migrated_db: str) -> None:
    outside = {"X-Real-IP": "203.0.113.7"}
    with (
        Server(migrated_db) as server,
        httpx.Client(base_url=f"http://127.0.0.1:{server.port}") as http,
    ):
        many = [http.get("/page.js", headers=outside) for _ in range(6000)]
    assert {each.status_code for each in many} == {200, 429}
    said = {k: v for k, v in server.written().items() if k not in BACKGROUND}
    assert said == {"page.throttled": 1}


def test_a_failure_alone_is_found_by_its_id_and_a_flood_is_bounded(
    unreachable_url: str,
) -> None:
    """The first thirty each with its id and its traceback; of the rest no
    line; the feed of a velpay not ready is there with why."""
    with Server(unreachable_url) as server:
        ids = server.flood(30, 500, "GET", FAILING_PATH)
        server.flood(170, 500, "GET", FAILING_PATH)
        server.flood(40, 503, "GET", FEED, headers=AUTH)
    failed = [each for each in server.lines if each["event"] == "request.failed"]
    assert [each["request_id"] for each in failed] == ids
    for each in failed:
        assert f"RuntimeError: {FAILING_MESSAGE}" in str(each["msg"])
        assert each["level"] == "error"
        assert "ctx" not in each
    [ready] = [each for each in server.lines if each["event"] == "feed.not_ready"]
    assert ready["ctx"] == {"error": "ConnectionRefusedError", "refused": 1}
    assert ready["request_id"] is not None
    assert server.written()["uvicorn.access"] == 0


def test_the_migrations_write_their_lines_by_the_same_file(clean_db: str) -> None:
    """``alembic upgrade head`` of the image reads ``logging.json`` too."""
    env = {**os.environ, **TEST_ENV, "DATABASE_URL": clean_db}
    done = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    found = [json.loads(line) for line in done.stdout.splitlines()]
    steps = [each for each in found if each["event"] == "alembic.runtime.migration"]
    assert [each for each in steps if "Running upgrade" in each["msg"]]
