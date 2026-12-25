"""How often the page may be asked from outside (DM-419, ``app.page_limit``).

By address -- 2400 requests at once and 40 more a second, before the body is
read, but for the callback; ``GET /`` leaves 240 for the windows opened. By
invoice -- 30 and one more in two seconds, the three ``POST`` of the page
together, after the signature and before the database. Over a bound -- 429,
``Retry-After``, and a text with a way out. A request with no ``X-Real-IP`` is
from inside and not counted. The clock of the bounds is the test's.
"""

import asyncio
import base64
import hashlib
import html
import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from starlette.types import Message, Receive, Scope, Send

from app.page_limit import (
    ADDRESS,
    Bucket,
    Buckets,
    PageLimit,
    PageLimits,
    Refused,
    Throttled,
    address_key,
)
from tests.conftest import BRAND_SET, TEST_ENV, client_for, query_scalar
from tests.fakes import script
from tests.test_attempt import ACTION
from tests.test_feed import AUTH
from tests.test_invoice_page import CHANNELS, make_app, token
from tests.test_page_view import PAGE_HEADERS

ONE = {"X-Real-IP": "203.0.113.7", "X-Forwarded-For": "203.0.113.7"}
OTHER = {"X-Real-IP": "203.0.113.8", "X-Forwarded-For": "203.0.113.8"}
REFUSAL = b'{"code":"too_many_requests"}'
PANEL = (
    "velpay refused more than 100 requests to the payment page within a minute:"
    " one address or one payment sends too many. If people say that the page does"
    " not open, report it to the velpay team."
)
OPEN = [
    ("GET", "/", None),
    ("GET", "/page.css", None),
    ("GET", "/brand/skin.css", None),
    ("GET", "/page.js", None),
    ("GET", "/logic.js", None),
    ("GET", "/v1/page/texts?lang=uk", None),
    ("POST", "/v1/page/invoice", "token"),
    ("GET", "/brand/logo.svg", None),
]
"""What a browser asks for to open the window (measured, Chrome)."""
CHOOSE = [
    ("POST", "/v1/page/payment", "token"),
    ("GET", "/v1/page/embedded/card", None),
    ("GET", "/page.css", None),
    ("GET", "/brand/skin.css", None),
    ("GET", "/v1/page/embedded.js", None),
    ("GET", "/logic.js", None),
    ("GET", "/v1/page/texts?lang=uk", None),
    ("POST", "/v1/page/attempt", "attempt"),
]


class Clock:
    at = 5000.0

    def monotonic(self) -> float:
        return self.at


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    made = Clock()
    monkeypatch.setattr(
        "app.page_limit.time", SimpleNamespace(monotonic=made.monotonic)
    )
    return made


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


def limits(client: TestClient) -> PageLimits:
    inner = client.app.app  # type: ignore[attr-defined]
    found = inner.state.page.limits
    assert isinstance(found, PageLimits)
    return found


def left(client: TestClient, count: int, address: str = "203.0.113.7") -> None:
    """The bucket of ``address`` with ``count`` requests left."""
    key = address_key(address)
    limits(client).addresses._left[key] = (float(count), 5000.0)


def invoice(client: TestClient, tok: str, given: dict[str, str]) -> Response:
    found: Response = client.post(
        "/v1/page/invoice", json={"token": tok}, headers=given
    )
    return found


# -- the bucket --------------------------------------------------------------------


def test_the_numbers_are_the_decided_ones(clock: Clock) -> None:
    made = PageLimits()
    assert [made.address("203.0.113.7", 0) for _ in range(2400)] == [0] * 2400
    assert made.address("203.0.113.7", 0) == 1
    clock.at += 1.0
    assert [made.address("203.0.113.7", 0) for _ in range(40)] == [0] * 40
    assert made.address("203.0.113.7", 0) == 1
    assert [made.invoices.take("k-1") for _ in range(30)] == [0] * 30
    assert made.invoices.take("k-1") == 2
    clock.at += 2.0
    assert [made.invoices.take("k-1") for _ in range(2)] == [0, 2]


def test_it_is_full_again_and_no_more_than_full(clock: Clock) -> None:
    made = Buckets(Bucket(size=3, per_s=0.5))
    assert [made.take("a") for _ in range(4)] == [0, 0, 0, 2]
    clock.at += 1.0
    assert made.take("a") == 1  # half a request is none
    clock.at += 1.0
    assert made.take("a") == 0
    clock.at += 1e6
    assert [made.take("a") for _ in range(4)] == [0, 0, 0, 2]


def test_the_reserve_is_left_and_the_wait_is_until_it_is_there_again() -> None:
    made = Buckets(Bucket(size=10, per_s=2))
    assert [made.take("a", reserve=8) for _ in range(4)] == [0, 0, 0, 1]
    assert [made.take("a") for _ in range(8)] == [0] * 7 + [1]
    assert made.take("a", reserve=8) == 4


def test_the_table_is_bounded_and_forgets_the_one_not_seen_the_longest() -> None:
    made = Buckets(Bucket(size=2, per_s=1))
    for number in range(10_000):
        made.take(f"k{number}")
    assert len(made) == 10_000
    assert made.take("k0") == 0  # seen again: k1 is the oldest now
    made.take("new")
    assert len(made) == 10_000
    assert made.take("k0") == 1  # remembered: its two are spent
    assert [made.take("k1"), made.take("k1")] == [0, 0]  # forgotten: full
    assert len(made) == 10_000


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        ("203.0.113.7", "203.0.113.7", True),
        ("203.0.113.7", "203.0.113.8", False),
        ("203.0.113.7", "::ffff:203.0.113.7", True),
        ("::ffff:203.0.113.7", "::ffff:203.0.113.8", False),
        ("2001:db8:1:200::1", "2001:db8:1:2ff:ffff::9", True),  # one /56
        ("2001:db8:1:200::1", "2001:db8:1:300::1", False),  # the next one
        ("2001:db8:1:200::1", "2001:DB8:1:200:0::1", True),
        ("", "not an address", True),
        ("", "203.0.113.7", False),
    ],
)
def test_whose_bucket_it_is(first: str, second: str, same: bool) -> None:
    assert (address_key(first) == address_key(second)) is same


# -- before the body, but for the callback --------------------------------------------


def test_over_the_bound_nothing_of_the_body_is_read() -> None:
    called: list[str] = []
    received: list[str] = []
    sent: list[Message] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        called.append(scope["path"])

    async def receive() -> Message:
        received.append("read")
        return {"type": "http.request", "body": b"x"}

    async def send(message: Message) -> None:
        sent.append(message)

    made = PageLimits()
    made.addresses._left["203.0.113.7"] = (0.0, 5000.0)
    app = PageLimit(inner, made, Refused(b"", {}, {}))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/page/invoice",
        "headers": [(b"x-real-ip", b"203.0.113.7")],
    }
    asyncio.run(app(scope, receive, send))
    assert (called, received) == ([], [])
    assert sent[0]["status"] == 429
    asyncio.run(app({**scope, "path": "/v1/callback/c1"}, receive, send))
    assert called == ["/v1/callback/c1"]


def test_a_large_body_over_the_bound_is_429_not_413(client: TestClient) -> None:
    left(client, 0)
    big = b"x" * 70_000
    response = client.post("/v1/page/invoice", content=big, headers=ONE)
    assert response.status_code == 429
    assert client.post("/v1/page/invoice", content=big).status_code == 413


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/page.css"),
        ("GET", "/page.js"),
        ("GET", "/logic.js"),
        ("GET", "/brand/skin.css"),
        ("GET", "/brand/logo.svg"),
        ("GET", "/v1/page/embedded.js"),
        ("GET", "/v1/page/texts"),
        ("POST", "/v1/page/invoice"),
        ("POST", "/v1/page/payment"),
        ("POST", "/v1/page/attempt"),
        ("GET", "/a/path/nobody/named"),
    ],
)
def test_every_path_goes_to_the_last_request_and_then_is_429(
    client: TestClient, method: str, path: str
) -> None:
    left(client, 1)
    assert client.request(method, path, headers=ONE).status_code != 429
    response = client.request(method, path, headers=ONE)
    assert (response.status_code, response.content) == (429, REFUSAL)
    assert response.headers["retry-after"] == "1"
    assert response.headers["connection"] == "close"
    if path != "/a/path/nobody/named":
        for name, value in PAGE_HEADERS.items():
            assert response.headers.get_list(name) == [value]
    assert client.request(method, path, headers=OTHER).status_code != 429
    assert client.request(method, path).status_code != 429  # from inside


def test_a_new_window_is_refused_first(client: TestClient, clock: Clock) -> None:
    """240 are left for the windows open: at 240 one more opens, below it none
    does, and everything else goes on."""
    left(client, 240)
    assert client.get("/", headers=ONE).status_code == 200
    response = client.get("/", headers=ONE)
    assert (response.status_code, response.headers["retry-after"]) == (429, "1")
    for _, path, _ in OPEN[1:6]:
        assert client.get(path, headers=ONE).status_code == 200
    assert client.get("/v1/page/embedded/card", headers=ONE).status_code == 200
    left(client, 0)
    assert client.get("/", headers=ONE).headers["retry-after"] == "6"
    clock.at += 5.9
    assert client.get("/", headers=ONE).status_code == 429
    clock.at += 0.1
    assert client.get("/", headers=ONE).status_code == 200


def test_from_inside_nothing_is_counted(client: TestClient) -> None:
    forwarded = {"X-Forwarded-For": "203.0.113.7"}  # not the sign of the bound
    for _ in range(40):
        assert invoice(client, token(), {}).status_code == 200
        assert client.get("/", headers=forwarded).status_code == 200
    assert client.get("/v1/facts?limit=1&wait=0", headers=AUTH).status_code == 200
    made = limits(client)
    assert (len(made.addresses), len(made.invoices)) == (0, 0)


def test_the_callback_goes_with_the_bucket_empty_and_spends_nothing(
    client: TestClient,
) -> None:
    left(client, 0)
    for _ in range(50):
        response = client.post("/v1/callback/c9", content=b"{}", headers=ONE)
        assert (response.status_code, response.content) == (503, b"")
    assert limits(client).addresses._left["203.0.113.7"] == (0.0, 5000.0)
    assert client.get("/page.css", headers=ONE).status_code == 429


def test_the_feed_from_outside_is_the_path_that_does_not_exist(
    client: TestClient,
) -> None:
    left(client, 0)
    response = client.get("/v1/facts?limit=1&wait=0", headers={**AUTH, **ONE})
    assert response.status_code == 404


# -- honest people -----------------------------------------------------------------


def walk(
    client: TestClient,
    steps: list[tuple[str, str, str | None]],
    given: dict[str, str],
    tok: str,
    attempt: str = "",
) -> list[Response]:
    bodies = {
        "token": {"token": tok},
        "attempt": {"attempt": attempt, "channel": "card"},
    }
    found = []
    for method, path, body in steps:
        what = None if body is None else dict(bodies[body])
        if path == "/v1/page/payment" and what is not None:
            what["channel"] = "card"
        found.append(client.request(method, path, json=what, headers=given))
    return found


def test_a_payment_from_end_to_end_is_sixteen_requests_all_taken(
    client: TestClient,
) -> None:
    """And the form loaded again three times: the same attempt."""
    assert len(OPEN) + len(CHOOSE) == 16
    opened = walk(client, OPEN, ONE, token())
    script("c1").expect("create_payment", returns=ACTION)
    [paid] = walk(client, CHOOSE[:1], ONE, token())
    key = paid.json()["action"]["params"]["attempt"]
    formed = walk(client, CHOOSE[1:] * 4, ONE, token(), key)
    assert {each.status_code for each in [*opened, paid, *formed]} == {200}
    kept, _ = limits(client).addresses._left["203.0.113.7"]
    assert kept == 2400 - 16 - 21


def test_a_hundred_people_of_one_address_pay_within_a_minute(clock: Clock) -> None:
    """Each the 16 requests and one reload of the tab, 8 more, spread over the
    minute as they come: none refused. Then without a pause: refused."""
    made = PageLimits()
    refused = 0
    for wave in range(24):
        for _ in range(100):
            opens = wave in (0, 16)
            refused += made.address("203.0.113.7", 240 if opens else 0) > 0
        clock.at += 60 / 24
    assert refused == 0
    assert sum(made.address("203.0.113.7", 0) > 0 for _ in range(5000)) > 2500


# -- by invoice ----------------------------------------------------------------------


def test_the_three_posts_of_an_invoice_are_one_count_from_any_address(
    client: TestClient, clock: Clock, migrated_db: str
) -> None:
    script("c1").expect("create_payment", returns=ACTION)
    [paid] = walk(client, CHOOSE[:1], ONE, token())
    key = paid.json()["action"]["params"]["attempt"]
    for number in range(29):
        given = {"X-Real-IP": f"198.51.100.{number}"}
        step = (OPEN[6:7], CHOOSE[:1], CHOOSE[7:])[number % 3]
        assert walk(client, step, given, token(), key)[0].status_code == 200
    before = query_scalar(migrated_db, "SELECT count(*) FROM payments")
    for step in (OPEN[6:7], CHOOSE[:1], CHOOSE[7:]):
        [response] = walk(client, step, OTHER, token(), key)
        assert (response.status_code, response.content) == (429, REFUSAL)
        assert response.headers["retry-after"] == "2"
        for name, value in PAGE_HEADERS.items():
            assert response.headers.get_list(name) == [value]
        assert walk(client, step, {}, token(), key)[0].status_code == 200  # inside
    assert query_scalar(migrated_db, "SELECT count(*) FROM payments") == before == 1
    assert invoice(client, token(key="k-2"), OTHER).status_code == 200
    clock.at += 2.0
    assert walk(client, CHOOSE[:1], OTHER, token())[0].json() == paid.json()


@pytest.mark.parametrize("path", ["invoice", "payment", "attempt"])
def test_over_the_bound_the_database_is_not_asked(tmp_path: Path, path: str) -> None:
    """The database is not there at all: 429, not an error of it; the pair --
    within the bound the same request needs it."""
    from app.attempt import attempt_key

    nowhere = "postgresql+asyncpg://velpay:none@127.0.0.1:1/none"
    app = make_app(tmp_path / "set", nowhere, CHANNELS)
    secret = TEST_ENV["VELPAY_INVOICE_KEY"].encode()
    signed = attempt_key("00000000-0000-4000-8000-000000000001", "uk", "k-9", secret)
    body = {
        "invoice": {"token": token(key="k-9")},
        "payment": {"token": token(key="k-9"), "channel": "card"},
        "attempt": {"attempt": signed, "channel": "card"},
    }[path]
    with TestClient(app, raise_server_exceptions=False) as client:
        send = f"/v1/page/{path}"
        assert client.post(send, json=body, headers=ONE).status_code == 500
        limits(client).invoices._left["k-9"] = (0.0, 5000.0)
        assert client.post(send, json=body, headers=ONE).status_code == 429


def test_only_a_signature_that_holds_spends_the_count(client: TestClient) -> None:
    """Else anybody would close a neighbour's invoice; a term gone needs no
    database, so it is not counted either."""
    good = token(key="k-1")
    forged = [good[:-4] + "AAAA", good.split(".")[0], "", 7]
    for path, name in (
        ("invoice", "token"),
        ("payment", "token"),
        ("attempt", "attempt"),
    ):
        for bad in forged:
            body = {name: bad} if path == "invoice" else {name: bad, "channel": "card"}
            response = client.post(f"/v1/page/{path}", json=body, headers=ONE)
            assert response.json() == {"code": "bad_signature"}
    old = token(iat=1, exp=2)
    assert invoice(client, old, ONE).json() == {"code": "expired"}
    assert len(limits(client).invoices) == 0
    kept, _ = limits(client).addresses._left["203.0.113.7"]
    assert kept == 2400 - 13  # of the address each is counted


# -- the document of a refusal ---------------------------------------------------------


@pytest.mark.parametrize("path", ["/", "/v1/page/embedded/card"])
def test_a_document_is_refused_by_a_document_that_asks_for_nothing(
    client: TestClient, path: str
) -> None:
    left(client, 0)
    response = client.get(path, headers=ONE)
    assert response.status_code == 429
    assert int(response.headers["retry-after"]) >= 1
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    for name, value in PAGE_HEADERS.items():
        assert response.headers.get_list(name) == [value]
    isolated = response.headers.get("document-isolation-policy")
    assert isolated == ("isolate-and-credentialless" if path == "/" else None)

    body = response.text
    assert "__VELPAY_" not in body
    assert not re.search(r"\b(?:src|href)=", body)
    [script_text] = re.findall(r"<script>(.*?)</script>", body, re.S)
    [style] = re.findall(r"<style>(.*?)</style>", body, re.S)
    source = {
        name: "'sha256-"
        + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()
        + "'"
        for name, text in (("script", script_text), ("style", style))
    }
    assert response.headers["content-security-policy"] == (
        f"default-src 'none'; script-src {source['script']};"
        f" style-src {source['style']}; frame-ancestors https://instance.test;"
        " form-action 'none'; base-uri 'none'; require-trusted-types-for 'script'"
    )
    assert style.startswith(":root{--velpay-primary:")
    assert "Something went wrong. Please try again later.</p>" in body
    assert '<button id="close" type="button" hidden>Close</button>' in body
    assert '<meta name="velpay-product-origin" content="https://instance.test">' in body
    [given] = re.findall(r'<meta name="velpay-texts" content="([^"]*)">', body)
    texts = json.loads(html.unescape(given))
    assert set(texts) == {"uk", "pt-br"}
    for lang, found in texts.items():
        brand = json.loads((BRAND_SET / "texts" / f"{lang}.json").read_text())
        assert found == {"failure": brand["failure"], "close": brand["close"]}


# -- what is seen ----------------------------------------------------------------------


@pytest.fixture
def heard(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO, logger="app.page_limit")
    return caplog


def lines(caplog: pytest.LogCaptureFixture) -> list[tuple[str, object]]:
    return [
        (r.levelname, getattr(r, "ctx", None))
        for r in caplog.records
        if getattr(r, "event", "") == "page.throttled"
    ]


def test_a_line_at_once_and_then_once_a_minute_with_the_numbers(
    clock: Clock, heard: pytest.LogCaptureFixture
) -> None:
    made = Throttled()
    made.add("address", "a")
    first = ("WARNING", {"address": 1, "invoice": 0, "keys": 1})
    assert lines(heard) == [first]
    for by, key in (("address", "a"), ("address", "b"), ("invoice", "a")):
        made.add(by, key)  # type: ignore[arg-type]
    clock.at += 59.9
    made.add("invoice", "a")
    assert lines(heard) == [first]
    clock.at += 0.1
    made.add("address", "a")
    second = ("WARNING", {"address": 3, "invoice": 2, "keys": 3})
    assert lines(heard) == [first, second]
    clock.at += 60.0
    made.add("invoice", "c")
    assert lines(heard)[2:] == [("WARNING", {"address": 0, "invoice": 1, "keys": 1})]


def test_the_panel_hears_of_the_hundred_and_first_within_a_minute(clock: Clock) -> None:
    made = Throttled()
    for _ in range(100):
        made.add("address", "a")
    assert not made.over()
    clock.at += 59.9
    made.add("invoice", "b")
    assert made.over()
    clock.at += 3599.9
    assert made.over()
    clock.at += 0.1
    assert not made.over()


def test_a_hundred_and_one_in_a_whole_minute_are_not_heard(clock: Clock) -> None:
    made = Throttled()
    for _ in range(3):
        for _ in range(4):
            for _ in range(25):
                made.add("address", "a")
            clock.at += 15.0  # the hundred and first is 60 s after the first
    assert not made.over()


def test_a_flood_is_a_line_and_a_warning_with_no_address(
    client: TestClient, heard: pytest.LogCaptureFixture
) -> None:
    left(client, 0)
    assert client.get("/health").json().get("warnings", []) == []
    for _ in range(101):
        assert client.get("/page.css", headers=ONE).status_code == 429
    assert lines(heard) == [("WARNING", {"address": 1, "invoice": 0, "keys": 1})]
    health = client.get("/health").json()
    assert (health["status"], health["warnings"]) == ("ok", [PANEL])
    assert client.get("/ready").status_code == 200
    written = " ".join(
        f"{r.getMessage()} {getattr(r, 'ctx', '')}"
        for r in heard.records
        if r.name.startswith("app")
    )
    assert "203.0" not in written


def test_a_flood_of_one_invoice_is_a_line_with_no_key(
    client: TestClient, heard: pytest.LogCaptureFixture
) -> None:
    limits(client).invoices._left["topup-1"] = (0.0, 5000.0)
    assert invoice(client, token(key="topup-1"), ONE).status_code == 429
    assert lines(heard) == [("WARNING", {"address": 0, "invoice": 1, "keys": 1})]
    [record] = [r for r in heard.records if r.name == "app.page_limit"]
    assert record.getMessage() == (
        "requests to the page refused: 0 by address, 1 by invoice, of 1 keys"
    )


def test_a_new_process_begins_with_nothing_counted(client: TestClient) -> None:
    """Two containers of an update count apart, a restart forgets."""
    left(client, 0)
    assert client.get("/page.css", headers=ONE).status_code == 429
    assert len(PageLimits().addresses) == 0
    assert PageLimits().addresses is not limits(client).addresses
    assert Bucket(size=2400, per_s=40) == ADDRESS
