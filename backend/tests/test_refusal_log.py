"""The line of a refusal, ``request.refused`` (DM-424, ``app.refusal_log``).

Every kind of refusal of the page and of the feed: a line with the id of the
request, where and why; of a flood thirty lines of a kind and then one a minute;
nothing of a query, a body, a token or an address. What has a line of its own
has no second one.
"""

import json
import logging
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient

from app.agents.interface import CallbackRefused
from app.refusal_log import RefusalLog, shown
from app.state import refused
from primer_report.logs import REQUEST_ID
from tests.conftest import client_for
from tests.fakes import script
from tests.test_attempt import app_of, begin, end
from tests.test_attempt_reuse import Clock as Moment
from tests.test_feed import AUTH
from tests.test_invoice_page import CHANNELS, make_app, token

OUTSIDE = {"X-Real-IP": "203.0.113.7", "X-Forwarded-For": "203.0.113.7"}
INVOICE, PAYMENT, ATTEMPT = (f"/v1/page/{n}" for n in ("invoice", "payment", "attempt"))
POSTS = (INVOICE, PAYMENT, ATTEMPT)
FEED = "/v1/facts?limit=1&wait=0"
CODES = (
    "bad_signature",
    "expired",
    "already_paid",
    "too_many_attempts",
    "attempt_open",
    "bad_invoice",
    "key_conflict",
    "bad_currency",
    "no_method",
    "declined",
    "cancelled",
    "attempt_expired",
    "agent_unavailable",
)
"""Every code of the page (contract 6)."""


class Clock:
    at = 6000.0

    def monotonic(self) -> float:
        return self.at


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    made = Clock()
    instead = SimpleNamespace(monotonic=made.monotonic)
    monkeypatch.setattr("app.page_limit.time", instead)
    return made


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


class Heard(logging.Handler):
    """The lines, each with the id of the request it was written in."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[tuple[str, object, object]] = []
        self.text = ""

    def emit(self, record: logging.LogRecord) -> None:
        ctx = record.__dict__.get("ctx")
        self.text += f"{record.getMessage()} {ctx}\n"
        if record.__dict__.get("event") == "request.refused":
            self.lines.append((record.levelname, REQUEST_ID.get(), ctx))

    @property
    def ctx(self) -> list[object]:
        return [ctx for _, _, ctx in self.lines]


@pytest.fixture
def heard() -> Iterator[Heard]:
    made = Heard()
    logger = logging.getLogger("app")
    level = logger.level
    logger.addHandler(made)
    logger.setLevel(logging.INFO)
    yield made
    logger.removeHandler(made)
    logger.setLevel(level)


def line(
    method: str, path: str, status: int, code: str, **more: object
) -> dict[str, object]:
    return {"method": method, "path": path, "status": status, "code": code, **more}


# -- one of each kind ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "route", "status", "code"),
    [
        ("GET", "/v1/page/nothing", "/v1/page/nothing", 404, "not_found"),
        ("GET", "/robots.txt", "/robots.txt", 404, "not_found"),
        ("POST", "/", "/", 405, "bad_method"),
        ("PUT", "/page.js", "/page.js", 405, "bad_method"),
        ("GET", INVOICE, INVOICE, 405, "bad_method"),
        (
            "POST",
            "/v1/page/embedded/card",
            "/v1/page/embedded/{channel}",
            405,
            "bad_method",
        ),
        ("GET", "/v1/callback/c1", "/v1/callback/{connection}", 405, "bad_method"),
    ],
)
def test_a_path_or_a_method_nobody_serves(
    client: TestClient,
    heard: Heard,
    method: str,
    path: str,
    route: str,
    status: int,
    code: str,
) -> None:
    response = client.request(method, path, headers=OUTSIDE)
    assert response.status_code == status
    ident = response.headers["x-request-id"]
    assert heard.lines == [("INFO", ident, line(method, route, status, code))]


def test_no_logo_is_a_refusal_of_a_known_path(
    tmp_path: Path, migrated_db: str, heard: Heard
) -> None:
    from tests.test_page_view import brand_app

    for client in client_for(brand_app(tmp_path / "set", migrated_db, None)):
        assert client.get("/brand/logo.svg").status_code == 404
    assert heard.ctx == [line("GET", "/brand/logo.svg", 404, "not_found")]


@pytest.mark.parametrize("path", POSTS[:2])
def test_the_refusals_of_an_invoice(
    client: TestClient, heard: Heard, path: str
) -> None:
    """The invoice and the attempt check it alike; of each its own code, and
    the id the answer carries."""
    taken = client.post(INVOICE, json={"token": token()})
    assert taken.status_code == 200
    given = [
        ("bad_signature", "x.y"),
        ("bad_invoice", token(amount=0)),
        ("expired", token(iat=1, exp=2)),
        ("key_conflict", token(amount=60_000)),
        ("bad_currency", token(key="k-2", currency="USD")),
        ("no_method", token(key="k-3", amount=1)),
    ]
    ids = []
    for code, tok in given:
        body = {"token": tok, "channel": "qr"}
        response = client.post(
            path, json=body if path == PAYMENT else {"token": tok}, headers=OUTSIDE
        )
        assert (response.status_code, response.json()) == (422, {"code": code})
        ids.append(response.headers["x-request-id"])
    assert heard.lines == [
        ("INFO", ident, line("POST", path, 422, code))
        for ident, (code, _) in zip(ids, given, strict=True)
    ]
    assert len(set(ids)) == len(ids)


@pytest.mark.parametrize("path", POSTS)
def test_a_body_not_of_the_form(client: TestClient, heard: Heard, path: str) -> None:
    for body in (b"{", b"[]", b"", b"\xff"):
        assert client.post(path, content=body).status_code == 422
    assert heard.ctx == [line("POST", path, 422, "bad_signature")] * 4


def test_the_refusals_of_an_attempt(
    tmp_path: Path, migrated_db: str, heard: Heard
) -> None:
    for client in app_of(tmp_path / "set", migrated_db, Moment()):
        ident, key = begin(client)
        assert isinstance(ident, uuid.UUID)
        end(client, ident, "declined")
        body = {"attempt": key, "channel": "card"}
        assert client.post(ATTEMPT, json=body).json() == {"code": "declined"}
        ident, key = begin(client)
        end(client, ident, "approved")
        body = {"attempt": key, "channel": "card"}
        assert client.post(ATTEMPT, json=body).json() == {"code": "already_paid"}
    assert heard.ctx == [
        line("POST", ATTEMPT, 422, "declined"),
        line("POST", ATTEMPT, 422, "already_paid"),
    ]
    assert key not in heard.text


def test_the_refusals_of_the_feed_are_warnings(
    client: TestClient, heard: Heard
) -> None:
    """The product asks it, not a person: every one of them."""
    ids = [
        client.request(method, path, **given).headers["x-request-id"]
        for method, path, given in (
            ("GET", FEED, {}),
            ("GET", "/v1/profile", {"headers": {"Authorization": "Bearer other"}}),
            ("GET", "/v1/facts", {"headers": AUTH}),
            ("POST", "/v1/facts/ack", {"headers": AUTH, "json": {"up_to": 999}}),
            ("POST", "/v1/facts/ack", {"headers": AUTH, "json": {"up_to": "x"}}),
            ("DELETE", "/v1/profile", {"headers": AUTH}),
            ("GET", "/v1/profile/below", {"headers": AUTH}),
        )
    ]
    found = [
        line("GET", "/v1/facts", 401, "bad_key"),
        line("GET", "/v1/profile", 401, "bad_key"),
        line("GET", "/v1/facts", 422, "bad_request"),
        line("POST", "/v1/facts/ack", 409, "not_issued"),
        line("POST", "/v1/facts/ack", 422, "bad_request"),
        line("DELETE", "/v1/profile", 405, "bad_method"),
        line("GET", "/v1/profile/below", 404, "not_found"),
    ]
    assert heard.lines == [
        ("WARNING", ident, ctx) for ident, ctx in zip(ids, found, strict=True)
    ]


# -- every code, a flood, and what is left out: the middleware alone -----------------


def bare() -> TestClient:
    """``RefusalLog`` over routes that answer what they are told."""
    app = FastAPI()

    async def answer(request: Request) -> Response:
        told = request.query_params
        if "code" in told:
            return refused(told["code"])
        body = told.get("body")
        status = int(told["status"])
        return (
            Response(status_code=status)
            if body is None
            else JSONResponse(json.loads(body), status_code=status)
        )

    for path in (*POSTS, "/v1/callback/{connection}"):
        app.add_api_route(path, answer, methods=["POST"])
    app.add_middleware(RefusalLog)
    return TestClient(app)


@pytest.mark.parametrize("path", POSTS)
def test_every_code_of_the_page_is_a_kind(heard: Heard, path: str) -> None:
    """A flood of one hides no other, on the same path."""
    client = bare()
    for _ in range(40):
        client.post(f"{path}?code={CODES[0]}")
    for code in CODES[1:]:
        assert client.post(f"{path}?code={code}").status_code == 422
    assert heard.ctx[:30] == [line("POST", path, 422, CODES[0])] * 30
    assert heard.ctx[30:] == [line("POST", path, 422, code) for code in CODES[1:]]


def test_a_flood_is_thirty_lines_and_then_one_a_minute(
    clock: Clock, heard: Heard
) -> None:
    client = bare()
    said = line("POST", INVOICE, 422, "expired")

    def flood(count: int) -> None:
        for _ in range(count):
            client.post(f"{INVOICE}?code=expired")

    flood(100)
    assert heard.ctx == [said] * 30
    clock.at += 59.0
    flood(1)
    assert len(heard.ctx) == 30
    clock.at += 1.0
    flood(5)
    assert heard.ctx[30:] == [{**said, "skipped": 71}]
    client.post(f"{PAYMENT}?code=expired")  # another route, another kind
    assert heard.ctx[31:] == [line("POST", PAYMENT, 422, "expired")]
    clock.at += 60.0
    flood(1)
    clock.at += 60.0
    flood(1)
    assert heard.ctx[32:] == [{**said, "skipped": 4}, said]


def test_a_thousand_paths_nobody_serves_are_one_kind(
    clock: Clock, heard: Heard
) -> None:
    """The sender chooses the path; the kind and its memory are velpay's."""
    client = bare()
    for number in range(1000):
        assert client.get(f"/{number}").status_code == 404
    assert heard.ctx == [
        line("GET", f"/{number}", 404, "not_found") for number in range(30)
    ]


def test_one_code_of_two_statuses_is_two_kinds(heard: Heard) -> None:
    client = bare()
    for status, times in ((422, 40), (409, 1)):
        for _ in range(times):
            client.post(f'{INVOICE}?status={status}&body={{"code": "x"}}')
    assert heard.ctx[29:] == [
        line("POST", INVOICE, 422, "x"),
        line("POST", INVOICE, 409, "x"),
    ]


def test_an_answer_that_is_no_refusal_has_no_line(heard: Heard) -> None:
    client = bare()
    for status in (200, 204, 307, 399, 500, 503):
        client.post(f"{INVOICE}?status={status}", follow_redirects=False)
    assert heard.lines == []
    for status in (400, 499):
        client.post(f"{INVOICE}?status={status}")
    assert [c["status"] for c in heard.ctx] == [400, 499]  # type: ignore[index]


@pytest.mark.parametrize(
    "body", ['["code"]', '{"code": 7}', '{"other": "x"}', '"code"', None]
)
def test_a_body_with_no_code_gives_the_cause_of_the_status(
    heard: Heard, body: str | None
) -> None:
    given = "" if body is None else f"&body={body}"
    bare().post(f"{INVOICE}?status=409{given}")
    assert heard.ctx == [line("POST", INVOICE, 409, "not_issued")]


# -- a line of its own already -------------------------------------------------------


def test_what_has_its_own_line_has_no_second(client: TestClient, heard: Heard) -> None:
    from tests.test_page_limit import limits

    assert client.get(FEED, headers={**AUTH, **OUTSIDE}).status_code == 404
    big = client.post(INVOICE, content=b"x" * 70_000)
    assert big.status_code == 413
    limits(client).invoices._left["k-1"] = (0.0, 1e12)
    over = client.post(INVOICE, json={"token": token()}, headers=OUTSIDE)
    assert over.status_code == 429
    limits(client).addresses._left["203.0.113.7"] = (0.0, 1e12)
    assert client.get("/page.js", headers=OUTSIDE).status_code == 429
    script("c1").expect("parse_callback", returns=CallbackRefused(reason="form"))
    assert client.post("/v1/callback/c1", content=b"{}").status_code == 503
    assert heard.lines == []


def test_an_agent_s_reply_of_4xx_has_no_second_line(heard: Heard) -> None:
    client = bare()
    assert client.post("/v1/callback/c1?status=400").status_code == 400
    assert heard.lines == []


# -- nothing of the sender's ---------------------------------------------------------


def test_the_path_is_shown_escaped_with_no_token_and_not_whole() -> None:
    signed = token().encode()
    assert shown(b"/v1/page/%0a%E2%80%AEx") == "/v1/page/%0a%E2%80%AEx"
    assert shown(b"/v1/page/" + signed) == "/v1/page/***"
    assert shown(b"/" + signed + b"/x") == "/***/x"
    assert shown(b"/" + b"a" * 64) == "/" + "a" * 64
    assert shown(b"/" + b"a" * 65) == "/***"
    assert shown(b"/ab" * 100) == "/ab" * 66 + "/a"
    assert shown(b"/" + b"a" * 5000) == "/***"
    # hidden before the cut: 49 signs of the token would be left of it
    assert shown(b"/a" * 75 + b"/" + signed) == "/a" * 75 + "/***"


def test_no_query_no_token_no_body_no_address(client: TestClient, heard: Heard) -> None:
    signed = token(iat=1, exp=2)
    client.get(f"/v1/page/nothing?token={signed}", headers=OUTSIDE)
    client.get(f"/v1/page/{signed}", headers=OUTSIDE)
    client.get("/v1/page/%0anext", headers=OUTSIDE)
    client.post(f"{INVOICE}?x=y", json={"token": signed}, headers=OUTSIDE)
    client.get("/v1/facts?limit=0&wait=0", headers=AUTH)
    assert heard.ctx == [
        line("GET", "/v1/page/nothing", 404, "not_found"),
        line("GET", "/v1/page/***", 404, "not_found"),
        line("GET", "/v1/page/%0anext", 404, "not_found"),
        line("POST", INVOICE, 422, "expired"),
        line("GET", "/v1/facts", 422, "bad_request"),
    ]
    payload, signature = signed.split(".")
    for hidden in (payload[:40], signature, "203.0", AUTH["Authorization"][7:], "?"):
        assert hidden not in heard.text
