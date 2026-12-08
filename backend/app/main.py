"""The ASGI application: ``uvicorn --factory app.main:create_app``.

The factory returns the app inside the request-id middleware of
``primer_report`` (``PrimerReport.install``), not the ``FastAPI`` object.

The factory reads the configuration package before it returns
(``app.configuration``): a package of a wrong form, a label it does not
hold, a missing secret of an enabled connection -- the factory raises, the
server does not start and ``/ready`` is never green (TZ 7.3, 10.12). The
profile's label and the fingerprint of what was taken are in
``/health.details.config``.
"""

import json
import logging
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime
from functools import partial
from pathlib import Path

from fastapi import FastAPI
from pydantic import JsonValue
from starlette.types import ASGIApp

from app.agents.registry import Known, discover
from app.config import Settings
from app.configuration.loader import ActiveProfile, ConfigError, load
from app.database import at_head, database_url, make_engine, read_revision, script_head
from app.page import PageState, now
from app.page import router as page_router
from primer_report import Limits, PrimerReport, Seams

SERVICE = "velpay"

# The one edition of velpay and its modules, reported in /health. A service
# declares no editions in primer.yaml, so neither is read from the environment.
EDITION = "core"
MODULES: tuple[str, ...] = ()

# The largest request body the backend accepts, reported in /health.limits.
MAX_UPLOAD_MB = 1

# What velpay gives the product (primer.yaml provides): the seam names, each
# the name of a variable of env (contract for products 1.2).
PROVIDES = ("VELPAY_URL", "VELPAY_INVOICE_KEY", "VELPAY_API_KEY")


def requires_satisfied(settings: Settings) -> bool:
    """Both seams from the product came (primer.yaml requires).

    ``Settings`` refuses to start without either (both are required and
    checked for form), so a running backend reports ``true``.
    """
    return bool(settings.public_url) and bool(settings.product_origin)


logger = logging.getLogger(__name__)


def take_profile(settings: Settings, agents: Mapping[str, Known]) -> ActiveProfile:
    """The instance's profile from the package; ``ConfigError`` is logged
    with every problem (none carries a secret's value) and raised."""
    secrets: dict[str, object] = json.loads(
        settings.connection_secrets.get_secret_value()
    )
    try:
        return load(Path(settings.config_dir), settings.profile, secrets, agents)
    except ConfigError as refused:
        logger.error(
            "the configuration is refused: %d problems",
            len(refused.problems),
            extra={"event": "config.refused", "ctx": {"problems": refused.problems}},
        )
        raise


def create_app(
    settings: Settings | None = None,
    url: str | None = None,
    agents: Mapping[str, Known] | None = None,
    clock: Callable[[], datetime] = now,
) -> ASGIApp:
    """Build the app; settings and database URL default to the environment,
    the adapters to those of this build, the clock of a request to UTC now."""
    settings = settings or Settings()
    active = take_profile(settings, discover() if agents is None else agents)
    config: dict[str, JsonValue] = {
        "profile": active.label,
        "fingerprint": active.fingerprint,
    }
    engine = make_engine(url or database_url())
    head = script_head()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "migrations head %s",
            head,
            extra={
                "event": "app.started",
                "ctx": {"script_head": head, "config": config},
            },
        )
        yield
        await engine.dispose()

    app = FastAPI(title=SERVICE, lifespan=lifespan)
    app.state.page = PageState(
        engine=engine,
        secret=settings.invoice_key.get_secret_value().encode("utf-8"),
        active=active,
    )
    app.state.clock = clock
    app.include_router(page_router)
    report = PrimerReport(
        service=SERVICE,
        release=settings.release,
        commit=settings.commit,
        edition=EDITION,
        modules=list(MODULES),
        limits=Limits(max_upload_mb=MAX_UPLOAD_MB),
        seams=Seams(
            provides=list(PROVIDES), requires_satisfied=requires_satisfied(settings)
        ),
        db=partial(read_revision, engine),
        head_checks={"schema": at_head(head)},
        details=lambda: {"script_head": head, "config": config},
    )
    return report.install(app)
