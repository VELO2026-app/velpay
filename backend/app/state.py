"""What the endpoints of the page and the agent's callback read (DM-277).

One state, set on ``app.state.page`` by ``create_app``: ``POST
/v1/page/invoice`` (``app.page``), ``POST /v1/page/payment`` and ``POST
/v1/callback/{connection}`` (``app.payments``) read the same engine, the same
key of the invoice, the same profile and boundary, the same clock. Before,
two states held each a copy, and the clock was a third.

``refused`` is the one form of a refusal of the page's endpoints: ``422``
with ``{"code": "<code>"}``.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.boundary import Connections
from app.brand import Brand
from app.configuration.loader import ActiveProfile


def now() -> datetime:
    """The moment of a request, UTC: the clock of the app by default."""
    return datetime.now(UTC)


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

    def lifetime_s(self, connection: str) -> int:
        """The lifetime of an attempt of a connection of the profile or a
        finishing one (DM-285)."""
        return self.active.connection(connection).attempt.lifetime_s


def refused(code: str) -> JSONResponse:
    """A refusal of the page's endpoints: ``422 {"code": code}``."""
    return JSONResponse({"code": code}, status_code=422)
