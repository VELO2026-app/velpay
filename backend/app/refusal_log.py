"""The line of a refusal: ``request.refused`` (DM-424).

A request answered ``4xx`` by a handler or by the router is a line with the id
of the request, why, and where: a person who was refused, or a product, is found
by it. There is no access log (``app.log_limit``), and the machine's nginx
writes no id. The lines are bounded by kind, as those of the failures are: the
route and the status with its code. The sender chooses neither: a path of no
route is one kind.

``ctx``: ``method``; ``path`` -- the template of the route, or ``shown`` of a
path that has none, never the query; ``status``; ``code`` -- of velpay's own
answer (contract 6), or of ``CAUSES``; ``skipped`` -- how many of the kind had no
line since the last one. Nothing of a body, no token, no address.

A refusal to a person is no failure of velpay: ``info``. The feed and the
profile are asked by the product, and a refusal there keeps payments from being
credited: ``warning``.

``RefusalLog`` is the innermost middleware, right around the router: what is
refused outside of it has a line of its own -- a body too large
(``app.body_limit``), an address that asks too often (``app.page_limit``), the
feed asked from outside (``app.feed``). So have a ``429`` of an invoice and an
answer to a callback, passed over here. A ``5xx`` is no refusal
(``request.failed``, ``feed.not_ready``, ``feed.db_error``).
"""

import json
import logging
from typing import Final

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.feed import feed_path
from app.log_limit import REFUSALS, Bounded

logger = logging.getLogger(__name__)

CALLBACK: Final = "/v1/callback/{connection}"
CAUSES: Final = {
    401: "bad_key",
    404: "not_found",
    405: "bad_method",
    409: "not_issued",
}
"""Why, of an answer that has no code of its own: the feed's key, a path nobody
serves, a method its route does not have, an acknowledgement ahead of what was
issued (contract 4.6)."""

SHOWN_MOST: Final = 200
PART_MOST: Final = 64
"""No path of velpay has a longer part; a token and the key of an attempt are
longer, and neither goes to the log (the owner, 2026-12-26)."""


def shown(raw_path: bytes) -> str:
    """A path of no route as the sender wrote it -- escaped, as in the line of
    nginx --, a part over ``PART_MOST`` as ``***``, cut at ``SHOWN_MOST``."""
    parts = raw_path.decode("latin-1").split("/")
    return "/".join("***" if len(p) > PART_MOST else p for p in parts)[:SHOWN_MOST]


def _code(body: bytes) -> str | None:
    """The code of velpay's own refusal, ``{"code": ...}``."""
    try:
        found = json.loads(body)
    except ValueError:
        return None
    code = found.get("code") if isinstance(found, dict) else None
    return code if isinstance(code, str) else None


class RefusalLog:
    """The one place of the line (the module's docstring)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._lines = Bounded(REFUSALS)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status = 0

        async def heard(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif 400 <= status < 500:
                self._refused(scope, status, message.get("body", b""))
                status = 0  # one line, however many parts the body has
            await send(message)

        await self.app(scope, receive, heard)

    def _refused(self, scope: Scope, status: int, body: bytes) -> None:
        route: str | None = getattr(scope.get("route"), "path", None)
        if status == 429 or (route == CALLBACK and status != 405):
            return
        code = _code(body) or CAUSES.get(status)
        skipped = self._lines.take((route, status, code))
        if skipped is None:
            return
        path = shown(scope["raw_path"]) if route is None else route
        ctx = {"method": scope["method"], "path": path, "status": status, "code": code}
        logger.log(
            logging.WARNING if feed_path(scope["path"]) else logging.INFO,
            "%(method)s %(path)s refused: %(status)d %(code)s",
            ctx,
            extra={
                "event": "request.refused",
                "ctx": {**ctx, "skipped": skipped} if skipped else ctx,
            },
        )
