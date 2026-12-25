"""Every route of the app is named, and kept inside or open (DM-270).

Three lists, each written out: the feed and the profile -- closed from
outside by velpay itself (``app.feed.Inside``); the page and the agent's
callback -- open through the domain ``pay``; ``/health`` and ``/ready`` --
closed from outside by the machine (primer v0.1.21: a route to a
dependency's ``app`` answers 404 itself on its ``health`` and ``ready``).
A route in none of them is red: a new route of the feed without the wall, or
a page of FastAPI's own come back, is seen here. ``/openapi.json``, ``/docs``
and ``/redoc`` are not there at all -- the schema would name the feed.

The routes are read from the app as FastAPI holds them, its included routers
too; a kind of route this walk does not know is red rather than skipped.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.routing import BaseRoute, Route
from starlette.types import ASGIApp

from app.main import create_app
from tests.conftest import TEST_ENV, client_for, make_settings
from tests.test_feed_inside import NOT_FOUND, THROUGH
from tests.test_invoice_page import CHANNELS, make_app

CLOSED: Final = {"/v1/facts", "/v1/facts/ack", "/v1/profile"}
OPEN: Final = {
    "/",
    "/page.css",
    "/logic.js",
    "/page.js",
    "/brand/skin.css",
    "/brand/logo.svg",
    "/v1/page/embedded.js",
    "/v1/page/embedded/{channel}",
    "/v1/page/texts",
    "/v1/page/invoice",
    "/v1/page/payment",
    "/v1/page/attempt",
    "/v1/callback/{connection}",
}
MACHINE: Final = {"/health", "/ready"}
FASTAPI_OWN: Final = ("/openapi.json", "/docs", "/redoc", "/docs/oauth2-redirect")

UNREACHABLE = "postgresql+asyncpg://velpay:none@127.0.0.1:1/none"
"""The routes are read, nothing is asked of the database."""


def _walk(routes: list[BaseRoute], prefix: str) -> Iterator[tuple[str, frozenset[str]]]:
    for route in routes:
        if isinstance(route, Route):  # an APIRoute is one too
            yield prefix + route.path, frozenset(route.methods or ())
            continue
        included = getattr(route, "original_router", None)
        context = getattr(route, "include_context", None)
        if included is None or context is None:
            pytest.fail(f"a route of a kind the walk does not know: {route!r}")
        yield from _walk(included.routes, prefix + context.prefix)


def routes(app: ASGIApp) -> dict[str, frozenset[str]]:
    """Every path of the app and its methods."""
    inner = getattr(app, "app", None)
    assert isinstance(inner, FastAPI)
    found: dict[str, frozenset[str]] = {}
    for path, methods in _walk(inner.routes, ""):
        found[path] = found.get(path, frozenset()) | methods
    return found


@pytest.fixture
def app() -> ASGIApp:
    return create_app(make_settings(TEST_ENV), UNREACHABLE)


def test_every_route_is_in_one_named_list(app: ASGIApp) -> None:
    found = routes(app)
    assert set(found) == CLOSED | OPEN | MACHINE
    assert not CLOSED & OPEN and not CLOSED & MACHINE and not OPEN & MACHINE


def test_the_walk_reads_routes_as_they_are(app: ASGIApp) -> None:
    """The walk is no test of its own fixture: it sees the methods too."""
    found = routes(app)
    assert found["/v1/facts"] == {"GET"}
    assert found["/v1/facts/ack"] == {"POST"}
    assert found["/v1/callback/{connection}"] == {"POST"}


def test_no_page_of_fastapi_s_own(app: ASGIApp) -> None:
    inner = app.app  # type: ignore[attr-defined]
    assert isinstance(inner, FastAPI)
    assert (inner.openapi_url, inner.docs_url, inner.redoc_url) == (None, None, None)
    assert not set(FASTAPI_OWN) & set(routes(app))


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


@pytest.mark.parametrize("path", FASTAPI_OWN)
@pytest.mark.parametrize("headers", [{}, THROUGH["both"]], ids=["inside", "outside"])
def test_fastapi_s_own_pages_are_paths_that_do_not_exist(
    client: TestClient, path: str, headers: dict[str, str]
) -> None:
    response = client.get(path, headers=headers)
    assert response.status_code == 404
    assert response.content == NOT_FOUND


def _concrete(path: str) -> str:
    """A connection the configuration does not have: the core answers the
    callback itself (not taken), the strict fake agent is not called."""
    return path.replace("{connection}", "c9")


@pytest.mark.parametrize("path", sorted(CLOSED))
def test_each_closed_route_is_closed_from_outside_on_every_method(
    client: TestClient, path: str
) -> None:
    for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        response = client.request(method, path, headers=THROUGH["both"])
        assert (response.status_code, response.content) == (404, NOT_FOUND), method


@pytest.mark.parametrize("path", sorted(OPEN))
def test_each_open_route_answers_from_outside_as_inside(
    client: TestClient, path: str, app: ASGIApp
) -> None:
    """The pair: through the proxy the page and the callback answer as they
    do inside -- the wall is not theirs."""
    found = routes(app)
    method = sorted(found[path])[0]
    target = _concrete(path)
    inside = client.request(method, target, follow_redirects=False)
    outside = client.request(
        method, target, headers=THROUGH["both"], follow_redirects=False
    )
    assert outside.status_code == inside.status_code != 404
    assert outside.content != NOT_FOUND
