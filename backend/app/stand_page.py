"""The measurement page of an agent's embedded form (DM-368).

The payment page lives in the product's window, a frame of its own; an
agent's embedded form is one more frame inside. Whether it works there is
measured on a test server, in the product itself, before any code of an
integration. The product opens the root of the page's domain and nothing else
(contract 3.1), so the measurement is the root's while it is on.

It is on only with both: the role of the server ``test``
(``VELPAY_SERVER_ROLE``) and an entry ``stand-<agent>`` in
``VELPAY_CONNECTION_SECRETS`` of the form the agent's ``Stand`` declares
(``take``). The entry is taken out before the profile reads the secrets, so
it is no extra key there; of a wrong form it is ``malformed`` as any
connection's (DM-327) and nothing is on. On any other server the entry is not
looked at: it stays an extra key, said loudly, and none of the routes below
exists. A person who edits the passport turns it on and off, no visitor.

The routes, all under paths the product's route already names (contract 1.6):

* ``GET /`` -- the measurement page, a new code of a run with every load;
  ``/?usual`` -- the payment page as it is, by its own handler: the stand
  goes on paying while the measurement is on;
* ``GET /v1/page/stand/stand.js``, ``stand.css``, ``mount.js`` -- its files,
  the last one the agent's;
* ``POST /v1/page/stand/session`` -- ``{"token", "run", "variant",
  "country"}``: the token of an invoice, checked as the payment page's
  (``app.invoices.check``) and used as the proof of who opened the window --
  nothing is registered and nothing is charged; then at most
  ``PER_MINUTE`` calls of the agent a minute in the process; then the agent.
  ``200 {"page": {...}}`` or ``422 {"code"}``: ``bad_signature``,
  ``bad_invoice``, ``expired`` of the token, ``stand_form``,
  ``stand_limit``, ``stand_failed``;
* ``POST /v1/page/stand/event`` -- what the page saw, a closed set;
* ``POST /v1/page/stand/report`` -- the browser's reports of the policies.

Two policies go with the page. The one in force has the sources the agent
declares by its documentation and no more. The other only reports and allows
the page's own alone: every source the form asks for is a report, so the list
the integration takes is measured, not guessed.

The log (``stand.*``): the code of the run, the variant, the size of the
window, the directive and the origin of a source -- never a whole address, a
key, a token, a field of a person. A line needs a run this process gave out,
and a run has at most ``LINES`` of them; the same report is one line.

Nothing here reads or writes the database. The integration of the agent
(DM-372) removes this module.
"""

import asyncio
import logging
import re
import secrets
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, JsonValue

from app import strict_json
from app.agents.interface import HttpClient, Stand, StandFailedError, StandRequest
from app.configuration.loader import of_form
from app.invoices import RefusalError, check
from app.page_view import ancestors
from app.page_view import page as payment_page
from app.stand_invoice import TEST_ROLE
from app.state import PageState, refused

logger = logging.getLogger(__name__)

STATIC: Final = Path(__file__).parent / "stand_static"
PREFIX: Final = "stand-"
"""The entry of the secrets: ``stand-<the agent's package>``."""

PER_MINUTE: Final = 10
WINDOW_S: Final = 60.0
TIMEOUT_S: Final = 10.0
RUNS: Final = 256
"""The runs kept: the oldest is forgotten for a new one."""
LINES: Final = 100
"""The lines of the log a run may have."""

RUN_LETTERS: Final = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
RUN_LENGTH: Final = 5
EVENTS: Final = frozenset(
    {"opened", "mounted", "complete", "failed_script", "failed_form", "returned"}
)
EVENT_FIELDS: Final = frozenset(
    {"run", "event", "width", "height", "depth", "payment", "isolated"}
)
MOST: Final = 100_000
"""The largest whole number of an event: a size of a window, a depth."""

RUN_MARK: Final = "__STAND_RUN__"
VARIANTS_MARK: Final = "__STAND_VARIANTS__"
COUNTRIES_MARK: Final = "__STAND_COUNTRIES__"
MARKS: Final = {RUN_MARK: 2, VARIANTS_MARK: 1, COUNTRIES_MARK: 1}

_CODE = re.compile(r"[a-z0-9_]{1,64}")
_PARAM = re.compile(r"[a-z0-9_\[\]]{1,120}")
_DIRECTIVE = re.compile(r"[a-z-]{1,40}")
_HOST = re.compile(r"[a-z0-9.-]{1,253}")
_KEYWORDS: Final = frozenset(
    {
        "inline",
        "eval",
        "wasm-eval",
        "self",
        "data",
        "blob",
        "trusted-types-policy",
        "trusted-types-sink",
    }
)
"""What a browser reports in place of an address."""

router = APIRouter()


def take(
    entries: Mapping[str, object], role: str, stand: Stand | None
) -> tuple[dict[str, object], BaseModel | None, dict[str, list[str]]]:
    """The entries left for the profile, the secrets of the measurement if it
    is on, and the problems of its entry by name. Off a test server, or with
    nothing to measure in the build, the entries are left as they are."""
    left = dict(entries)
    if role != TEST_ROLE or stand is None:
        return left, None, {}
    name = f"{PREFIX}{stand.name}"
    if name not in left:
        return left, None, {}
    given = of_form(left.pop(name), stand.secrets)
    if isinstance(given, list):
        return left, None, {name: given}
    return left, given, {}


@dataclass
class _Run:
    """What the log has of a run: the lines written, the reports seen."""

    lines: int = 0
    reports: set[tuple[str, str, str]] = field(default_factory=set)


@dataclass
class StandState:
    """The measurement of this process, on ``app.state.stand``."""

    stand: Stand
    secrets: BaseModel
    client: HttpClient
    product_origin: str
    extra_ancestors: tuple[str, ...]
    public_url: str
    index: str
    files: Mapping[str, tuple[bytes, str]]
    clock: Callable[[], float] = time.monotonic
    timeout_s: float = TIMEOUT_S
    runs: OrderedDict[str, _Run] = field(default_factory=OrderedDict)
    calls: deque[float] = field(default_factory=deque)

    def new_run(self) -> str:
        """The code of a load of the page, one not in memory now."""
        while True:
            code = "".join(secrets.choice(RUN_LETTERS) for _ in range(RUN_LENGTH))
            if code not in self.runs:
                break
        self.runs[code] = _Run()
        if len(self.runs) > RUNS:
            self.runs.popitem(last=False)
        return code

    def allowed(self) -> bool:
        """One more call of the agent now, counted if it may be made."""
        at = self.clock()
        while self.calls and at - self.calls[0] >= WINDOW_S:
            self.calls.popleft()
        if len(self.calls) >= PER_MINUTE:
            return False
        self.calls.append(at)
        return True

    def line(self, run: str, event: str, ctx: Mapping[str, JsonValue]) -> None:
        """A line of a run; nothing for a run not given out, or over its
        lines."""
        kept = self.runs.get(run)
        if kept is None or kept.lines >= LINES:
            return
        kept.lines += 1
        logger.info(
            "%s: run %s",
            event,
            run,
            extra={"event": event, "ctx": {"run": run, **ctx}},
        )


def make(
    stand: Stand,
    given: BaseModel,
    client: HttpClient,
    *,
    product_origin: str,
    extra_ancestors: tuple[str, ...],
    public_url: str,
) -> StandState:
    """The state of the measurement; a file missing or a mark of the page out
    of place stops the start."""
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    for mark, times in MARKS.items():
        if index.count(mark) != times:
            raise RuntimeError(f"the measurement page holds {mark} not {times} times")
    index = index.replace(VARIANTS_MARK, ",".join(stand.variants))
    index = index.replace(COUNTRIES_MARK, ",".join(stand.countries))
    script = "text/javascript; charset=utf-8"
    logger.warning(
        "the measurement page is on",
        extra={"event": "stand.on", "ctx": {"agent": stand.name}},
    )
    return StandState(
        stand=stand,
        secrets=given,
        client=client,
        product_origin=product_origin,
        extra_ancestors=extra_ancestors,
        public_url=public_url,
        index=index,
        files={
            "stand.js": ((STATIC / "stand.js").read_bytes(), script),
            "stand.css": (
                (STATIC / "stand.css").read_bytes(),
                "text/css; charset=utf-8",
            ),
            "mount.js": (stand.script, script),
        },
    )


def _policy(sources: Mapping[str, Collection[str]], report: str) -> list[str]:
    def of(directive: str, *own: str) -> str:
        return " ".join((directive, *own, *sources.get(directive, ())))

    frames = of("frame-src") if sources.get("frame-src") else "frame-src 'none'"
    return [
        "default-src 'none'",
        of("script-src", "'self'"),
        "style-src 'self'",
        of("img-src", "'self'"),
        of("connect-src", "'self'"),
        frames,
        f"report-uri {report}",
    ]


def policies(
    stand: Stand, product_origin: str, extra: Collection[str], run: str
) -> tuple[str, str]:
    """The policy in force -- the agent's sources, the rest as the payment
    page's -- and the one that only reports, of the page's own alone."""
    at = f"/v1/page/stand/report?run={run}&policy="
    enforced = [
        *_policy(stand.sources, f"{at}enforced"),
        ancestors(product_origin, extra),
        "form-action 'none'",
        "base-uri 'none'",
        "require-trusted-types-for 'script'",
    ]
    return "; ".join(enforced), "; ".join(_policy({}, f"{at}own"))


@router.get("/")
async def root(request: Request) -> Response:
    if "usual" in request.query_params:
        return await payment_page(request)
    state: StandState = request.app.state.stand
    run = state.new_run()
    enforced, own = policies(
        state.stand, state.product_origin, state.extra_ancestors, run
    )
    return Response(
        state.index.replace(RUN_MARK, run),
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Security-Policy": enforced,
            "Content-Security-Policy-Report-Only": own,
        },
    )


def _file(request: Request, name: str) -> Response:
    state: StandState = request.app.state.stand
    body, media_type = state.files[name]
    return Response(body, media_type=media_type)


@router.get("/v1/page/stand/stand.js")
async def stand_js(request: Request) -> Response:
    return _file(request, "stand.js")


@router.get("/v1/page/stand/stand.css")
async def stand_css(request: Request) -> Response:
    return _file(request, "stand.css")


@router.get("/v1/page/stand/mount.js")
async def mount_js(request: Request) -> Response:
    return _file(request, "mount.js")


async def _body(request: Request) -> dict[str, object] | None:
    """The object of a body read strictly, or ``None``."""
    try:
        found: object = strict_json.loads(await request.body())
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def _word(form: re.Pattern[str], value: str) -> str:
    """The agent's word if it is of the form of a code, else ``other``: its
    answer is not copied into the log as it came."""
    return value if value == "" or form.fullmatch(value) else "other"


@router.post("/v1/page/stand/session")
async def session(request: Request) -> JSONResponse:
    state: StandState = request.app.state.stand
    page: PageState = request.app.state.page
    body = await _body(request)
    if body is None or set(body) != {"token", "run", "variant", "country"}:
        return refused("stand_form")
    try:
        check(body["token"], page.secret, page.clock())
    except RefusalError as refusal:
        return refused(refusal.code)
    run, variant, country = body["run"], body["variant"], body["country"]
    if (
        not isinstance(run, str)
        or run not in state.runs
        or not isinstance(variant, str)
        or variant not in state.stand.variants
        or not isinstance(country, str)
        or country not in state.stand.countries
    ):
        return refused("stand_form")
    chosen: dict[str, JsonValue] = {"variant": variant, "country": country}
    if not state.allowed():
        state.line(run, "stand.session", {**chosen, "outcome": "limit"})
        return refused("stand_limit")
    asked = StandRequest(run, variant, country, f"{state.public_url}?returned")
    try:
        found = await asyncio.wait_for(
            state.stand.open(state.client, state.secrets, asked), state.timeout_s
        )
    except StandFailedError as failed:
        state.line(
            run,
            "stand.session",
            {
                **chosen,
                "outcome": "refused",
                "http_status": failed.http_status,
                "code": _word(_CODE, failed.code),
                "param": _word(_PARAM, failed.param),
            },
        )
        return refused("stand_failed")
    except Exception as error:  # the trap of a call of an agent (TZ 10.8)
        kind = type(error).__name__
        state.line(
            run, "stand.session", {**chosen, "outcome": "error", "error_class": kind}
        )
        return refused("stand_failed")
    state.line(run, "stand.session", {**chosen, "outcome": "opened"})
    return JSONResponse({"page": dict(found)})


def _whole(value: object) -> bool:
    return type(value) is int and 0 <= value <= MOST


@router.post("/v1/page/stand/event")
async def event(request: Request) -> Response:
    state: StandState = request.app.state.stand
    body = await _body(request)
    if (
        body is None
        or set(body) != EVENT_FIELDS
        or not isinstance(body["run"], str)
        or not isinstance(body["event"], str)
        or body["event"] not in EVENTS
        or not all(_whole(body[name]) for name in ("width", "height", "depth"))
        or not (body["payment"] is None or isinstance(body["payment"], bool))
        or not isinstance(body["isolated"], bool)
    ):
        return refused("stand_form")
    run = body.pop("run")
    state.line(str(run), "stand.event", _plain(body))
    return Response(status_code=204)


def _plain(body: Mapping[str, object]) -> dict[str, JsonValue]:
    """The checked fields of an event as values of the log."""
    return {
        name: value
        for name, value in body.items()
        if value is None or isinstance(value, str | int | bool)
    }


def source_of(blocked: object, own: str) -> str:
    """The source a report names: a keyword, ``self``, the origin of an
    address, or ``other`` -- never the path, the query or the credentials."""
    if not isinstance(blocked, str):
        return "other"
    if blocked in _KEYWORDS:
        return blocked
    try:
        parts = urlsplit(blocked)
        host = parts.hostname or ""
    except ValueError:  # a broken bracket of IPv6
        return "other"
    if parts.scheme in ("data", "blob"):
        return parts.scheme
    if parts.scheme not in ("https", "wss", "http") or not _HOST.fullmatch(host):
        return "other"
    return "self" if host == urlsplit(own).hostname else f"{parts.scheme}://{host}"


@router.post("/v1/page/stand/report")
async def report(request: Request) -> Response:
    state: StandState = request.app.state.stand
    run = request.query_params.get("run", "")
    policy = request.query_params.get("policy", "")
    body = await _body(request)
    given = None if body is None else body.get("csp-report")
    if not isinstance(given, dict) or policy not in ("enforced", "own"):
        return refused("stand_form")
    named = given.get("effective-directive") or given.get("violated-directive")
    directive = named.split(" ", 1)[0] if isinstance(named, str) else ""
    if not _DIRECTIVE.fullmatch(directive):
        return refused("stand_form")
    source = source_of(given.get("blocked-uri"), state.public_url)
    kept = state.runs.get(run)
    seen = (policy, directive, source)
    if kept is not None and seen not in kept.reports and kept.lines < LINES:
        kept.reports.add(seen)
        state.line(
            run,
            "stand.report",
            {"policy": policy, "directive": directive, "source": source},
        )
    return Response(status_code=204)
