"""The size of a request's body, bounded before the body is read (DM-316).

The audit (2026-12-15, finding 3): velpay read a body of any size whole, and
20 connections with a body of 1 MiB each slowed the opening of a neighbour's
invoice from 8 ms to over a second on the one worker. A machine's proxy may
stand in front of velpay with its own bound, or not: velpay holds its own.

``BodyLimit`` -- a plain ASGI middleware over every path and every method,
inside the middleware of the request id (``primer_report``), so a refusal
carries its ``X-Request-ID``:

* a ``Content-Length`` over ``MAX_BODY_BYTES`` -- ``413`` at once, nothing of
  the body received;
* else the middleware receives the body itself, counting its bytes: at
  ``MAX_BODY_BYTES`` + 1 -- ``413``, what came is dropped, the rest is not
  received, the handler is never called; within the bound the handler gets
  the body whole, in one message -- never a part of it (the gate of DM-316,
  fork 1: a handler that began would be answered ``500`` by Starlette before
  a ``413``). After the body ``receive`` is the server's own: a client gone,
  the long wait of the feed, are seen as before.

The answer is ``413`` with ``{"code": "too_large"}``: no handler is called,
so nothing is written to the database, no call of an agent is made, the
counter of health does not move and no raw body is logged on any server
(TZ 10.8, 10.13). The page reads any status but 200 and 422 as a failure;
the contract does not change.

``CloseOutside`` -- a request from outside, through the machine's proxy, by
the same sign as the wall of the feed (``app.feed.through_proxy``, DM-270:
``X-Real-IP`` or ``X-Forwarded-For``), is answered with ``Connection:
close``, whatever answers it -- the wall of the feed, a refusal by size, a
handler: one connection, one request from outside (the answer to the stop
of DM-316). Outermost of the app's own middleware, so the wall's answer
stays the answer to a path that does not exist, to the header. Where the
proxy and velpay's server count the end of a request differently
(``Content-Length`` against what follows it), the bytes after the end are
never taken as a request of their own: the server closes the connection
after the answer. The product's requests inside (the feed by
``VELPAY_URL``, past the proxy) keep their connection -- its long wait does
not pay for it.

``TooLargeLog`` -- the line ``request.too_large`` of the refusals, as
``app.state.ThrottleLog``: the first at once, then one at most once in
``TOO_LARGE_LOG`` with the number of refusals since the last one. No body,
no header, no path, no address in it.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.feed import through_proxy

logger = logging.getLogger(__name__)

TOO_LARGE_LOG: Final = timedelta(seconds=60)
"""The lines of the refusals by size: at most one in this long."""

_REFUSAL: Final = json.dumps({"code": "too_large"}, separators=(",", ":")).encode()


@dataclass
class TooLargeLog:
    """The line ``request.too_large``: the first refusal at once; then one
    line at most once in ``TOO_LARGE_LOG``, at the first refusal after it,
    with the number of refusals since the last line (``refused``, this one
    counted). The memory of the process: a log, not a rule."""

    limit: int
    _last: tuple[datetime, int] | None = field(default=None)

    def refused(self, at: datetime) -> None:
        last = self._last
        if last is not None and at - last[0] < TOO_LARGE_LOG:
            self._last = (last[0], last[1] + 1)
            return
        count = 1 if last is None else last[1] + 1
        self._last = (at, 0)
        logger.warning(
            "a request body over %d bytes: %d refused",
            self.limit,
            count,
            extra={
                "event": "request.too_large",
                "ctx": {"limit": self.limit, "refused": count},
            },
        )


def _length(scope: Scope) -> int | None:
    """The request's ``Content-Length`` as a number, ``None`` with none or
    one not a number (the server refuses that one itself)."""
    for name, value in scope.get("headers", []):
        if name.lower() == b"content-length":
            text = value.decode("latin-1").strip()
            return int(text) if text.isdigit() else None
    return None


class BodyLimit:
    """The bound of a request's body before it is read (the module's
    docstring)."""

    def __init__(
        self,
        app: ASGIApp,
        limit: int,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.app = app
        self.limit = limit
        self.clock = clock
        self.log = TooLargeLog(limit)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = _length(scope)
        if length is not None and length > self.limit:
            await self._refuse(send)
            return
        chunks: list[bytes] = []
        size = 0
        first: Message | None = None
        while True:
            message = await receive()
            if message["type"] != "http.request":
                first = message  # the client is gone: the handler sees it
                break
            body = message.get("body", b"")
            size += len(body)
            if size > self.limit:
                await self._refuse(send)
                return
            chunks.append(body)
            if not message.get("more_body", False):
                first = {"type": "http.request", "body": b"".join(chunks)}
                break
        given = [first]

        async def replay() -> Message:
            if given:
                return given.pop()
            return await receive()

        await self.app(scope, replay, send)

    async def _refuse(self, send: Send) -> None:
        self.log.refused(self.clock())
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(_REFUSAL)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": _REFUSAL})


class CloseOutside:
    """``Connection: close`` on every answer to a request from outside (the
    module's docstring)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and through_proxy(scope.get("headers", [])):
            send = _closing(send)
        await self.app(scope, receive, send)


def _closing(send: Send) -> Send:
    """``send`` with ``Connection: close`` on the start of the answer, any
    ``Connection`` the handler gave replaced."""

    async def closing(message: Message) -> None:
        if message["type"] == "http.response.start":
            headers = [
                (name, value)
                for name, value in message.get("headers", [])
                if name.lower() != b"connection"
            ]
            message = {**message, "headers": [*headers, (b"connection", b"close")]}
        await send(message)

    return closing
