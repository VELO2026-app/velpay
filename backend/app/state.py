"""What the endpoints of the page and the agent's callback read (DM-277).

One state, set on ``app.state.page`` by ``create_app``: ``POST
/v1/page/invoice`` (``app.page``), ``POST /v1/page/payment`` and ``POST
/v1/callback/{connection}`` (``app.payments``) read the same engine, the same
key of the invoice, the same profile and boundary, the same clock. Before,
two states held each a copy, and the clock was a third.

``refused`` is the one form of a refusal of the page's endpoints: ``422``
with ``{"code": "<code>"}``.

``ThrottleLog`` -- the lines of the refusals over a connection's new orders
a minute (DM-315): the first at once, then one summary a connection at most
once in ``THROTTLE_LOG`` -- a stream of refusals must not push the log out
(the audit, item 7).
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.boundary import Connections
from app.brand import Brand
from app.configuration.loader import ActiveProfile
from app.page_limit import PageLimits

logger = logging.getLogger(__name__)

THROTTLE_LOG: Final = timedelta(seconds=60)
"""The lines of a connection's refusals over its orders a minute: at most one
in this long (DM-315)."""


def now() -> datetime:
    """The moment of a request, UTC: the clock of the app by default."""
    return datetime.now(UTC)


@dataclass
class ThrottleLog:
    """The line ``connection.throttled`` of the refusals of a connection over
    its ``attempt.per_minute``: the first refusal at once; then one line at
    most once in ``THROTTLE_LOG``, at the first refusal after it, with the
    number of refusals since the last line (``refused``, this one counted).
    The memory of the process: a log, not a rule -- the rule is the count in
    the database."""

    _last: dict[str, tuple[datetime, int]] = field(default_factory=dict)

    def refused(self, connection: str, orders: int, limit: int, at: datetime) -> None:
        last = self._last.get(connection)
        if last is not None and at - last[0] < THROTTLE_LOG:
            self._last[connection] = (last[0], last[1] + 1)
            return
        count = 1 if last is None else last[1] + 1
        self._last[connection] = (at, 0)
        logger.warning(
            "%s: %d new orders in a minute, the limit %d: %d refused",
            connection,
            orders,
            limit,
            count,
            extra={
                "event": "connection.throttled",
                "ctx": {
                    "connection": connection,
                    "orders": orders,
                    "limit": limit,
                    "refused": count,
                },
            },
        )


@dataclass(frozen=True)
class PageState:
    """What the endpoints read, set on ``app.state.page``."""

    engine: AsyncEngine
    secret: bytes
    active: ActiveProfile
    connections: Connections
    public_url: str
    clock: Callable[[], datetime]
    brand: Brand
    throttle: ThrottleLog = field(default_factory=ThrottleLog)
    limits: PageLimits = field(default_factory=PageLimits)

    def lifetime_s(self, connection: str) -> int:
        """The lifetime of an attempt of a connection of the profile or a
        finishing one (DM-285)."""
        return self.active.connection(connection).attempt.lifetime_s

    def per_minute(self, connection: str) -> int:
        """The new orders at the agent a connection takes in any 60 seconds
        (DM-315)."""
        return self.active.connection(connection).attempt.per_minute


def refused(code: str) -> JSONResponse:
    """A refusal of the page's endpoints: ``422 {"code": code}``."""
    return JSONResponse({"code": code}, status_code=422)
