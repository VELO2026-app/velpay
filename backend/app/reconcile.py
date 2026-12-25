"""The reconciliation and the terms (DM-260): one task of the app.

Two clocks (DM-371). velpay's own work -- the terms of the invoices, the
connections let go, the counts of ``/health`` -- is done every
``OWN_STEP_S`` and calls no agent. The agent of a connection is asked by the
connection's own clock, ``reconcile`` of the package: its step comes once
``every_s`` has passed since the last one ended, and takes the payments whose
status has not changed for ``first_s``; the asks due are asked in the same
step. Each connection has its own cursors too: with one for all, the walk of
the others would run past the payments of a connection whose step has not
come. The clocks live in the memory of the task: after a restart every
connection is asked at once.

* Invoices ``open`` whose ``exp`` has passed -> ``expired`` with
  ``invoice.expired`` (the invoice held, its status and ``exp`` checked again
  under the lock).
* Payments ``created`` or ``pending`` whose status has not changed for
  its connection's ``first_s``, of a connection available now whose step has
  come -- at most ``BATCH`` of each connection a step --
  are asked of the agent, one ``status()`` each, through the boundary; the
  answer goes to ``app.settle.settle``, as a callback would. A lost callback
  does not lose the outcome (TZ 5.9). The agent's ``Unknown`` expires the
  attempt only after the connection's ``attempt.lifetime_s``; its
  ``pending`` keeps the payment in the reconciliation. An offered connection
  not available now (unhealthy) is not asked: its payments wait until it is
  back (TZ 10.9). The moment each payment is asked goes to ``settle`` with
  its answer (``asked_at``, DM-288): an ``approved`` that finds the payment
  at an unpaid end written after the question -- a callback of a refund
  came between -- is an old picture and writes nothing
  (``reconcile.stale``); a late payment that is real is found by the asks
  of the payment (below). A finishing one (DM-285)
  -- switched off, or no longer named by the profile, its secrets still
  given (TZ 10.10) -- is asked as an available one is, its odd orders too:
  the switch stops new payments, the started ones are finished.
* Payments started on a connection with no adapter -- switched off or gone
  from the package with its secrets taken away -- nobody can finish. Started
  is ``created`` or ``pending``, or an ask open (DM-332: a payment at an
  unpaid end whose agent velpay must still ask; a paid one has none, every
  ask ends with ``approved``). They are counted by connection every step,
  each payment once, with the age of the oldest by the clock of the
  reconciliation from its ``created_at`` (``oldest_s``; below zero if the
  clock went back -- shown as it is, no amount); the count and the age go to
  ``/health`` (``Connections.finished_by_nobody``: ``stranded``,
  ``stranded_oldest_s``) and to the log (``reconcile.stranded``, an error)
  on the first step and at most once in ``STRANDED_LOG_S`` for each
  connection. None of them is closed by a term (TZ 10.9: none is closed
  unpaid without the agent's last answer): they stay as they are, and the
  first step of a process whose start gives the connection an adapter again
  -- its secrets back, offered or finishing -- asks them (the payments and
  the asks of the walk) and settles the answers. A known limit: within one
  process the count of a connection never falls -- an adapter comes back
  only with a start, and nothing else ends such a payment -- so no line
  says it is over; ``/health`` drops the connection's ``stranded`` and the
  new process logs no ``reconcile.stranded`` for it.

* The finishing connections with no payment started -- none ``created`` or
  ``pending``, no ask open (DM-319: an ask is the agent still to be asked) --
  are let go, first of every step (DM-327, ``let_go``): the adapter and the
  key in it leave the memory; a key of a connection the profile does not
  name is ``extra`` -- a line ``error`` and ``details.secrets`` -- one the
  profile names, switched off, is no alarm (TZ 10.10). The first step that
  reaches the database lets go of those of the start; any later one, of a
  connection whose last payment ended while the process ran. Until the
  database answers the keys stay: nothing is guessed.

* The asks of payments at an unpaid end (DM-319, migration 0006) -- a signed
  success not confirmed at once (``callback``), one more question after
  every unpaid end (``control``) -- open and due, of a connection available
  now or finishing and not resting whose step has come, at most ``BATCH`` of
  each connection a step in the order of ``(due_at, id)`` with a cursor of
  their own (``_DUE_ASKS``), after the payments of the walk and with the same
  connections down: each payment
  once, asked as the others and settled with the moment it was asked -- an
  answer understood ends its asks (``app.settle``), any other leaves them
  for the next round. The agent does not send a callback again (TZ 13.2):
  this is how a late payment is never lost. Their number by connection, due
  and open, goes to ``/health`` (``confirm``, ``Connections.asks_due``) on
  every step, from the database -- a restart loses nothing.

The walk is fair (DM-278): the connection is a condition of the query, never
a filter after its ``LIMIT`` -- payments of one connection do not take the
places of another's; and a cursor on ``(status_changed_at, id)`` for each
connection, kept by the task (one process, DM-258), moves
on from the last payment asked, so a payment the agent keeps ``pending``
does not hold the first places for ever. A step that finds
fewer than ``BATCH`` of a connection starts its next from the beginning.

An answer of one order not of the agent's form (``OrderOdd``, DM-281) is
not an error of the connection: the step collects them, asks the
connection's ``probe`` once for all of them (``odd_is_the_order``) and, if
the agent answers as itself, settles each as ``OrderOdd``; if not, the
format changed, and the boundary counted it. An odd answer closes no payment
(DM-314, which took back the end of DM-282: TZ 10.9, none is closed unpaid
without the agent's last answer understood). Within its term the order is
left and logged (``reconcile.order_odd``); past it, it is ``overdue``: left,
asked on every round, logged as an error (``reconcile.order_odd_overdue``),
each at most once in ``ODD_LOG_S``, and counted by connection for
``/health`` (``odd``, ``Connections.odd_overdue``). The count lives in the
memory of the task: a payment enters it with an odd answer past its term
and leaves it with any other answer or when it is no longer ``created`` nor
``pending``; after a restart it is empty until the round asks the payment
again -- the rule itself is ``settle``'s, of each fresh answer. The moment
an odd order was last logged lives there too and leaves it the same way
(DM-334): with an answer understood, or once the payment is no longer
started -- neither ``created`` nor ``pending``, no ask open: an unpaid end
with an ask open is asked on, and its odd answer is logged at most once in
``ODD_LOG_S`` as any. Ended by a callback, out of the task, it is seen by
the next step (``overdue``); nothing of a payment no longer started stays.

An answer understood may be wrong in the same way on every round: not the
payment's (``reconcile.mismatch``), or "no such order" after a signed success
(``payment.ask_contradicted``, ``app.settle``). Each is an error, written the
first time and then at most once in ``ODD_LOG_S`` for a payment (DM-413); each
has its own moment -- one does not silence the other, nor an odd answer
either. It is forgotten with an answer understood that is not wrong in that
way, so the next time is the first again, and once the payment is no longer
started; an answer that says nothing of the order leaves it.

A payment whose agent knows its orders by its own id alone
(``repeats_creation``), with none kept -- the answer to its creation never
came, or the database failed before it was written -- is asked in two steps
(DM-370): the creation is repeated with the same key and the same request
(``app.ledger.request_of``, ``Connections.repeat``), and then

* an id -- kept at the payment under its locks, and the agent asked by it at
  once, as any;
* ``Unknown`` -- the agent refused to create it, so it has no such order:
  settled as any ``Unknown`` -- kept within the term, closed past it. It is
  the agent's answer (TZ 10.9), and nobody could have paid: with no action
  kept the page never got a form;
* no answer, an error of the agent, an answer that says neither, an id
  another payment has (``payment.agent_order_taken``, an error), a payment
  with no request kept -- nothing is known of the order (``NotAsked``,
  DM-369): no ``probe``, nothing is closed, the next round repeats. Only no
  answer at all takes the connection down for the step: an error the agent
  keeps under the key is not the agent down.

Such a payment is left as an odd one is -- logged at most once in ``ODD_LOG_S``
(``reconcile.not_asked``, past its term an error
``reconcile.not_asked_overdue``) and counted past its term in the same
``odd``. The id is read right before each question, never with the batch: a
page may have written it since.

A failure is one item's (DM-278): of one payment or one invoice, it is
logged (``reconcile.failed``, the kind of the error and the item) and the
step goes on with the next; a failure of the step itself is logged the same
way and the next step tries again.

An answer to ``status`` that cannot be read at all (DM-384,
``ConnectionFailedError.unread``) -- a 4xx, no JSON -- is of its order as far
as anybody knows: the payment is left and the step goes on with the next.
Were the connection taken down by it, one strange order would cost the
others a step.

An agent down holds no step (DM-290). A call of a connection that fails in a
step in any other way -- no answer to ``status``, 5xx, 429, our key not taken
(401, 403) -- takes the connection down for the rest of the step: its other
payments of the step are not asked and its odd orders not probed; the other
connections' payments are asked as before. The cursor is set by the whole batch
before any question, so the payments left are asked on the next round of the
walk -- none is lost. Between steps an offered connection has its health (the
boundary counts the failure; unhealthy, it leaves ``available()`` until
``probe_due`` brings it back). A finishing one has none (DM-285): it rests
instead -- not taken by the query until its connection's ``health.retry_s`` has
passed by the clock of the reconciliation, after a failed ``status`` or a
failed ``probe`` alike; then it is asked again, and its payments are finished
when its agent is back. The rest lives in the memory of the task: no health
counted, nothing in ``/health``, no ``profile.changed``; after a restart the
connection is asked at once, once. A known limit (DM-334): one call of
``status`` (or ``probe``) for each finishing connection still down, at the
first step after each start, as long as its timeout; then it rests again.
Keeping the rest in the database would be a table and a writer for that one
call.

The order a connection went down on does not hold the others (DM-393): one
order the agent always fails on -- 5xx, a timeout -- would be the first of
every step and the only one asked. It is put off (``_put_off``): asked last in
the steps after, behind the other payments, the asks and the probe of the odd
orders; failing again, behind the others put off. Any answer that comes back
as one takes it off. The step still ends at the first failure, so an agent
down gets one call a step, whatever orders it has; each step it fails puts
one order more to the end, and the orders it answers are asked before them.
Offered or finishing alike: an offered connection counts one failure a step
as before, and is unhealthy after as many when its agent is down -- but an
answer of another order takes the count back, so one order no longer hides
its channel; it is seen in the log alone, unless our key was refused on it
(``Connections.key_refused``, DM-399). The orders put off live in the
memory of the task and leave it once no longer started (``overdue``); after a
restart such an order is first once more, for one step.

None of these numbers is a rule of money: they say how often velpay looks.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.boundary import ConnectionFailedError, Connections, Stranded
from app.agents.interface import NotAsked, OrderOdd, Unknown
from app.configuration.loader import ActiveProfile
from app.ledger import (
    agent_order_of,
    append_fact,
    keep_agent_order,
    request_of,
    transition,
)
from app.settle import Settled, log_contradicted, settle

logger = logging.getLogger(__name__)

OWN_STEP_S: Final = 30.0
"""Seconds between the steps of velpay's own work: no agent is called by it."""
BATCH: Final = 50
"""The payments, and the asks, of one connection a step takes at most."""
LEAST_S: Final = 1.0
"""The least pause between two steps of the task."""

_DUE_INVOICES = text(
    "SELECT id FROM invoices WHERE status = 'open' AND exp <= :now"
    " ORDER BY exp LIMIT :n"
)
_HOLD_INVOICE = text("SELECT key, status, exp FROM invoices WHERE id = :id FOR UPDATE")
_DUE_PAYMENTS = text(
    "SELECT id, connection, status_changed_at FROM payments"
    " WHERE status IN ('created', 'pending') AND status_changed_at <= :before"
    " AND connection = ANY(:available)"
    " AND (status_changed_at, id) > (:after_at, :after_id)"
    " ORDER BY status_changed_at, id LIMIT :n"
)
_START: Final = (datetime.min.replace(tzinfo=UTC), uuid.UUID(int=0))
"""The cursor before every payment."""
ODD_LOG_S: Final = 3600
"""An odd order is logged at most once in this many seconds (DM-281): the
walk asks it again every round, and the log is for a person, not a counter."""
_STRANDED = text(
    "SELECT connection, count(*) AS n, min(created_at) AS oldest FROM ("
    " SELECT id, connection, created_at FROM payments"
    " WHERE status IN ('created', 'pending') AND NOT (connection = ANY(:adapters))"
    " UNION"
    " SELECT p.id, p.connection, p.created_at FROM payment_asks a"
    " JOIN payments p ON p.id = a.payment_id"
    " WHERE a.ended_at IS NULL AND NOT (p.connection = ANY(:adapters))"
    ") started GROUP BY connection ORDER BY connection"
)
"""The payments started on connections with no adapter (DM-332): ``created``
or ``pending``, or an ask open -- each payment once -- by connection, their
number and the ``created_at`` of the oldest; one statement, one snapshot."""
_STARTED_BY_CONNECTION = text(
    "SELECT connection FROM payments"
    " WHERE status IN ('created', 'pending') AND connection = ANY(:finishing)"
    " UNION"
    " SELECT p.connection FROM payment_asks a JOIN payments p ON p.id = a.payment_id"
    " WHERE a.ended_at IS NULL AND p.connection = ANY(:finishing)"
)
"""The finishing connections with a payment started: ``created`` or
``pending``, or an ask open (DM-327) -- one statement, one snapshot."""
_DUE_ASKS = text(
    "SELECT a.payment_id, p.connection, a.due_at, a.id FROM payment_asks a"
    " JOIN payments p ON p.id = a.payment_id"
    " WHERE a.ended_at IS NULL AND a.due_at <= :now"
    " AND p.connection = ANY(:available)"
    " AND (a.due_at, a.id) > (:after_at, :after_id)"
    " ORDER BY a.due_at, a.id LIMIT :n"
)
_ASKS_DUE = text(
    "SELECT p.connection, count(*) AS n FROM payment_asks a"
    " JOIN payments p ON p.id = a.payment_id"
    " WHERE a.ended_at IS NULL AND a.due_at <= :now"
    " GROUP BY p.connection ORDER BY p.connection"
)
_ASK_START: Final = (datetime.min.replace(tzinfo=UTC), 0)
"""The cursor of the asks before every ask."""
_STARTED = text(
    "SELECT p.id, p.status IN ('created', 'pending') AS live, EXISTS ("
    " SELECT 1 FROM payment_asks a WHERE a.payment_id = p.id"
    " AND a.ended_at IS NULL AND a.due_at <= :now) AS due FROM payments p"
    " WHERE p.id = ANY(:ids) AND (p.status IN ('created', 'pending') OR EXISTS ("
    " SELECT 1 FROM payment_asks a WHERE a.payment_id = p.id AND a.ended_at IS NULL))"
)
"""Of the payments ``ids``, those still started (DM-334): ``created`` or
``pending`` (``live``), or an ask open -- the one notion of
``_STRANDED`` and ``_STARTED_BY_CONNECTION``; ``due`` -- an ask open and due
by ``now`` (DM-399)."""
STRANDED_LOG_S: Final = 3600
"""Payments nobody can finish are logged at most once in this many seconds for
each connection (DM-285): every step counts them, the log is for a person."""


_LEFT: Final[dict[type[OrderOdd | NotAsked], tuple[str, str, str]]] = {
    OrderOdd: (
        "reconcile.order_odd",
        "the agent's status of payment %s is not of its form",
        "payment %s, odd at the agent past its term, is not closed",
    ),
    NotAsked: (
        "reconcile.not_asked",
        "payment %s has no id of the agent's order to ask it by",
        "payment %s, with no id of the agent's order past its term, is not closed",
    ),
}
"""The event and the lines of an answer that closes no payment: within the
order's term, and past it (``<event>_overdue``)."""


def _failed(error: Exception, item: str | None = None, ident: object = None) -> None:
    """``reconcile.failed``: the kind of the error, and the item it was of."""
    kind = type(error).__name__
    ctx: dict[str, str] = {"error": kind}
    if item is not None:
        ctx[item] = str(ident)
    logger.warning(
        "a step of the reconciliation failed (%s)",
        kind,
        extra={"event": "reconcile.failed", "ctx": ctx},
    )


def _log_mismatch(payment_id: uuid.UUID, connection: str) -> None:
    logger.error(
        "the agent's status of payment %s does not match it",
        payment_id,
        extra={
            "event": "reconcile.mismatch",
            "ctx": {"connection": connection, "payment": str(payment_id)},
        },
    )


_WRONG: Final[Mapping[Settled, Callable[[uuid.UUID, str], None]]] = {
    "mismatch": _log_mismatch,
    "contradicted": log_contradicted,
}
"""The outcomes a round may find again and again, and the line of each."""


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
        self._asked: dict[str, datetime] = {}
        """When the last step of a connection ended, by the clock of the
        reconciliation (DM-371)."""
        self._cursors: dict[str, tuple[datetime, uuid.UUID]] = {}
        self._odd_logged: dict[uuid.UUID, float] = {}
        self._wrong_logged: dict[tuple[uuid.UUID, Settled], float] = {}
        """A payment and the outcome of ``_WRONG`` -> when its line was last
        written (DM-413)."""
        self._overdue: dict[uuid.UUID, str] = {}
        """A payment whose last answer, past its term, was odd -> its
        connection (DM-314)."""
        self._stranded_logged: dict[str, float] = {}
        self._rest: dict[str, datetime] = {}
        """A finishing connection whose agent failed -> until when it rests
        (DM-290)."""
        self._ask_cursors: dict[str, tuple[datetime, int]] = {}
        self._put_off: dict[uuid.UUID, str] = {}
        """The orders a connection went down on -> the connection, the last
        failed last: asked last in a step (DM-393)."""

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
            try:
                expired += await self._expire(ident, now)
            except Exception as error:  # one invoice's failure: the next goes on
                _failed(error, "invoice", ident)
        return expired

    async def _expire(self, ident: uuid.UUID, now: datetime) -> int:
        async with self._engine.begin() as conn:
            row = (await conn.execute(_HOLD_INVOICE, {"id": ident})).one()
            if row.status != "open" or row.exp > int(now.timestamp()):
                return 0
            await transition(conn, "invoice", ident, ident, "open", "expired", now)
            await append_fact(conn, "invoice.expired", row.key, {}, now)
        return 1

    def _left_s(self, connection: str, now: datetime) -> float:
        """Seconds until the step of a connection, 0 -- it has come: none
        before, ``every_s`` past the end of the last, or the clock gone back
        behind it (a step late asks nobody; one too many costs a question)."""
        last = self._asked.get(connection)
        if last is None or now < last:
            return 0.0
        every_s = self._active.connection(connection).reconcile.every_s
        return max(0.0, every_s - (now - last).total_seconds())

    def _asks_now(self) -> set[str]:
        """The connections whose agent may be asked: available, or finishing
        and not resting."""
        finishing = self._connections.finishing() - self._rest.keys()
        return {*self._connections.available(), *finishing}

    async def reconcile(self) -> int:
        """A step of every connection whose moment has come: its next
        ``BATCH`` due payments after its cursor, each asked once, then its
        asks; how many outcomes were written."""
        now = self._clock()
        for ident in [i for i, until in self._rest.items() if until <= now]:
            del self._rest[ident]
        come = sorted(i for i in self._asks_now() if self._left_s(i, now) == 0)
        if not come:
            return 0
        try:
            return await self._step_of(come, now)
        finally:  # a step that failed waits for its next moment too
            self._asked.update(dict.fromkeys(come, self._clock()))

    async def _step_of(self, come: list[str], now: datetime) -> int:
        """The payments and the asks of the connections ``come``. The cursors
        move once every query has answered: a database failing between two
        leaves no payment out of the walk."""
        due: list[tuple[uuid.UUID, str]] = []
        cursors: dict[str, tuple[datetime, uuid.UUID]] = {}
        async with self._engine.connect() as conn:
            for connection in come:
                first_s = self._active.connection(connection).reconcile.first_s
                after_at, after_id = self._cursors.get(connection, _START)
                rows = (
                    await conn.execute(
                        _DUE_PAYMENTS,
                        {
                            "before": now - timedelta(seconds=first_s),
                            "available": [connection],
                            "after_at": after_at,
                            "after_id": after_id,
                            "n": BATCH,
                        },
                    )
                ).all()
                cursors[connection] = (
                    (rows[-1][2], rows[-1][0]) if len(rows) == BATCH else _START
                )
                due += [(payment_id, connection) for payment_id, _, _ in rows]
        self._cursors.update(cursors)
        odd: dict[str, list[uuid.UUID]] = {}
        down: set[str] = set()
        written = await self._each(self._not_put_off(due), down, odd)
        asks = await self._asks(now, come)
        written += await self._each(self._not_put_off(asks), down, odd)
        for connection, orders in sorted(odd.items()):
            if connection not in down and not await self._odd(connection, orders):
                down.add(connection)
        taken = dict([*due, *asks])
        last = [(i, taken[i]) for i in self._put_off if i in taken]
        odd_last: dict[str, list[uuid.UUID]] = {}
        written += await self._each(last, down, odd_last)
        for connection, orders in sorted(odd_last.items()):
            if connection not in down:
                await self._odd(connection, orders, probed=connection in odd)
        return written

    def _not_put_off(
        self, due: list[tuple[uuid.UUID, str]]
    ) -> list[tuple[uuid.UUID, str]]:
        return [order for order in due if order[0] not in self._put_off]

    async def _each(
        self,
        due: list[tuple[uuid.UUID, str]],
        down: set[str],
        odd: dict[str, list[uuid.UUID]],
    ) -> int:
        """The payments ``due``, each asked once, those of the connections
        ``down`` skipped -- asked again on the next round; how many outcomes
        were written. A failure takes its connection down and puts the order
        off (DM-393); an odd answer goes to ``odd``."""
        written = 0
        asked: set[uuid.UUID] = set()
        for payment_id, connection in due:
            if connection in down or payment_id in asked:
                continue
            asked.add(payment_id)
            try:
                found = await self._ask(payment_id, connection)
            except ConnectionFailedError as failed:
                # the boundary counted (an offered one) and logged it
                if failed.unread:
                    continue  # this order's answer alone (DM-384)
                down.add(connection)
                self._rest_finishing(connection)
                self._put_off.pop(payment_id, None)
                self._put_off[payment_id] = connection  # behind the others
                continue
            except Exception as error:  # one payment's failure: the next goes on
                _failed(error, "payment", payment_id)
                continue
            self._put_off.pop(payment_id, None)
            if found is None:
                odd.setdefault(connection, []).append(payment_id)
            else:
                written += found
        return written

    async def _asks(
        self, now: datetime, come: list[str]
    ) -> list[tuple[uuid.UUID, str]]:
        """The payments of the next ``BATCH`` open asks due of each
        connection after its cursor (DM-319)."""
        due: list[tuple[uuid.UUID, str]] = []
        cursors: dict[str, tuple[datetime, int]] = {}
        async with self._engine.connect() as conn:
            for connection in come:
                after_at, after_id = self._ask_cursors.get(connection, _ASK_START)
                rows = (
                    await conn.execute(
                        _DUE_ASKS,
                        {
                            "now": now,
                            "available": [connection],
                            "after_at": after_at,
                            "after_id": after_id,
                            "n": BATCH,
                        },
                    )
                ).all()
                cursors[connection] = (
                    (rows[-1][2], rows[-1][3]) if len(rows) == BATCH else _ASK_START
                )
                due += [(payment_id, connection) for payment_id, _, _, _ in rows]
        self._ask_cursors.update(cursors)
        return due

    async def asks_due(self) -> dict[str, int]:
        """The open asks due by connection, to ``/health`` (DM-319)."""
        async with self._engine.connect() as conn:
            rows = (await conn.execute(_ASKS_DUE, {"now": self._clock()})).all()
        found = {connection: int(n) for connection, n in rows}
        self._connections.asks_due(found)
        return found

    def _rest_finishing(self, connection: str) -> None:
        """A finishing connection whose call failed is not asked again until
        its ``health.retry_s`` has passed by the clock of the reconciliation
        (DM-290); an offered one has its health for that (``probe_due``)."""
        if connection in self._connections.finishing():
            retry_s = self._active.connection(connection).health.retry_s
            self._rest[connection] = self._clock() + timedelta(seconds=retry_s)

    async def _odd(
        self, connection: str, orders: list[uuid.UUID], *, probed: bool = False
    ) -> bool:
        """The odd answers of one connection in this step: one ``probe``
        (``odd_is_the_order``). The agent answers as itself -- the odd answers
        are of their orders: each goes to ``settle`` as ``OrderOdd``, is left
        as it is and logged at most once in ``ODD_LOG_S`` --
        ``reconcile.order_odd`` within its term, ``reconcile.order_odd_overdue``
        past it, then counted (DM-314). The probe is not in form -- the agent changed
        its format, the boundary counted it; nothing of the orders is touched
        or logged here: an odd answer then says nothing of its order; false -- the
        connection is down for the rest of the step. ``probed`` -- the agent
        answered as itself in this step already: no second ``probe``."""
        try:
            if not probed and not await self._connections.odd_is_the_order(connection):
                self._rest_finishing(connection)
                return False
        except Exception as error:  # the step goes on with the next connection
            _failed(error)
            return False
        for payment_id in orders:
            try:
                await self._left(OrderOdd(payment_id=payment_id), connection)
            except Exception as error:  # one payment's failure: the next goes on
                _failed(error, "payment", payment_id)
        return True

    async def _left(self, answer: OrderOdd | NotAsked, connection: str) -> None:
        """An answer that closes no payment (DM-314, DM-369): settled, counted
        past the term, its line at most once in ``ODD_LOG_S``."""
        payment_id = answer.payment_id
        async with self._engine.begin() as conn:
            outcome = await settle(
                conn,
                payment_id,
                answer,
                connection,
                self._active.connection(connection).attempt.lifetime_s,
                self._clock(),
            )
        overdue = outcome == "overdue"
        if overdue:
            self._overdue[payment_id] = connection
        else:
            self._overdue.pop(payment_id, None)
        if not self._says(payment_id):
            return
        self._odd_logged[payment_id] = time.monotonic()
        event, message, late = _LEFT[type(answer)]
        logger.log(
            logging.ERROR if overdue else logging.WARNING,
            late if overdue else message,
            payment_id,
            extra={
                "event": f"{event}_overdue" if overdue else event,
                "ctx": {"connection": connection, "payment": str(payment_id)},
            },
        )

    async def _ask(self, payment_id: uuid.UUID, connection: str) -> int | None:
        """How many outcomes the answer wrote (0 or 1); ``None`` for an answer
        of the order not of the agent's form (``OrderOdd``): nothing written,
        the step tells it from a format changed; an agent not asked
        (``NotAsked``) is settled here, no ``probe``; an id lost is asked for
        first (``_repeated``). A failed call raises
        ``ConnectionFailedError``: the step takes the connection down."""
        asked_at = self._clock()
        async with self._engine.connect() as conn:
            order = await agent_order_of(conn, payment_id)
        found = (
            await self._repeated(payment_id, connection)
            if order is None and self._connections.repeats(connection)
            else order
        )
        if isinstance(found, NotAsked):
            await self._left(found, connection)
            return 0
        answer = (
            found
            if isinstance(found, Unknown)
            else await self._connections.status(connection, payment_id, found)
        )
        if isinstance(answer, OrderOdd):
            return None
        if isinstance(answer, NotAsked):
            await self._left(answer, connection)
            return 0
        self._overdue.pop(payment_id, None)  # an answer understood (DM-314)
        self._odd_logged.pop(payment_id, None)  # and its line with it (DM-334)
        lifetime = self._active.connection(connection).attempt.lifetime_s
        async with self._engine.begin() as conn:
            outcome = await settle(
                conn,
                payment_id,
                answer,
                connection,
                lifetime,
                self._clock(),
                asked_at=asked_at,
            )
        if outcome == "confirm":
            logger.warning(
                "the agent's status of payment %s is older than its end",
                payment_id,
                extra={
                    "event": "reconcile.stale",
                    "ctx": {"connection": connection, "payment": str(payment_id)},
                },
            )
        for wrong in _WRONG:
            if outcome != wrong:
                self._wrong_logged.pop((payment_id, wrong), None)
            elif self._due(self._wrong_logged.get((payment_id, wrong))):
                self._wrong_logged[payment_id, wrong] = time.monotonic()
                _WRONG[wrong](payment_id, connection)
        return 1 if outcome == "applied" else 0

    async def _repeated(
        self, payment_id: uuid.UUID, connection: str
    ) -> str | Unknown | NotAsked:
        """The creation of a payment with no id of the agent's repeated
        (DM-370, the module's docstring): the id, kept; ``Unknown``; or
        ``NotAsked`` -- nothing learnt of the order. No answer at all raises
        ``ConnectionFailedError``, the payment left first."""
        nothing = NotAsked(payment_id=payment_id)
        async with self._engine.connect() as conn:
            request = await request_of(conn, payment_id)
        if request is None:
            return nothing
        try:
            answer = await self._connections.repeat(connection, request)
        except ConnectionFailedError as failed:
            if failed.answered:
                return nothing
            await self._left(nothing, connection)
            raise
        if isinstance(answer, Unknown):
            return answer
        if isinstance(answer, OrderOdd):
            return nothing
        async with self._engine.begin() as conn:
            known = await keep_agent_order(conn, payment_id, answer.agent_order)
        if known is None:
            if self._says(payment_id):
                logger.error(
                    "the agent gave payment %s the order of another payment",
                    payment_id,
                    extra={
                        "event": "payment.agent_order_taken",
                        "ctx": {
                            "connection": connection,
                            "payment": str(payment_id),
                            "agent_order": answer.agent_order,
                        },
                    },
                )
            return nothing
        return known

    def _says(self, payment_id: uuid.UUID) -> bool:
        """Whether an order left may be logged now: at most once in
        ``ODD_LOG_S``."""
        return self._due(self._odd_logged.get(payment_id))

    @staticmethod
    def _due(last: float | None) -> bool:
        return last is None or time.monotonic() - last >= ODD_LOG_S

    async def stranded(self) -> dict[str, Stranded]:
        """The payments started on connections with no adapter, by connection,
        with the age of the oldest (DM-332): to ``/health``, and to the log on
        the first step and at most once in ``STRANDED_LOG_S`` for each
        connection."""
        adapters = sorted(self._active.adapters)
        now_at = self._clock()
        async with self._engine.connect() as conn:
            rows = (await conn.execute(_STRANDED, {"adapters": adapters})).all()
        found = {
            connection: Stranded(
                payments=int(n), oldest_s=int((now_at - oldest).total_seconds())
            )
            for connection, n, oldest in rows
        }
        self._connections.finished_by_nobody(found)
        now = time.monotonic()
        for connection in [*self._stranded_logged]:
            if connection not in found:
                del self._stranded_logged[connection]
        for connection, counted in found.items():
            last = self._stranded_logged.get(connection)
            if last is not None and now - last < STRANDED_LOG_S:
                continue
            self._stranded_logged[connection] = now
            logger.error(
                "%d payments started on %s cannot be finished: no adapter;"
                " the oldest started %d s ago",
                counted.payments,
                connection,
                counted.oldest_s,
                extra={
                    "event": "reconcile.stranded",
                    "ctx": {
                        "connection": connection,
                        "payments": counted.payments,
                        "oldest_s": counted.oldest_s,
                    },
                },
            )
        return found

    async def overdue(self) -> dict[str, int]:
        """The payments past their term whose last answer was odd, by
        connection, to ``/health`` (DM-314): those no longer ``created`` nor
        ``pending`` -- a callback ended them -- leave the count first; the
        odd orders logged leave the memory of their lines, and the orders put
        off theirs (DM-393), once no longer started -- neither ``created`` nor
        ``pending``, no ask open (DM-334: an ask is asked on, its odd answer
        logged at most once in ``ODD_LOG_S`` as any); the lines of an answer
        wrong on every round go with them (DM-413). The orders our key was
        refused on are told to the boundary once there is nothing to ask of
        them now -- neither, and no ask due (DM-399): one due in a day would
        hold the alarm that day."""
        refused = self._connections.refused_orders()
        wrong = {payment_id for payment_id, _ in self._wrong_logged}
        kept = {
            *self._overdue,
            *self._odd_logged,
            *self._put_off,
            *refused,
            *wrong,
        }
        if kept:
            async with self._engine.connect() as conn:
                given = {"ids": sorted(kept), "now": self._clock()}
                rows = (await conn.execute(_STARTED, given)).all()
            started = {payment_id for payment_id, _, _ in rows}
            live = {payment_id for payment_id, is_live, _ in rows if is_live}
            due = {payment_id for payment_id, _, is_due in rows if is_due}
            self._connections.asked_no_more(refused - live - due)
            for payment_id in kept - live:
                self._overdue.pop(payment_id, None)
            for payment_id in kept - started:
                self._odd_logged.pop(payment_id, None)
                self._put_off.pop(payment_id, None)
                for outcome in _WRONG:
                    self._wrong_logged.pop((payment_id, outcome), None)
        found: dict[str, int] = {}
        for connection in self._overdue.values():
            found[connection] = found.get(connection, 0) + 1
        self._connections.odd_overdue(found)
        return found

    async def let_go(self) -> list[str]:
        """The finishing connections with no payment started, let go (DM-327,
        the module's docstring); their identifiers."""
        finishing = sorted(self._connections.finishing())
        if not finishing:
            return []
        async with self._engine.connect() as conn:
            rows = await conn.execute(_STARTED_BY_CONNECTION, {"finishing": finishing})
            started = set(rows.scalars().all())
        gone = [ident for ident in finishing if ident not in started]
        for ident in gone:
            self._connections.let_go(ident)
            self._active.let_go(ident)
        return gone

    async def step(self, own: bool = True) -> None:
        """One step: the finishing connections with nothing started let go,
        the terms of invoices, the payments and the asks of the connections
        whose moment has come, the payments nobody can finish, the odd ones
        past their term, then the asks due; without ``own`` -- the
        connections alone."""
        try:
            if own:
                await self.let_go()
                await self.expire_invoices()
            await self.reconcile()
            if own:
                await self.stranded()
                await self.overdue()
                await self.asks_due()
        except Exception as error:  # logged; the next step tries again
            _failed(error)

    def _wait_s(self, own_s: float) -> float:
        """Seconds to the nearest moment: velpay's own work in ``own_s``, or
        the step of a connection. At least ``LEAST_S``: a step that failed
        before its connections were asked is not tried without a pause."""
        now = self._clock()
        moments = (self._left_s(ident, now) for ident in self._asks_now())
        return max(LEAST_S, min([own_s, *moments]))

    async def run(self) -> None:
        """For ever: velpay's own work every ``OWN_STEP_S`` from the end of
        the last, the step of each connection by its own clock."""
        own_at = time.monotonic()
        while True:
            own = time.monotonic() >= own_at
            await self.step(own)
            if own:
                own_at = time.monotonic() + OWN_STEP_S
            await asyncio.sleep(self._wait_s(own_at - time.monotonic()))
