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
  delay, by ``page.js`` at once on a failure; ``page.js`` hides it as it
  starts (DM-277: the page is never blank; DM-281: never a failure on a page
  that loads slowly); a neutral name of its button, the way out of a failure
  and of a refusal (DM-419); isolated from its neighbours (``ISOLATION``,
  DM-417); over the bound of the address's requests -- ``refused.html``, as
  for the document below (``read_refused``, ``app.page_limit``);
* ``GET /page.css``, ``/logic.js``, ``/page.js``, ``/v1/page/embedded.js`` --
  the files;
* ``GET /v1/page/embedded/<channel>`` -- ``embedded.html``, the document of
  the form an agent has the page put up itself (DM-372), under a policy with
  that agent's sources (``embedded_policy``). A browser takes the policy of a
  document once, with it, and the page learns the way to pay only after the
  person chose: so the form has a document of its own, the page gives it its
  place in the same window, and ``GET /`` holds no source of such an agent.
  What the document needs to call the agent's script by is in its ``meta``,
  and the product's origin, the only one it signals to; the key and the
  session it asks for itself, by the key of the attempt in its address
  (``app.attempt``, DM-411). The way out of a dead end is its button; for the
  one when the texts never came the document holds a neutral name
  (``NEUTRAL["close"]``), set in as the text of the failure is. A channel
  with no such form -- the same document with no agent in it: it shows a
  failure, never a blank page;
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
``'none'``); framed by the product's origin and the instance's extra ones
(``frame-ancestors``, ``ancestors``, ``app.frame_ancestors``; contract 3.4:
framing elsewhere is the browser's refusal) -- the extra ones are in no
``meta``, for no signal goes to them; no form, no ``<base>``, Trusted
Types required -- the page writes no HTML, only text.
"""

import base64
import hashlib
import html
import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.agents.boundary import Connections
from app.agents.interface import EmbeddedForm
from app.brand import NEUTRAL, Brand
from app.invoices import LANG, LANG_MAX
from app.page_limit import Refused

STATIC: Final = Path(__file__).parent / "page_static"

FILES: Final = {
    "/page.css": ("page.css", "text/css; charset=utf-8"),
    "/logic.js": ("logic.js", "text/javascript; charset=utf-8"),
    "/page.js": ("page.js", "text/javascript; charset=utf-8"),
    "/v1/page/embedded.js": ("embedded.js", "text/javascript; charset=utf-8"),
}

PAGE_PATHS: Final = frozenset({"/", *FILES, "/brand/skin.css", "/brand/logo.svg"})
PAGE_API: Final = "/v1/page/"

HEADERS: Final = (
    (b"referrer-policy", b"no-referrer"),
    (b"x-content-type-options", b"nosniff"),
    (b"cache-control", b"no-store"),
)

ISOLATION: Final = "isolate-and-credentialless"
"""``Document-Isolation-Policy`` of ``GET /`` alone (DM-417): the document with
the invoice's token in its address is reached by no document of velpay's
origin without the header -- by no ``embedded.html``, where the agent's script
runs. Nothing else of it changes: its origin, its signals, the agent's page in
its frame.

KNOWN CEILING -- the header is not in every browser.
1. Mechanics: two windows of payment in one tab of the product are frames of
   one origin, and where the browser does not know the header -- Safari, on iOS
   too, Firefox, the WebView of Android -- the agent's script in
   ``embedded.html`` of one reads the token of the other: its address, the
   browser's timings and history, a ``fetch`` of its own put in. A token only
   begins an attempt; it takes no money. With the header too, two
   ``embedded.html`` see each other: the key of the attempt and the text of the
   form, never a token (``app.attempt``).
2. Status: acknowledged by design (owner, 2026-12-25).
3. Task: none -- contract 3.1 (v0.23) has the product keep at most one window
   of payment in a tab; a window in another tab is out of the script's reach.
4. Trigger: a product that has to show two windows of payment in one tab.
5. Agreed fix: ``embedded.html`` on an origin of its own -- a domain and a
   route of the machine, contract 1.2 and 1.6.
6. Rejected: ``sandbox`` with no origin for ``embedded.html`` -- velpay's own
   script is not loaded there, and the frames of the agent inside lose their
   origin and storage; the token taken off the address of ``GET /`` -- the
   timings keep it, and ``fetch`` is still replaced.
"""

LOGO_POLICY: Final = "default-src 'none'; style-src 'unsafe-inline'"

ORIGIN_MARK: Final = "__VELPAY_PRODUCT_ORIGIN__"
HOSTS_MARK: Final = "__VELPAY_AGENT_HOSTS__"
FAILURE_MARK: Final = "__VELPAY_FAILURE__"
CLOSE_MARK: Final = "__VELPAY_CLOSE__"
CHANNEL_MARK: Final = "__VELPAY_CHANNEL__"
FORM_MARKS: Final = {
    "__VELPAY_SCRIPT__": "script",
    "__VELPAY_START__": "start",
    "__VELPAY_CREATE__": "create",
    "__VELPAY_OPTION__": "option",
}
"""The marks of ``embedded.html`` and the names of ``EmbeddedForm``."""
SCRIPTS_MARK: Final = "__VELPAY_SCRIPTS__"
STYLE_MARK: Final = "__VELPAY_STYLE__"
TEXTS_MARK: Final = "__VELPAY_TEXTS__"
REFUSED_MARK: Final = "__VELPAY_REFUSED__"

router = APIRouter()


@dataclass(frozen=True)
class PageView:
    """What the page's routes read, set on ``app.state.page_view``."""

    brand: Brand
    product_origin: str
    extra_ancestors: tuple[str, ...]
    """The origins the page may be framed in beside the product's
    (``app.frame_ancestors``): of the policies alone."""
    connections: Connections
    index: str
    files: Mapping[str, bytes]
    document: str
    forms: Mapping[str, EmbeddedForm]
    """The embedded form of each channel of the profile that has one."""


def _document(name: str, marks: Collection[str], own: Mapping[str, str]) -> str:
    """A document with its marks of a request, read once at the start; the
    marks of ``own`` -- neutral texts, the same for every request -- are set in
    here, once."""
    text = (STATIC / name).read_text(encoding="utf-8")
    for mark in (*marks, *own):
        if text.count(mark) != 1:
            raise RuntimeError(f"{name} holds {mark} not once")
    for mark, value in own.items():
        text = text.replace(mark, html.escape(value, quote=True))
    return text


def read_page() -> tuple[str, str, dict[str, bytes]]:
    """``index.html``, ``embedded.html`` and the page's files, read once at
    the start: a file missing stops the start, not a request."""
    neutral = {FAILURE_MARK: NEUTRAL["failure"], CLOSE_MARK: NEUTRAL["close"]}
    index = _document("index.html", (ORIGIN_MARK, HOSTS_MARK), neutral)
    document = _document(
        "embedded.html",
        (ORIGIN_MARK, CHANNEL_MARK, SCRIPTS_MARK, *FORM_MARKS),
        neutral,
    )
    files = {path: (STATIC / name).read_bytes() for path, (name, _) in FILES.items()}
    return index, document, files


def _hash(text: str) -> str:
    """The source of a policy that lets in ``text``, inline, and no other."""
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return f"'sha256-{base64.b64encode(digest).decode('ascii')}'"


def read_refused(brand: Brand, product_origin: str, extra: Collection[str]) -> Refused:
    """The document of a refusal over the bound of an address (DM-419,
    ``app.page_limit``), made once at the start: one answer with all it needs,
    for any file it asked for would be refused too. Its script and its style
    are let in by their hashes, and nothing else is. It holds the Brand's texts
    of every language: the language is in the token, which the server never
    sees. The address of ``GET /`` holds the token here too, so ``ISOLATION``
    goes with it there."""
    style = brand.skin.css() + (STATIC / "refused.css").read_text(encoding="utf-8")
    script = (STATIC / "refused.js").read_text(encoding="utf-8")
    texts = {
        lang: {"failure": of["failure"], "close": of["close"]}
        for lang, of in sorted(brand.texts.items())
    }
    body = _document(
        "refused.html",
        (STYLE_MARK, REFUSED_MARK),
        {
            ORIGIN_MARK: origin(product_origin),
            TEXTS_MARK: json.dumps(texts),
            FAILURE_MARK: NEUTRAL["failure"],
            CLOSE_MARK: NEUTRAL["close"],
        },
    )
    # after the marks escaped: neither is HTML, and neither is the Brand's text
    body = body.replace(STYLE_MARK, style).replace(REFUSED_MARK, script)
    held = "; ".join(
        (
            "default-src 'none'",
            f"script-src {_hash(script)}",
            f"style-src {_hash(style)}",
            ancestors(product_origin, extra),
            "form-action 'none'",
            "base-uri 'none'",
            "require-trusted-types-for 'script'",
        )
    )
    policy = {"Content-Security-Policy": held}
    return Refused(
        body.encode("utf-8"),
        root={**policy, "Document-Isolation-Policy": ISOLATION},
        embedded=policy,
    )


def origin(product_origin: str) -> str:
    """``VELPAY_PRODUCT_ORIGIN`` as an origin: no ``/`` at its end."""
    return product_origin.removesuffix("/")


def ancestors(product_origin: str, extra: Collection[str]) -> str:
    """``frame-ancestors`` of every document the product frames: its origin and
    the ``extra`` ones, each once (DM-404)."""
    allowed = dict.fromkeys((origin(product_origin), *extra))
    return " ".join(("frame-ancestors", *allowed))


def _policy(
    product_origin: str,
    extra: Collection[str],
    sources: Mapping[str, Collection[str]],
) -> str:
    """The policy of a document of the page: velpay's own and ``sources``."""

    def of(directive: str, *own: str) -> str:
        return " ".join((directive, *own, *sources.get(directive, ())))

    return "; ".join(
        (
            "default-src 'none'",
            of("script-src", "'self'"),
            "style-src 'self'",
            of("img-src", "'self'"),
            of("connect-src", "'self'"),
            of("frame-src") if sources.get("frame-src") else "frame-src 'none'",
            ancestors(product_origin, extra),
            "form-action 'none'",
            "base-uri 'none'",
            "require-trusted-types-for 'script'",
        )
    )


def policy(product_origin: str, extra: Collection[str], hosts: Collection[str]) -> str:
    """The policy of the page's content (``Content-Security-Policy``)."""
    frames = [f"https://{host}" for host in sorted(hosts)]
    return _policy(product_origin, extra, {"frame-src": frames})


def embedded_policy(
    product_origin: str, extra: Collection[str], form: EmbeddedForm | None
) -> str:
    """The policy of the document of an embedded form: the agent's sources in
    it, of this document alone."""
    return _policy(product_origin, extra, {} if form is None else form.sources)


@router.get("/")
async def page(request: Request) -> Response:
    view: PageView = request.app.state.page_view
    hosts = view.connections.hosts()
    body = view.index.replace(
        ORIGIN_MARK, html.escape(origin(view.product_origin), quote=True)
    ).replace(HOSTS_MARK, html.escape(" ".join(sorted(hosts)), quote=True))
    held = policy(view.product_origin, view.extra_ancestors, hosts)
    return Response(
        body,
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Security-Policy": held,
            "Document-Isolation-Policy": ISOLATION,
        },
    )


def _file(request: Request, path: str) -> Response:
    view: PageView = request.app.state.page_view
    return Response(view.files[path], media_type=FILES[path][1])


@router.get("/v1/page/embedded/{channel}")
async def embedded(request: Request, channel: str) -> Response:
    view: PageView = request.app.state.page_view
    form = view.forms.get(channel)
    given = {
        ORIGIN_MARK: origin(view.product_origin),
        CHANNEL_MARK: "" if form is None else channel,
        SCRIPTS_MARK: "",
    }
    if form is not None:
        given[SCRIPTS_MARK] = " ".join(form.sources["script-src"])
    for mark, name in FORM_MARKS.items():
        given[mark] = "" if form is None else getattr(form, name)
    body = view.document
    for mark, value in given.items():
        body = body.replace(mark, html.escape(value, quote=True))
    held = embedded_policy(view.product_origin, view.extra_ancestors, form)
    return Response(
        body,
        media_type="text/html; charset=utf-8",
        headers={"Content-Security-Policy": held},
    )


@router.get("/page.css")
async def page_css(request: Request) -> Response:
    return _file(request, "/page.css")


@router.get("/logic.js")
async def logic_js(request: Request) -> Response:
    return _file(request, "/logic.js")


@router.get("/page.js")
async def page_js(request: Request) -> Response:
    return _file(request, "/page.js")


@router.get("/v1/page/embedded.js")
async def embedded_js(request: Request) -> Response:
    return _file(request, "/v1/page/embedded.js")


@router.get("/v1/page/texts")
async def page_texts(request: Request) -> JSONResponse:
    view: PageView = request.app.state.page_view
    asked = request.query_params.get("lang", "")
    # a lang of another form is no tag of the Brand: the neutral language
    tag = asked if len(asked) <= LANG_MAX and LANG.fullmatch(asked) else ""
    lang, texts = view.brand.choose(tag)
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
