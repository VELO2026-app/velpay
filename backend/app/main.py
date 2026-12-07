"""The ASGI application: ``uvicorn --factory app.main:create_app``.

The factory returns the app inside the request-id middleware of
``primer_report`` (``PrimerReport.install``), not the ``FastAPI`` object.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial

from fastapi import FastAPI
from starlette.types import ASGIApp

from app.config import Settings
from app.database import at_head, database_url, make_engine, read_revision, script_head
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


def create_app(settings: Settings | None = None, url: str | None = None) -> ASGIApp:
    """Build the app; settings and database URL default to the environment."""
    settings = settings or Settings()
    engine = make_engine(url or database_url())
    head = script_head()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "migrations head %s",
            head,
            extra={"event": "app.started", "ctx": {"script_head": head}},
        )
        yield
        await engine.dispose()

    app = FastAPI(title=SERVICE, lifespan=lifespan)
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
        details=lambda: {"script_head": head},
    )
    return report.install(app)
