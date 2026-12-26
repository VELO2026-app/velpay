"""The feed of facts and the profile for the product: ``/v1`` (contract 4).

* ``GET /v1/facts?limit=<1..100>&wait=<0..30>`` -- the unacknowledged facts
  (``seq > acked_up_to``) in order, at most ``limit``; ``more`` -- whether
  more wait behind them. The feed's ``issued_up_to`` moves to the last one
  given in the same transaction, committed before the answer. Read again
  without an acknowledgement, the same facts come again (contract 4.4).
  With none and ``wait > 0`` the request waits for a fact's notification
  (``pg_notify`` of ``app.ledger.append_fact``, delivered at COMMIT) at most
  ``wait`` seconds and reads again, until a fact is there or the time is out.
  It is among the ``Readers`` before its first read, so a fact committed
  between the two is not missed; while it waits it holds no connection
  (DM-410). At most ``WAITING_MOST`` wait: one more lets go of the one that
  waited longest, which reads and answers as if its time were out. Readers
  that are always more push each other out without a pause, each time a
  transaction: ``Released`` says so in the log and in ``/health`` (DM-415).
* ``POST /v1/facts/ack`` ``{"up_to": n}`` -- ``n`` above ``issued_up_to`` is
  ``409`` and changes nothing; at or below ``acked_up_to`` changes nothing;
  else ``acked_up_to = n``. ``200 {"acked_up_to": <the bound now>}``. The
  feed's row is taken ``FOR UPDATE``: two at once are one after the other.
* ``GET /v1/profile`` -- ``app.profile.body``.

Inside only (contract 4.1, DM-270). The route of the domain ``pay`` leads into
velpay whole, so velpay keeps the feed and the profile from outside itself: a
request to ``/v1/facts``, ``/v1/profile`` or below either that came through the
machine's proxy is answered as a path that does not exist -- ``404 {"detail":
"Not Found"}``, the router's own answer -- before the router (no ``405`` with
``Allow``, no ``307`` to the path without ``/``), before the key (not read) and
before readiness; logged as ``feed.outside`` with the method and the path
alone, at once and then at most once a minute with the number of them
(``app.log_limit``, DM-421), whatever their paths. Through the proxy means a
header ``X-Real-IP`` or ``X-Forwarded-For``, of any value, empty too: nginx of
the machine sets both to ``$remote_addr`` on every location it proxies (primer
v0.1.21, ``pridem/stacks/routes.py``, ``_proxied``) and is the outermost proxy,
so a client can neither drop them nor send its own; the product asks
``VELPAY_URL`` -- ``http://<entry>-app:8000`` on the network ``pridem``
(``pridem/stacks/env.py``, ``address``) -- past nginx, and sends neither
(contract 4.1). The address of the peer tells nothing: nginx and the product
are both on that network.

One connection of the process, outside the pool, listens for every reader
(``Readers.run``, DM-410): a notification comes from any process at its
COMMIT -- a second container writes facts during an update, so an event of
this process alone would miss them. The connection lost is an error of the
log, once (``feed.listener_down``), and is made again; while it is not there,
a reader answers when its time is out, with what the database holds then, and
once it is back every reader looks again: no fact is missed, only late.

Every request inside is checked by one dependency, in this order (contract
4.6):
the key -- exactly one ``Authorization: Bearer <VELPAY_API_KEY>``, compared in
constant time; anything else ``401`` with ``WWW-Authenticate: Bearer`` and no
body, nothing read; then readiness -- the database's revision is the head of
the migrations, the conditions of ``/ready``; else ``503`` with no body, logged
as ``feed.not_ready`` with why: the kind of the error, or ``REVISION``. A
failure of the database in the middle of a request is ``503`` too, logged as
``feed.db_error`` with the kind of the error. Both lines come at once and then
at most once a minute for a cause, with the number of requests
(``app.log_limit``): a product asks again and again. A request not of its form
is ``422 {"code": "bad_request"}``; nothing is cut to fit. The key is never
logged nor answered.
"""

import asyncio
import hmac
import logging
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Final, Protocol, cast

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from starlette.types import ASGIApp, Receive, Scope, Send

from app import strict_json
from app.database import CONNECT_TIMEOUT_S, make_engine, read_revision
from app.log_limit import Repeats
from app.models import BIGINT_MAX
from app.waiting import woken_within

logger = logging.getLogger(__name__)

CHANNEL = "velpay_facts"
"""The channel of ``pg_notify`` of a fact (``app.ledger``)."""

WAITING_MOST: Final = 8
"""The readers that wait at once (DM-410). A fact wakes them all, and each
takes a connection of the pool to read: 8 of its 20 leave 12 to the payments.
A product has one reader; an update or a restart leaves a few behind."""
RELEASED_LOG_S: Final = 60.0
"""The lines of the readers let go: at most one in this long (DM-415)."""
RELEASED_WARN_S: Final = 3600.0
"""How long the Panel says that the readers push each other out."""
LISTENER_RETRY_S: Final = 1.0
"""Between two tries to listen again."""
LISTENER_CHECK_S: Final = 30.0
"""How often the connection that listens is asked for a word: one whose other
end is gone without a word would wake nobody for hours."""

LIMIT = (1, 100)
WAIT = (0, 30)
WHOLE = re.compile(r"(?:0|[1-9][0-9]*)\Z")

_FEED = text("SELECT acked_up_to, issued_up_to FROM feed FOR UPDATE")
_FACTS = text(
    "SELECT id, seq, kind, type, at, key, data FROM facts WHERE seq > :after"
    " ORDER BY seq LIMIT :n"
)
_ISSUE = text("UPDATE feed SET issued_up_to = :seq WHERE issued_up_to < :seq")
_ACK = text("UPDATE feed SET acked_up_to = :seq")

REVISION: Final = "revision"
"""The cause of ``feed.not_ready`` that is no error: the database is there, its
revision is not the head of the migrations."""

FEED_PATHS: Final = ("/v1/facts", "/v1/profile")
"""The paths kept inside, each with everything below it."""

PROXY_HEADERS: Final = frozenset({b"x-real-ip", b"x-forwarded-for"})
"""What the machine's proxy sets on every request it passes (lowercase, as
ASGI gives header names)."""


def feed_path(path: str) -> bool:
    """``path`` is the feed's or the profile's, or below one of them."""
    return any(path == each or path.startswith(f"{each}/") for each in FEED_PATHS)


def through_proxy(headers: list[tuple[bytes, bytes]]) -> bool:
    """A header of the machine's proxy is there, whatever its value."""
    return any(name in PROXY_HEADERS for name, _ in headers)


class Inside:
    """The feed and the profile answer inside only: from outside, a path
    that does not exist -- before the router, the key and readiness."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._repeats = Repeats()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and feed_path(scope["path"])
            and through_proxy(scope["headers"])
        ):
            count = self._repeats.due("outside")
            if count is not None:
                logger.warning(
                    "a request to the feed came from outside",
                    extra={
                        "event": "feed.outside",
                        "ctx": {
                            "method": scope["method"],
                            "path": scope["path"],
                            "refused": count,
                        },
                    },
                )
            not_found = JSONResponse({"detail": "Not Found"}, status_code=404)
            await not_found(scope, receive, send)
            return
        await self.app(scope, receive, send)


@dataclass(frozen=True)
class FeedState:
    """What ``/v1`` reads, set on ``app.state.feed`` by ``create_app``."""

    engine: AsyncEngine
    key: bytes
    head: str
    profile: Callable[[], dict[str, JsonValue]]
    readers: "Readers"
    repeats: Repeats = field(default_factory=Repeats)


class RefusalError(Exception):
    """A refusal of ``/v1``: its status, headers and body (``None`` -- no
    body)."""

    def __init__(
        self,
        status: int,
        body: Mapping[str, JsonValue] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(status)
        self.status = status
        self.body = body
        self.headers = dict(headers or {})


def bad_request() -> RefusalError:
    """A request not of its form (contract 4.6)."""
    return RefusalError(422, {"code": "bad_request"})


class _Listening(Protocol):
    """What ``Readers.run`` uses of the driver's connection (asyncpg ships no
    types)."""

    async def add_listener(
        self, channel: str, callback: Callable[[object, int, str, str], None]
    ) -> None: ...

    def add_termination_listener(self, callback: Callable[[object], None]) -> None: ...

    async def execute(self, query: str) -> str: ...

    def terminate(self) -> None: ...


@dataclass(eq=False)
class _Reader:
    """A request with ``wait``: woken by a fact, or let go."""

    woken: asyncio.Event = field(default_factory=asyncio.Event)
    let_go: bool = False


class Released:
    """The readers let go for a newer one (DM-415): a count, nothing of them.

    ``feed.readers_over`` -- a warning, at the first at once and then at most
    once in ``RELEASED_LOG_S``, with the number since the last line. The Panel
    (``over``) hears of more than ``WAITING_MOST`` let go within
    ``RELEASED_LOG_S``: a request a product left behind is let go once and never
    comes back, so a restart alone gives no more -- those that come back do.
    The memory of the process."""

    def __init__(self) -> None:
        self._logged: float | None = None
        self._count = 0
        self._latest: deque[float] = deque(maxlen=WAITING_MOST + 1)
        self._over: float | None = None

    def add(self) -> None:
        now = time.monotonic()
        self._latest.append(now)
        if len(self._latest) > WAITING_MOST and now - self._latest[0] < RELEASED_LOG_S:
            self._over = now
        self._count += 1
        if self._logged is not None and now - self._logged < RELEASED_LOG_S:
            return
        logger.warning(
            "more than %d readers wait for facts: %d let go",
            WAITING_MOST,
            self._count,
            extra={
                "event": "feed.readers_over",
                "ctx": {"limit": WAITING_MOST, "released": self._count},
            },
        )
        self._logged, self._count = now, 0

    def over(self) -> bool:
        """Whether they pushed each other out in the last ``RELEASED_WARN_S``."""
        return (
            self._over is not None and time.monotonic() - self._over < RELEASED_WARN_S
        )


class Readers:
    """The requests of the feed with ``wait``, and the one connection that
    wakes them (DM-410; the module's docstring)."""

    def __init__(self, url: str) -> None:
        self._url = url
        self._all: set[_Reader] = set()
        self._waiting: dict[_Reader, None] = {}
        """Those that found no fact, the longest waiting first."""
        self._down = False
        self.released = Released()

    def enter(self) -> _Reader:
        reader = _Reader()
        self._all.add(reader)
        return reader

    def leave(self, reader: _Reader) -> None:
        self._all.discard(reader)
        self._waiting.pop(reader, None)

    async def wait(self, reader: _Reader, seconds: float) -> None:
        """Until a fact, ``seconds``, or a newer reader in its place; it keeps
        its place when it waits again."""
        if reader.let_go:
            return
        self._waiting.setdefault(reader)
        if len(self._waiting) > WAITING_MOST:
            oldest = next(iter(self._waiting))
            del self._waiting[oldest]
            oldest.let_go = True
            oldest.woken.set()
            self.released.add()
        await woken_within(reader.woken, seconds)

    def wake(self) -> None:
        for reader in self._all:
            reader.woken.set()

    async def run(self) -> None:
        """Listen, for as long as the process lives."""
        engine = make_engine(self._url)
        while True:
            try:
                await self._listen(engine)
            except Exception as error:  # of the driver, the engine or the network
                if not self._down:
                    self._down = True
                    kind = type(error).__name__
                    logger.error(
                        "the feed does not listen for facts (%s)",
                        kind,
                        extra={
                            "event": "feed.listener_down",
                            "ctx": {"error_class": kind},
                        },
                    )
            await asyncio.sleep(LISTENER_RETRY_S)

    async def _listen(self, engine: AsyncEngine) -> None:
        """One connection, until it is lost: always an error."""
        async with engine.connect() as conn:
            raw = await conn.get_raw_connection()
            driver = cast(_Listening, raw.driver_connection)
            lost = asyncio.Event()
            try:
                driver.add_termination_listener(lambda _: lost.set())
                async with asyncio.timeout(CONNECT_TIMEOUT_S):
                    await driver.add_listener(CHANNEL, lambda *_: self.wake())
                if self._down:
                    self._down = False
                    logger.info(
                        "the feed listens for facts again",
                        extra={"event": "feed.listener_up", "ctx": {}},
                    )
                self.wake()  # a fact may have come while nobody listened
                while not await woken_within(lost, LISTENER_CHECK_S):
                    async with asyncio.timeout(CONNECT_TIMEOUT_S):
                        await driver.execute("SELECT 1")
            finally:
                driver.terminate()  # a polite close waits for an end that is gone
        raise ConnectionError("the connection was closed")


def _state(request: Request) -> FeedState:
    state: FeedState = request.app.state.feed
    return state


def _failed(state: FeedState, level: int, event: str, cause: str) -> None:
    """The line of a ``503`` of the feed, once in a while for a cause."""
    count = state.repeats.due((event, cause))
    if count is not None:
        logger.log(
            level,
            "%s (%s): %d requests answered 503",
            event,
            cause,
            count,
            extra={"event": event, "ctx": {"error": cause, "refused": count}},
        )


async def _db[T](state: FeedState, make: Callable[[], Awaitable[T]]) -> T:
    """``make()``; a failure of the database is ``503``, logged."""
    try:
        return await make()
    except (DBAPIError, OSError, PoolTimeoutError) as error:
        _failed(state, logging.ERROR, "feed.db_error", type(error).__name__)
        raise RefusalError(503) from None


async def guard(request: Request) -> FeedState:
    """The key, then readiness (contract 4.6)."""
    state = _state(request)
    given = request.headers.getlist("authorization")
    scheme, _, token = given[0].partition(" ") if len(given) == 1 else ("", "", "")
    if not (
        scheme.lower() == "bearer"
        and token
        and hmac.compare_digest(token.encode("utf-8"), state.key)
    ):
        raise RefusalError(401, headers={"WWW-Authenticate": "Bearer"})
    try:
        revision = await read_revision(state.engine)
    except Exception as error:  # the db check of /ready: any failure is not ready
        _failed(state, logging.WARNING, "feed.not_ready", type(error).__name__)
        raise RefusalError(503) from None
    if revision != state.head:
        _failed(state, logging.WARNING, "feed.not_ready", REVISION)
        raise RefusalError(503)
    return state


router = APIRouter(prefix="/v1")
Guarded = Annotated[FeedState, Depends(guard)]


def _param(request: Request, name: str, bounds: tuple[int, int]) -> int:
    values = request.query_params.getlist(name)
    if len(values) != 1 or not WHOLE.match(values[0]):
        raise bad_request()
    value = int(values[0])
    if not bounds[0] <= value <= bounds[1]:
        raise bad_request()
    return value


def _at(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


async def _issue(conn: AsyncConnection, limit: int) -> tuple[list[JsonValue], bool]:
    """The facts after the acknowledged, at most ``limit``, issued."""
    acked, _ = (await conn.execute(_FEED)).one()
    rows = (await conn.execute(_FACTS, {"after": acked, "n": limit + 1})).all()
    more = len(rows) > limit
    rows = rows[:limit]
    facts: list[JsonValue] = []
    for ident, seq, kind, type_, at, key, data in rows:
        fact: dict[str, JsonValue] = {
            "id": str(ident),
            "seq": seq,
            "kind": kind,
            "type": type_,
            "at": _at(at),
        }
        if key is not None:
            fact["key"] = key
        fact["data"] = data
        facts.append(fact)
    if rows:
        await conn.execute(_ISSUE, {"seq": rows[-1][1]})
    return facts, more


async def _read(state: FeedState, limit: int, wait: int) -> dict[str, JsonValue]:
    now = asyncio.get_running_loop().time
    until = now() + wait
    reader = state.readers.enter()
    try:
        while True:
            reader.woken.clear()  # before the read: a fact after it wakes
            last = reader.let_go or now() >= until
            async with state.engine.begin() as conn:
                facts, more = await _issue(conn, limit)
            if facts or last:
                return {"facts": facts, "more": more}
            await state.readers.wait(reader, until - now())
    finally:
        state.readers.leave(reader)


@router.get("/facts")
async def read_facts(request: Request, state: Guarded) -> JSONResponse:
    if set(request.query_params) - {"limit", "wait"}:
        raise bad_request()
    limit = _param(request, "limit", LIMIT)
    wait = _param(request, "wait", WAIT)
    found = await _db(state, lambda: _read(state, limit, wait))
    return JSONResponse(found)


def _up_to(raw: bytes) -> int:
    try:
        document: object = strict_json.loads(raw)
    except ValueError:  # not JSON, not UTF-8, a key twice, a constant
        raise bad_request() from None
    if not isinstance(document, dict) or set(document) != {"up_to"}:
        raise bad_request()
    value: object = document["up_to"]
    if type(value) is not int or not 0 <= value <= BIGINT_MAX:
        raise bad_request()
    return value


async def _ack(engine: AsyncEngine, up_to: int) -> int:
    async with engine.begin() as conn:
        acked, issued = (await conn.execute(_FEED)).one()
        if up_to > issued:
            raise RefusalError(409)
        if up_to <= acked:
            return int(acked)
        await conn.execute(_ACK, {"seq": up_to})
        return up_to


@router.post("/facts/ack")
async def ack(request: Request, state: Guarded) -> JSONResponse:
    up_to = _up_to(await request.body())
    acked = await _db(state, lambda: _ack(state.engine, up_to))
    return JSONResponse({"acked_up_to": acked})


@router.get("/profile")
async def profile(state: Guarded) -> JSONResponse:
    return JSONResponse(state.profile())


async def _refused(_: Request, refusal: Exception) -> Response:
    if not isinstance(refusal, RefusalError):  # registered for RefusalError only
        raise refusal
    if refusal.body is None:
        return Response(status_code=refusal.status, headers=refusal.headers)
    return JSONResponse(
        dict(refusal.body), status_code=refusal.status, headers=refusal.headers
    )


def install(app: FastAPI, state: FeedState) -> None:
    """Mount ``/v1`` of the feed and the profile on ``app``, kept inside
    (``Inside``)."""
    app.state.feed = state
    app.add_exception_handler(RefusalError, _refused)
    app.include_router(router)
    app.add_middleware(Inside)
