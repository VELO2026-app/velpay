"""The database: its URL, the engine, and what ``/health`` measures in it."""

import os
from collections.abc import Callable
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from primer_report import CHECK_TIMEOUT_S

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"

# A connect attempt gives up no later than a health check does.
CONNECT_TIMEOUT_S = CHECK_TIMEOUT_S


def database_url() -> str:
    """``DATABASE_URL`` of the environment; absent or empty stops with its name."""
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return url


def make_engine(url: str) -> AsyncEngine:
    """An engine that opens a connection per use and fails fast on connect:
    the migrations' and the tests' -- a use, then gone. The app's is
    ``make_pool``."""
    return create_async_engine(
        url, poolclass=NullPool, connect_args={"timeout": CONNECT_TIMEOUT_S}
    )


# The pool of the app (DM-278). What holds a connection, and for how long: a
# request of the feed -- one, for the check of readiness and then for each
# read, none while it waits (DM-410: at most 8 wait, so a fact takes at most 8
# at once; app/feed.py); the reconciliation -- one, a step at a time; the
# publisher of the profile -- one; /health -- one; the page and the agent's
# callback -- one each, for a transaction of milliseconds (the agent is called
# outside any). At rest up to 5; a burst gets 20 at most. Outside the pool the
# feed's LISTEN holds one for the life of the process: 21, and two containers
# of velpay at once (an update) 42 -- of Postgres's 100 (``max_connections``
# of initdb, not set by the stack). Waiting for a connection gives up as a
# connect does: past it the pool raises ``sqlalchemy.exc.TimeoutError``, a
# failure of the database to the feed and the callback -- 503 there, as when
# it is down.
POOL_SIZE = 10
POOL_OVERFLOW = 10
POOL_TIMEOUT_S = CONNECT_TIMEOUT_S
POOL_RECYCLE_S = 1800


def make_pool(url: str) -> AsyncEngine:
    """The engine of the app: a pool, each connection pinged before a use --
    one the server dropped is replaced, not handed out. The text of its
    errors holds no parameter of a statement (``hide_parameters``, DM-373):
    a failed write of an action would put the address of the agent's page in
    the log. What the server's own text of an error holds of the row is not
    hidden by it: ``app.payments`` keeps that one from the log."""
    return create_async_engine(
        url,
        pool_size=POOL_SIZE,
        max_overflow=POOL_OVERFLOW,
        pool_timeout=POOL_TIMEOUT_S,
        pool_recycle=POOL_RECYCLE_S,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"timeout": CONNECT_TIMEOUT_S},
    )


def script_head() -> str:
    """The single head revision of the migrations shipped with this code."""
    config = Config(str(ALEMBIC_INI))
    head = ScriptDirectory.from_config(config).get_current_head()
    if head is None:
        raise RuntimeError("the migrations have no head revision")
    return head


async def read_revision(engine: AsyncEngine) -> str:
    """The database's revision, in one query -- the ``db`` check of ``/health``.

    No ``alembic_version`` (a clean database) and an empty one both raise:
    a revision that cannot be read is ``db: error`` (protocol 9.5).
    """
    async with engine.connect() as conn:
        revision = await conn.scalar(text("SELECT version_num FROM alembic_version"))
    if not isinstance(revision, str) or not revision:
        raise LookupError("alembic_version holds no revision")
    return revision


def at_head(head: str) -> Callable[[str], bool]:
    """The ``schema`` check: the revision read is ``head``."""

    def judge(revision: str) -> bool:
        return revision == head

    return judge
