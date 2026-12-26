"""The ASGI application: ``uvicorn --factory app.main:create_app``.

The factory returns the app inside the request-id middleware of
``primer_report`` (``PrimerReport.install``), not the ``FastAPI`` object.

The factory makes the one HTTP client of the adapters (no proxy read from
the environment, no redirect followed) and the boundary of the connections
(``app.agents.boundary``); the app's lifespan runs its monitor, which tries
unhealthy connections again, and closes the client. ``/health.details`` names
each connection's state; an unhealthy connection hides its channels from the
page but never makes ``/ready`` red (TZ 10.12).

``/v1`` of the product (``app.feed``): the feed of facts, its
acknowledgement and the profile. Before it serves, the lifespan publishes the
profile once (``app.profile.Publisher``: ``profile.changed`` when what the
product sees differs from what it was last told); the database may be down
then -- the publication's task tries again every second, and every change of
the available channels (the boundary's ``on_change``) makes it due again.

The payment (``app.payments``, ``app.settle``, ``app.reconcile``): the page
starts an attempt, the agent's callback and the reconciliation bring it to
its end through one function, and the same task of the lifespan expires
invoices and attempts by their terms.

The factory reads the configuration package before it returns
(``app.configuration``): a package of a wrong form, a label it does not
hold -- the factory raises, the server does not start and ``/ready`` is
never green (TZ 7.3, 10.12). The profile's label and the fingerprint of what
was taken are in ``/health.details.config``.

The secrets of the connections (DM-327, ``app.connection_secrets``) never
stop the start: read once, ``VELPAY_CONNECTION_SECRETS`` leaves the
environment of the process (``os.environ``) and the factory's ``Settings``;
each key lives only in the adapter of its connection. What was found --
not readable, keys extra, missing or of a wrong form -- is a line ``error``
each at every start and ``/health.details.secrets``, names alone; never a
check: a key in the wrong passport is a fault of security, not of payment,
and must not make ``/ready`` red nor fail a deploy. The tariffs of the
channels (DM-330, ``app.channel_tariffs``) the same way: a channel with no
tariff, or one of a wrong form, is not offered; each is a line ``error`` at
every start and ``/health.details.tariffs``, identifiers alone. Both are also
``/health.warnings`` (DM-339, protocol 1.19; ``app.admin_warnings``), with the
connections whose agent answers in a form unknown (DM-384), the readers of the
feed that push each other out (DM-415) and the requests to the page refused
over its bound (DM-419, ``app.page_limit``): lines for the server's
administrator, shown by the Panel, which change neither ``status``, ``checks``
nor ``/ready`` -- a machine before pridem v0.1.30 calls the field one too many
(the KNOWN CEILING there).

The page itself (``app.page_view``, DM-261) is served from the root, its
Brand read before the factory returns by the same reading as ``python -m
app.validate payments`` (``app.brand.read``): no ``VELPAY_PAYMENTS_DIR`` --
the neutral look; a directory of a wrong form never stops the start (DM-292,
contract 8.3): what is of the form is taken, each problem is a line of the
log (``brand.problem``, a warning) -- the check of the package (``accepts``)
stays strict. What was taken and how many problems -- in
``/health.details.brand``.

On a test server whose passport has an entry ``stand-<agent>`` among the
secrets of the connections, the root is the measurement page of that agent's
embedded form (``app.stand_page``, DM-368); anywhere else none of it is there.
"""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from functools import partial
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel, JsonValue, SecretStr
from starlette.types import ASGIApp

from app.admin_warnings import warnings_of
from app.agents.boundary import TIMEOUTS, Connections
from app.agents.interface import HttpClient, Stand
from app.agents.registry import Known, discover_stand
from app.attempt import router as attempt_router
from app.body_limit import BodyLimit, CloseOutside
from app.brand import NEUTRAL_BRAND, Brand
from app.brand import read as read_brand
from app.channel_tariffs import read as read_tariffs
from app.config import MAX_BODY_BYTES, Settings
from app.configuration.loader import ActiveProfile, ConfigError, load
from app.connection_secrets import read as read_secrets
from app.database import at_head, database_url, make_pool, read_revision, script_head
from app.feed import FeedState, Readers
from app.feed import install as install_feed
from app.frame_ancestors import read as read_ancestors
from app.page import router as page_router
from app.page_limit import PageLimit, PageLimits
from app.page_view import PageHeaders, PageView, read_page, read_refused
from app.page_view import router as page_view_router
from app.payments import router as payments_router
from app.profile import Publisher, body
from app.reconcile import Reconciler
from app.refusal_log import RefusalLog
from app.stand_invoice import TEST_ROLE
from app.stand_page import make as make_stand
from app.stand_page import router as stand_router
from app.stand_page import take as take_stand
from app.state import PageState, now
from primer_report import Limits, PrimerReport, Seams

SERVICE = "velpay"

# The one edition of velpay and its modules, reported in /health. A service
# declares no editions in primer.yaml, so neither is read from the environment.
EDITION = "core"
MODULES: tuple[str, ...] = ()

# limits.max_upload_mb of /health: a field of the machine's protocol, in whole
# MiB. velpay's own bound is MAX_BODY_BYTES (app.config, DM-316), in
# details.max_body_bytes; 64 KiB is no whole MiB, so this is that bound rounded
# up to one.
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


SECRETS_VARIABLE = "VELPAY_CONNECTION_SECRETS"


def take_profile(
    settings: Settings, agents: Mapping[str, Known], stand: Stand | None
) -> tuple[ActiveProfile, BaseModel | None]:
    """The instance's profile from the package, and the secrets of the
    measurement if it is on (``app.stand_page.take``, DM-368);
    ``ConfigError`` is logged with every problem (none carries a secret's
    value) and raised. What was found in the secrets of the connections is
    logged, each an ``error`` (DM-327)."""
    given = read_secrets(settings.connection_secrets.get_secret_value())
    entries, measured, malformed = take_stand(
        given.entries, settings.server_role, stand
    )
    tariffs = read_tariffs(settings.channel_tariffs)
    try:
        active = load(
            Path(settings.config_dir),
            settings.profile,
            entries,
            agents,
            tariffs=tariffs.entries,
            unreadable=given.unreadable,
            tariffs_unreadable=tariffs.unreadable,
        )
    except ConfigError as refused:
        logger.error(
            "the configuration is refused: %d problems",
            len(refused.problems),
            extra={"event": "config.refused", "ctx": {"problems": refused.problems}},
        )
        raise
    active.secrets.malformed.update(malformed)
    active.secrets.log()
    active.tariffs.log()
    return active, measured


def take_brand(settings: Settings) -> tuple[Brand, int]:
    """The Brand of ``VELPAY_PAYMENTS_DIR`` as it is, or the neutral one with
    no variable, and how many problems it has; each problem is logged
    (``brand.problem``) -- none stops the start."""
    if settings.payments_dir is None:
        return NEUTRAL_BRAND, 0
    brand, problems = read_brand(Path(settings.payments_dir))
    for problem in problems:
        logger.warning(
            "the Brand: %s",
            problem,
            extra={"event": "brand.problem", "ctx": {"problem": problem}},
        )
    return brand, len(problems)


def create_app(
    settings: Settings | None = None,
    url: str | None = None,
    agents: Mapping[str, Known] | None = None,
    clock: Callable[[], datetime] = now,
    stand: Stand | None = None,
) -> ASGIApp:
    """Build the app; settings and database URL default to the environment,
    the measurement to the one of this build, the clock of a request to UTC
    now. ``agents`` -- types of agents beside the package's own, none on a
    server (``app.configuration.loader.read_set``)."""
    settings = settings or Settings()
    stand = stand or discover_stand()
    active, measured = take_profile(settings, agents or {}, stand)
    # The keys live in the adapters alone from here (DM-327): neither the
    # environment of the process nor the factory's settings keep the text.
    os.environ.pop(SECRETS_VARIABLE, None)
    settings = settings.model_copy(update={"connection_secrets": SecretStr("")})
    brand, problems = take_brand(settings)
    framed = read_ancestors(settings.frame_ancestors)
    framed.log()
    index, document, files = read_page()
    taken: dict[str, JsonValue] = {
        "skin": brand.skin != NEUTRAL_BRAND.skin,
        "logo": brand.logo is not None,
        "languages": [*sorted(brand.texts)],
        "problems": problems,
    }
    config: dict[str, JsonValue] = {
        "profile": active.label,
        "fingerprint": active.fingerprint,
    }
    url = url or database_url()
    engine = make_pool(url)
    readers = Readers(url)
    head = script_head()
    client = HttpClient(
        trust_env=False, follow_redirects=False, timeout=max(TIMEOUTS.values())
    )
    publisher = Publisher(
        engine,
        lambda: body(active, connections.available(), active.agents),
        lambda: clock(),
    )
    connections = Connections(
        active.connections,
        active.adapters,
        active.agents,
        client,
        finishing=active.finishing,
        package=active.package,
        on_change=publisher.poke,
        raw=settings.server_role == TEST_ROLE,
    )
    reconciler = Reconciler(engine, connections, active, clock)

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
        await publisher.start()
        tasks = [
            asyncio.create_task(connections.monitor()),
            asyncio.create_task(publisher.run()),
            asyncio.create_task(reconciler.run()),
            asyncio.create_task(readers.run()),
        ]
        yield
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        await client.aclose()
        await engine.dispose()

    # No /openapi.json, /docs, /redoc: the route of pay leads into velpay
    # whole, and the schema would name the feed it keeps inside (DM-270).
    app = FastAPI(
        title=SERVICE,
        lifespan=lifespan,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    limits = PageLimits()
    app.state.page = PageState(
        engine=engine,
        secret=settings.invoice_key.get_secret_value().encode("utf-8"),
        active=active,
        connections=connections,
        public_url=settings.public_url,
        clock=clock,
        brand=brand,
        limits=limits,
    )
    app.include_router(page_router)
    app.include_router(payments_router)
    app.include_router(attempt_router)
    app.state.page_view = PageView(
        brand=brand,
        product_origin=settings.product_origin,
        extra_ancestors=framed.origins,
        connections=connections,
        index=index,
        files=files,
        document=document,
        forms=active.forms(),
    )
    if stand is not None and measured is not None:
        app.state.stand = make_stand(
            stand,
            measured,
            client,
            product_origin=settings.product_origin,
            extra_ancestors=framed.origins,
            public_url=settings.public_url,
        )
        app.include_router(stand_router)  # before the page's: the root is its
    app.include_router(page_view_router)
    # Innermost, right around the router: what is refused outside of it has a
    # line of its own (DM-424).
    app.add_middleware(RefusalLog)
    # Added next, so inside PageHeaders: a refusal by size has the page's
    # headers too (DM-316); both inside the middleware of the request id.
    app.add_middleware(BodyLimit, limit=MAX_BODY_BYTES)
    # Outside BodyLimit: a request over the bound of its address is refused
    # with nothing of its body read (DM-419).
    app.add_middleware(
        PageLimit,
        limits=limits,
        refused=read_refused(brand, settings.product_origin, framed.origins),
    )
    app.add_middleware(PageHeaders)
    install_feed(
        app,
        FeedState(
            engine=engine,
            key=settings.api_key.get_secret_value().encode("utf-8"),
            head=head,
            profile=lambda: body(active, connections.available(), active.agents),
            readers=readers,
        ),
    )
    # Outermost of the app's own: every answer to a request from outside --
    # the wall of the feed's too -- closes its connection (DM-316).
    app.add_middleware(CloseOutside)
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
        details=lambda: {
            "script_head": head,
            "config": config,
            "brand": taken,
            "connections": connections.details(),
            "secrets": active.secrets.details(),
            "tariffs": active.tariffs.details(),
            "ancestors": framed.details(),
            "max_body_bytes": MAX_BODY_BYTES,
        },
        warnings=lambda: warnings_of(
            active.secrets,
            active.tariffs,
            outcomes=connections.out_of_form("status"),
            keys=connections.key_refused(),
            creations=connections.out_of_form("create_payment"),
            ancestors_malformed=framed.malformed,
            readers_over=readers.released.over(),
            throttled=limits.throttled.over(),
        ),
    )
    return report.install(app)
