"""The payment page itself: its files, its texts and the Brand (DM-261).

The page is velpay's own, at the root of its domain (``VELPAY_PUBLIC_URL``,
contract for products 1.6, 3.1): plain HTML, CSS and two ES modules in
``app/page_static/`` -- no framework, no build, nothing of a third party.
Every route is named here, with its own type; nothing serves the directory
as a whole.

* ``GET /`` -- ``index.html`` with the policy of its content (``policy``)
  and two ``meta`` the page reads instead of an inline script: the origin of
  the product's frontend (``VELPAY_PRODUCT_ORIGIN``, the only one it signals
  to) and the hosts of the agents of the available connections (the only
  ones an action may lead to); and the neutral text of a failure
  (``NEUTRAL["failure"]`` of ``app.brand``, set in at the start), shown when
  the texts never came or ``page.js`` never ran -- by ``page.css`` after a
  delay, by ``page.js`` at once on a failure; ``page.js`` hides it when the
  texts came (DM-277: the page is never blank);
* ``GET /page.css``, ``/logic.js``, ``/page.js`` -- the files;
* ``GET /v1/page/texts?lang=<tag>`` -- ``{"lang", "texts", "logo"}``: the
  texts of the language the server chose (``app.brand``, contract 8.2) and
  whether the Brand has a logo; nothing else is asked -- the token never
  leaves the fragment but in the body of a POST;
* ``GET /brand/skin.css`` -- the Brand's skin, or the neutral one, as the
  custom properties of ``page.css``;
* ``GET /brand/logo.svg`` -- the Brand's logo, under a policy of its own
  (``default-src 'none'``): shown by ``<img>``, where an SVG runs no script
  -- a second wall behind the check of ``app.brand``; 404 with no logo.

Every route of the page (``PAGE_PATHS``, and ``/v1/page/*`` --
``app.page``, ``app.payments``) answers with ``Referrer-Policy:
no-referrer``, ``X-Content-Type-Options: nosniff`` and ``Cache-Control:
no-store`` (``PageHeaders``).

The policy of the page: nothing but its own code, styles, images and calls
(``'self'``); frames only of the hosts of the agents (``frame-src``; none --
``'none'``); framed only by the product's origin (``frame-ancestors``,
contract 3.4: framing elsewhere is the browser's refusal); no form, no
``<base>``, Trusted Types required -- the page writes no HTML, only text.
"""

import html
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.agents.boundary import Connections
from app.brand import NEUTRAL, Brand

STATIC: Final = Path(__file__).parent / "page_static"

FILES: Final = {
    "/page.css": ("page.css", "text/css; charset=utf-8"),
    "/logic.js": ("logic.js", "text/javascript; charset=utf-8"),
    "/page.js": ("page.js", "text/javascript; charset=utf-8"),
}

PAGE_PATHS: Final = frozenset({"/", *FILES, "/brand/skin.css", "/brand/logo.svg"})
PAGE_API: Final = "/v1/page/"

HEADERS: Final = (
    (b"referrer-policy", b"no-referrer"),
    (b"x-content-type-options", b"nosniff"),
    (b"cache-control", b"no-store"),
)

LOGO_POLICY: Final = "default-src 'none'; style-src 'unsafe-inline'"

LANG: Final = re.compile(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,4}")
"""The form of ``lang`` the texts take; anything else is the neutral
language, as a tag the Brand does not have."""

ORIGIN_MARK: Final = "__VELPAY_PRODUCT_ORIGIN__"
HOSTS_MARK: Final = "__VELPAY_AGENT_HOSTS__"
FAILURE_MARK: Final = "__VELPAY_FAILURE__"

router = APIRouter()


@dataclass(frozen=True)
class PageView:
    """What the page's routes read, set on ``app.state.page_view``."""

    brand: Brand
    product_origin: str
    connections: Connections
    index: str
    files: Mapping[str, bytes]


def read_page() -> tuple[str, dict[str, bytes]]:
    """``index.html`` with its two marks of a request and the page's files,
    read once at the start: a file missing stops the start, not a request.
    The mark of the failure's text is set in here, once: the neutral text is
    the same for every request."""
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    for mark in (ORIGIN_MARK, HOSTS_MARK, FAILURE_MARK):
        if index.count(mark) != 1:
            raise RuntimeError(f"index.html holds {mark} not once")
    index = index.replace(FAILURE_MARK, html.escape(NEUTRAL["failure"], quote=True))
    files = {path: (STATIC / name).read_bytes() for path, (name, _) in FILES.items()}
    return index, files


def origin(product_origin: str) -> str:
    """``VELPAY_PRODUCT_ORIGIN`` as an origin: no ``/`` at its end."""
    return product_origin.removesuffix("/")


def policy(product_origin: str, hosts: Collection[str]) -> str:
    """The policy of the page's content (``Content-Security-Policy``)."""
    frames = " ".join(f"https://{host}" for host in sorted(hosts)) or "'none'"
    return "; ".join(
        (
            "default-src 'none'",
            "script-src 'self'",
            "style-src 'self'",
            "img-src 'self'",
            "connect-src 'self'",
            f"frame-src {frames}",
            f"frame-ancestors {origin(product_origin)}",
            "form-action 'none'",
            "base-uri 'none'",
            "require-trusted-types-for 'script'",
        )
    )


@router.get("/")
async def page(request: Request) -> Response:
    view: PageView = request.app.state.page_view
    hosts = view.connections.hosts()
    body = view.index.replace(
        ORIGIN_MARK, html.escape(origin(view.product_origin), quote=True)
    ).replace(HOSTS_MARK, html.escape(" ".join(sorted(hosts)), quote=True))
    return Response(
        body,
        media_type="text/html; charset=utf-8",
        headers={"Content-Security-Policy": policy(view.product_origin, hosts)},
    )


def _file(request: Request, path: str) -> Response:
    view: PageView = request.app.state.page_view
    return Response(view.files[path], media_type=FILES[path][1])


@router.get("/page.css")
async def page_css(request: Request) -> Response:
    return _file(request, "/page.css")


@router.get("/logic.js")
async def logic_js(request: Request) -> Response:
    return _file(request, "/logic.js")


@router.get("/page.js")
async def page_js(request: Request) -> Response:
    return _file(request, "/page.js")


@router.get("/v1/page/texts")
async def page_texts(request: Request) -> JSONResponse:
    view: PageView = request.app.state.page_view
    asked = request.query_params.get("lang", "")
    # a lang of another form is no tag of the Brand: the neutral language
    lang, texts = view.brand.choose(asked if LANG.fullmatch(asked) else "")
    return JSONResponse(
        {"lang": lang, "texts": dict(texts), "logo": view.brand.logo is not None}
    )


@router.get("/brand/skin.css")
async def skin_css(request: Request) -> Response:
    view: PageView = request.app.state.page_view
    return Response(view.brand.skin.css(), media_type="text/css; charset=utf-8")


@router.get("/brand/logo.svg")
async def logo_svg(request: Request) -> Response:
    view: PageView = request.app.state.page_view
    if view.brand.logo is None:
        return Response(status_code=404)
    return Response(
        view.brand.logo,
        media_type="image/svg+xml",
        headers={"Content-Security-Policy": LOGO_POLICY},
    )


class PageHeaders:
    """The headers of every route of the page (``PAGE_PATHS``,
    ``/v1/page/*``), added to whatever the route answers -- a refusal and an
    error too."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] != "http" or not (
            path in PAGE_PATHS or path.startswith(PAGE_API)
        ):
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                given = [
                    (name, value)
                    for name, value in message.get("headers", [])
                    if name.lower() not in {header for header, _ in HEADERS}
                ]
                message = {**message, "headers": [*given, *HEADERS]}
            await send(message)

        await self.app(scope, receive, with_headers)
