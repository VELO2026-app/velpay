"""The profile the instance sees and its publication (DM-259).

``body()`` is the one builder of what the product is told of the profile:
``GET /v1/profile`` answers it and the fact ``profile.changed`` carries it
(contract 4.7, 5.2) -- one content, not two codes:

* ``currency`` -- the profile's;
* ``channels`` -- in the profile's order, those on an available connection
  (``Connections.available()``, DM-258) that take some amount of an invoice;
  each with its limits by the invoice's amount (``channel_limits``) and its
  fee as the package writes it;
* ``min``, ``max`` -- over those channels (``profile_limits``); both ``None``
  and ``channels`` empty when none is available (contract 4.7, v0.8);
* ``external_hosts`` -- the hosts the agents behind the channels shown
  declare (``AgentType.external_hosts``), sorted, each once.

``Publisher`` keeps the instance told. One rule for both occasions -- the
start and every change of the available channels (``on_change`` of the
boundary): build the body now -> its sha256 over the canonical JSON -> under
``FOR UPDATE`` of the row ``published``: the same hash -- nothing; another --
``profile.changed`` with the body and the new hash, in one transaction. The
order of locks is ``published -> feed`` (app/models.py).

One task writes: a change only marks the publication due and wakes it; the
body is built when it writes, so two quick changes give at most two facts
and the last is the picture of now, and a change undone before the write
gives none. A failure of the database is logged (``profile.publish_failed``,
the kind of the error) and the publication stays due: tried again every
second until it goes.
"""

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable, Collection, Mapping
from datetime import datetime

from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.registry import Known
from app.configuration.loader import ActiveProfile
from app.ledger import append_fact
from app.pricing import channel_limits, profile_limits
from app.waiting import woken_within

logger = logging.getLogger(__name__)

RETRY_S = 1.0
"""How long a due publication waits after a failure before it is tried
again."""

START_S = 5.0
"""How long the start waits for its publication before it lets the app serve
and leaves the rest to the task (the database may be down at the start)."""

_TAKE = text("SELECT body_hash FROM published FOR UPDATE")
_KEEP = text("UPDATE published SET body_hash = :hash")


def body(
    active: ActiveProfile, available: Collection[str], agents: Mapping[str, Known]
) -> dict[str, JsonValue]:
    """What the product is told of the profile now (contract 4.7)."""
    profile = active.profile
    channels: list[JsonValue] = []
    hosts: set[str] = set()
    for channel in profile.channels:
        if channel.connection not in available:
            continue
        limits = channel_limits(channel)
        if limits is None:
            continue
        channels.append(
            {
                "id": channel.id,
                "kind": channel.kind,
                "direction": channel.direction,
                "min": limits.min,
                "max": limits.max,
                "fee": {
                    "percent": channel.fee.percent,
                    "fixed": channel.fee.fixed,
                    "payer": channel.fee.payer,
                },
            }
        )
        agent = agents[active.connections[channel.connection].type].agent
        hosts.update(agent.external_hosts)
    summary = profile_limits(profile, available)
    return {
        "currency": profile.currency,
        "min": summary.min if summary is not None else None,
        "max": summary.max if summary is not None else None,
        "external_hosts": [*sorted(hosts)],
        "channels": channels,
    }


def body_hash(found: Mapping[str, JsonValue]) -> str:
    """The sha256 of the canonical JSON of a body: keys sorted, no spaces."""
    canonical = json.dumps(
        found, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class Publisher:
    """The one writer of ``profile.changed``."""

    def __init__(
        self,
        engine: AsyncEngine,
        build: Callable[[], dict[str, JsonValue]],
        clock: Callable[[], datetime],
    ) -> None:
        self._engine = engine
        self._build = build
        self._clock = clock
        self._due = True  # the start publishes
        self._wake = asyncio.Event()

    def poke(self) -> None:
        """The available channels changed: the publication is due (the
        boundary's ``on_change``; synchronous, it writes nothing itself)."""
        logger.info(
            "the available connections changed", extra={"event": "channels.changed"}
        )
        self._due = True
        self._wake.set()

    async def publish(self) -> bool:
        """The rule, once: whether a fact was written."""
        found = self._build()
        digest = body_hash(found)
        async with self._engine.begin() as conn:
            if (await conn.execute(_TAKE)).scalar_one() == digest:
                return False
            await append_fact(conn, "profile.changed", None, found, self._clock())
            await conn.execute(_KEEP, {"hash": digest})
        return True

    async def step(self) -> None:
        """A due publication, once; a failure leaves it due."""
        if not self._due:
            return
        self._due = False
        try:
            await self.publish()
        except Exception as error:  # logged and tried again, never swallowed
            self._due = True
            self._failed(type(error).__name__)

    def _failed(self, kind: str) -> None:
        logger.warning(
            "the profile is not published (%s)",
            kind,
            extra={"event": "profile.publish_failed", "ctx": {"error": kind}},
        )

    async def start(self) -> None:
        """The start's publication, waited for at most ``START_S``."""
        try:
            await asyncio.wait_for(self.step(), START_S)
        except TimeoutError:
            self._due = True
            self._failed("TimeoutError")

    async def run(self) -> None:
        """For ever: a due publication when woken, or every ``RETRY_S``
        while one is due."""
        while True:
            self._wake.clear()
            await self.step()
            if self._due:
                await woken_within(self._wake, RETRY_S)
            else:
                await self._wake.wait()
