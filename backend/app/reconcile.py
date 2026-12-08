"""The reconciliation and the terms (DM-260): one task of the app, a step
every ``STEP_S``.

* Invoices ``open`` whose ``exp`` has passed -> ``expired`` with
  ``invoice.expired`` (the invoice held, its status and ``exp`` checked again
  under the lock).
* Payments ``created`` or ``pending`` whose status has not changed for
  ``AFTER_S`` -- at most ``BATCH`` a step, the oldest first -- are asked of
  the agent, one ``status()`` each, through the boundary; the answer goes to
  ``app.settle.settle``, as a callback would. A lost callback does not lose
  the outcome (TZ 5.9). The agent's ``Unknown`` expires the attempt only
  after the connection's ``attempt.lifetime_s``; its ``pending`` keeps the
  payment in the reconciliation. A connection not available now (off,
  unhealthy) is not asked: its payments wait until it is back (TZ 10.9).

None of these numbers is a rule of money: they say how often velpay looks.
A failure of a step is logged (``reconcile.failed``, the kind of the error)
and the next step tries again.
"""

import asyncio
import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.boundary import ConnectionFailedError, Connections
from app.configuration.loader import ActiveProfile
from app.ledger import append_fact, transition
from app.settle import settle

logger = logging.getLogger(__name__)

STEP_S: Final = 30.0
AFTER_S: Final = 60
BATCH: Final = 50

_DUE_INVOICES = text(
    "SELECT id FROM invoices WHERE status = 'open' AND exp <= :now"
    " ORDER BY exp LIMIT :n"
)
_HOLD_INVOICE = text("SELECT key, status, exp FROM invoices WHERE id = :id FOR UPDATE")
_DUE_PAYMENTS = text(
    "SELECT id, connection FROM payments WHERE status IN ('created', 'pending')"
    " AND status_changed_at <= :before ORDER BY status_changed_at LIMIT :n"
)


class Reconciler:
    """The task of the reconciliation and the terms."""

    def __init__(
        self,
        engine: AsyncEngine,
        connections: Connections,
        active: ActiveProfile,
        clock: Callable[[], datetime],
    ) -> None:
        self._engine = engine
        self._connections = connections
        self._active = active
        self._clock = clock

    async def expire_invoices(self) -> int:
        """Every due invoice, one transaction each; how many expired."""
        now = self._clock()
        async with self._engine.connect() as conn:
            due = (
                (
                    await conn.execute(
                        _DUE_INVOICES, {"now": int(now.timestamp()), "n": BATCH}
                    )
                )
                .scalars()
                .all()
            )
        expired = 0
        for ident in due:
            async with self._engine.begin() as conn:
                row = (await conn.execute(_HOLD_INVOICE, {"id": ident})).one()
                if row.status != "open" or row.exp > int(now.timestamp()):
                    continue
                await transition(conn, "invoice", ident, ident, "open", "expired", now)
                await append_fact(conn, "invoice.expired", row.key, {}, now)
                expired += 1
        return expired

    async def reconcile(self) -> int:
        """Every due payment of an available connection asked once; how many
        outcomes were written."""
        now = self._clock()
        async with self._engine.connect() as conn:
            due = (
                await conn.execute(
                    _DUE_PAYMENTS,
                    {"before": now - timedelta(seconds=AFTER_S), "n": BATCH},
                )
            ).all()
        available = self._connections.available()
        written = 0
        for payment_id, connection in due:
            if connection not in available:
                continue
            written += await self._ask(payment_id, connection)
        return written

    async def _ask(self, payment_id: uuid.UUID, connection: str) -> int:
        try:
            answer = await self._connections.status(connection, payment_id)
        except ConnectionFailedError:
            return 0  # the boundary counted and logged it; asked again later
        lifetime = self._active.connections[connection].attempt.lifetime_s
        async with self._engine.begin() as conn:
            outcome = await settle(
                conn, payment_id, answer, connection, lifetime, self._clock()
            )
        if outcome == "mismatch":
            logger.error(
                "the agent's status of payment %s does not match it",
                payment_id,
                extra={
                    "event": "reconcile.mismatch",
                    "ctx": {"connection": connection, "payment": str(payment_id)},
                },
            )
        return 1 if outcome == "applied" else 0

    async def step(self) -> None:
        """One step: the terms of invoices, then the payments."""
        try:
            await self.expire_invoices()
            await self.reconcile()
        except Exception as error:  # logged; the next step tries again
            kind = type(error).__name__
            logger.warning(
                "a step of the reconciliation failed (%s)",
                kind,
                extra={"event": "reconcile.failed", "ctx": {"error": kind}},
            )

    async def run(self) -> None:
        """For ever, a step every ``STEP_S``."""
        while True:
            await self.step()
            await asyncio.sleep(STEP_S)
