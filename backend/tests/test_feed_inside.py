"""The feed and the profile answer inside only (DM-270, contract 4.1).

A request that came through the machine's proxy carries ``X-Real-IP`` and
``X-Forwarded-For`` -- nginx of the machine sets both on every location it
proxies (primer v0.1.21, ``pridem/stacks/routes.py``, ``_proxied``); the
product asks ``VELPAY_URL`` past nginx and sends neither. To ``/v1/facts``,
``/v1/facts/ack``, ``/v1/profile`` and below them such a request is answered
exactly as a path that does not exist -- before the router, the key and
readiness. Every expected value is written out or is the app's own answer to
a path it does not have.
"""

import logging
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from app.main import create_app
from tests.conftest import TEST_ENV, client_for, make_settings
from tests.test_feed import AUTH, PAID, feed, read, write

NOT_FOUND = b'{"detail":"Not Found"}'
WRONG = {"Authorization": "Bearer not-the-key"}

THROUGH = {
    "both": {"X-Real-IP": "203.0.113.7", "X-Forwarded-For": "203.0.113.7"},
    "X-Real-IP alone": {"X-Real-IP": "203.0.113.7"},
    "X-Forwarded-For alone": {"X-Forwarded-For": "203.0.113.7"},
    "X-Real-IP empty": {"X-Real-IP": ""},
    "X-Forwarded-For empty": {"X-Forwarded-For": ""},
}
"""What the machine's proxy leaves on a request, and its edges: one header
of the two, an empty value."""

FEED = [
    ("GET", "/v1/facts?limit=1&wait=0", None),
    ("POST", "/v1/facts/ack", b'{"up_to": 0}'),
    ("GET", "/v1/profile", None),
]
"""Each request of the feed and the profile, as the product makes it."""

AROUND = [
    ("GET", "/v1/facts/ack"),  # 405 with Allow: POST inside
    ("POST", "/v1/facts"),  # 405 with Allow: GET inside
    ("DELETE", "/v1/profile"),  # 405 with Allow: GET inside
    ("GET", "/v1/facts/"),  # 307 to /v1/facts inside
    ("GET", "/v1/profile/"),  # 307 to /v1/profile inside
    ("GET", "/v1/facts/x"),
    ("HEAD", "/v1/profile"),
]
"""What the router itself would answer inside before any dependency -- the
answers that would say the path is there."""


@pytest.fixture
def client(migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(create_app(make_settings(TEST_ENV), migrated_db))


def same(response: Response, nothing: Response) -> None:
    """``response`` is the app's answer to a path it does not have."""
    assert response.status_code == nothing.status_code == 404
    assert response.content == nothing.content == NOT_FOUND
    left = {k: v for k, v in response.headers.items() if k != "x-request-id"}
    right = {k: v for k, v in nothing.headers.items() if k != "x-request-id"}
    assert (
        left
        == right
        == {
            "content-length": "22",
            "content-type": "application/json",
            "connection": "close",  # DM-316: one connection, one request from outside
        }
    )
    assert "x-request-id" in response.headers


@pytest.mark.parametrize("headers", THROUGH.values(), ids=THROUGH.keys())
@pytest.mark.parametrize(("method", "path", "body"), FEED)
@pytest.mark.parametrize("key", [AUTH, WRONG, {}], ids=["the key", "another", "none"])
def test_from_outside_the_feed_is_a_path_that_does_not_exist(
    client: TestClient,
    headers: dict[str, str],
    method: str,
    path: str,
    body: bytes | None,
    key: dict[str, str],
) -> None:
    """With the key, another or none: the same answer -- the key is not read."""
    response = client.request(method, path, content=body, headers={**headers, **key})
    same(response, client.get("/v1/no-such-path", headers=headers))


@pytest.mark.parametrize(("method", "path", "body"), FEED)
def test_inside_the_feed_answers_as_before(
    client: TestClient, method: str, path: str, body: bytes | None
) -> None:
    """The pair: no header of the proxy -- the key opens it."""
    response = client.request(method, path, content=body, headers=AUTH)
    assert response.status_code == 200
    assert response.content != NOT_FOUND


@pytest.mark.parametrize(("method", "path"), AROUND)
def test_from_outside_the_router_says_nothing_either(
    client: TestClient, method: str, path: str
) -> None:
    """No 405 with ``Allow``, no 307 to the path without ``/``."""
    headers = {**THROUGH["both"], **AUTH}
    response = client.request(method, path, headers=headers, follow_redirects=False)
    nothing = client.request(
        method, "/v1/no-such-path", headers=headers, follow_redirects=False
    )
    if method == "HEAD":
        assert response.status_code == nothing.status_code == 404
        left = {k: v for k, v in response.headers.items() if k != "x-request-id"}
        right = {k: v for k, v in nothing.headers.items() if k != "x-request-id"}
        assert left == right
    else:
        same(response, nothing)


@pytest.mark.parametrize(("method", "path"), AROUND[:5])
def test_inside_the_router_answers_those_as_before(
    client: TestClient, method: str, path: str
) -> None:
    """The pair of the one above: inside, what it hides is there."""
    response = client.request(method, path, headers=AUTH, follow_redirects=False)
    assert response.status_code in (405, 307)


@pytest.mark.parametrize("path", ["/v1/factsx", "/v1/profiles", "/v1/fact"])
def test_a_path_that_only_begins_alike_is_not_the_feed(
    client: TestClient, path: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The router's own 404; the wall did not answer it."""
    caplog.set_level(logging.WARNING)
    response = client.get(path, headers=THROUGH["both"])
    assert response.status_code == 404
    assert not [
        r for r in caplog.records if getattr(r, "event", None) == "feed.outside"
    ]


@pytest.mark.parametrize("state", ["client_not_migrated", "client_db_down"])
def test_from_outside_a_velpay_not_ready_is_404_not_503(
    request: pytest.FixtureRequest, state: str
) -> None:
    """The wall comes before readiness: a 503 would say the path is there."""
    client: TestClient = request.getfixturevalue(state)
    for method, path, body in FEED:
        response = client.request(
            method, path, content=body, headers={**THROUGH["both"], **AUTH}
        )
        assert response.status_code == 404
        assert response.content == NOT_FOUND
        inside = client.request(method, path, content=body, headers=AUTH)
        assert inside.status_code == 503


def test_the_key_is_never_compared_from_outside(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``hmac.compare_digest`` of the feed is not reached at all."""
    called: list[object] = []

    def spy(*args: object) -> bool:
        called.append(args)
        return False

    monkeypatch.setattr("app.feed.hmac.compare_digest", spy)
    for method, path, body in FEED:
        client.request(method, path, content=body, headers={**THROUGH["both"], **AUTH})
    assert called == []
    client.get("/v1/profile", headers=AUTH)
    assert len(called) == 1  # the pair: inside, the key is compared


def test_an_acknowledgement_from_outside_moves_nothing(
    client: TestClient, migrated_db: str
) -> None:
    """Twin REPEAT: twice from outside -- two 404, the bound stays; inside
    the fact is still unacknowledged."""
    write(migrated_db, PAID)
    found = read(client)
    assert isinstance(found, dict)
    last = found["facts"][-1]["seq"]
    before = feed(migrated_db)
    for _ in range(2):
        response = client.post(
            "/v1/facts/ack",
            json={"up_to": last},
            headers={**THROUGH["both"], **AUTH},
        )
        assert response.status_code == 404
    assert feed(migrated_db) == before
    again = read(client)
    assert isinstance(again, dict)
    assert again["facts"][-1]["seq"] == last


def test_a_forged_host_through_the_proxy_is_still_outside(client: TestClient) -> None:
    """``Host`` and ``X-Forwarded-Host`` are the client's to say; the proxy's
    two headers are not."""
    response = client.get(
        "/v1/profile",
        headers={
            **THROUGH["both"],
            **AUTH,
            "Host": "velpay-app:8000",
            "X-Forwarded-Host": "velpay-app:8000",
        },
    )
    assert response.status_code == 404
    assert response.content == NOT_FOUND


def test_from_outside_it_is_logged_with_the_method_and_the_path_alone(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    client.post(
        "/v1/facts/ack",
        content=b'{"up_to": 0}',
        headers={**THROUGH["both"], **AUTH},
    )
    found = [r for r in caplog.records if getattr(r, "event", None) == "feed.outside"]
    assert len(found) == 1
    assert found[0].levelno == logging.WARNING
    assert found[0].ctx == {  # type: ignore[attr-defined]
        "method": "POST",
        "path": "/v1/facts/ack",
        "refused": 1,
    }
    text = caplog.text
    assert TEST_ENV["VELPAY_API_KEY"] not in text
    assert "203.0.113.7" not in text
