"""The boundary of the adapters and the health of each connection (DM-258).

Every call of an adapter goes through ``Connections``: a timeout of its kind,
a trap around it, the form of what comes back checked. An exception, a
timeout, an answer not in form, a call that blocked the loop past its timeout
-- each is an error of the connection, never of the process (TZ 10.8): it is
counted, written to the log (``connection.error``, ``connection.blocked``:
the connection, the call, the kind of the error -- never its text, which may
carry what the agent sent) and raised to the caller as
``ConnectionFailedError``. ``CancelledError`` and the like are not an
adapter's error and pass.

The action of the page is in form (DM-261) when an ``external`` or a
``frame`` leads to an https address on a host of the agent's own
``external_hosts`` -- exactly that host, no credentials, no port -- with no
parameters, and an ``embedded`` has parameters and no address. An address
elsewhere is the agent's answer not in form: the page never gets it, so it
never frames nor asks the product to open a page the profile does not name.

After ``health.failures`` errors in a row a connection is unhealthy: it leaves
``available()`` -- its channels are hidden, the limits recomputed by whoever
reads that set (``app.pricing``). A success counts it back to zero and
healthy. Every ``health.retry_s`` seconds an unhealthy connection is tried
once by ``probe()`` (``probe_due``, run by the app's monitor): success --
healthy; failure -- another ``retry_s``. Whenever ``available()`` changes,
``on_change`` is called once -- the one point the fact ``profile.changed``
takes (DM-259).

A finishing connection (DM-285) -- switched off, or no longer named by the
profile, with its secrets still given (TZ 10.10) -- has its adapter behind
the same boundary, for the payments started on it: callbacks, ``status``,
``probe``. It is never available, its hosts are no page's, and no health is
kept of it: its errors are logged as any, never counted, never tried by
``probe_due``, never a call of ``on_change`` -- a connection switched off
does not change what is offered when its agent fails. ``details`` tells it
``disabled``; and for a connection with no adapter, the payments started on
it that nobody can finish (``stranded``, counted by the reconciliation):
``disabled`` if the package still has it, ``absent`` if not.

The state lives in the memory of the process: there is one (``--workers 1``,
backend/Dockerfile). A restart starts every connection healthy.

The log sees each call and the counter (TZ 10.13, DM-313):

* ``agent.call`` -- one line per call of an adapter, whatever came of it:
  the connection, the call, the order (velpay's payment; ``null`` for a
  probe, whose order is the adapter's), the HTTP status of the agent's
  answer (taken by a hook of the core's client), the agent's status and code
  of reason (``note`` of the adapter, from a signed answer alone), the
  verdict and the kind of the error, the amount and the currency of a
  ``Verified``;
* ``connection.health`` -- each change of a counter, with the call and the
  error that counted, or its reset; and ``counted: false`` with the reason
  where an answer that might look like an error is not counted on purpose
  -- ``unconfirmed`` and ``blocked_unconfirmed`` (DM-287), ``order_odd``
  (DM-281), ``finishing`` (DM-285);
* ``connection.state`` -- healthy -> unhealthy and back.

On the test server (``raw``: the role ``test`` of the passport, as for the
stand's command, DM-263) a line of a call holds the raw body too: the
agent's answer whole, a callback's body as it came, its bytes as UTF-8 with
replacement, never parsed nor cut -- no person is there. Anywhere else the
lines hold the fields of ``ALLOWED`` alone, by the list, never "all but":
no card, mail, phone, name or address of a person, and no body read
(TZ 13.11). No secret is in any line: the boundary never sees a request it
sends, and a secret is in none of the agent's answers.

The timeouts are the core's, by kind of call (``TIMEOUTS``): a network call
10 s -- the page waits for a person, an agent answers in seconds; a local one
(parsing a callback, its reply) 2 s -- no network in it, the agent waits for
the reply. An agent's type may lower one, never raise it.

KNOWN CEILING -- an adapter that blocks the loop synchronously.
1. Mechanics: ``asyncio.wait_for`` cannot interrupt code that never yields;
   while such a call runs, the whole process stands still. The boundary
   finds it afterwards (the call took longer than its timeout), throws the
   result away and counts an error (``connection.blocked``), but the
   standstill has happened.
2. Status: acknowledged by design.
3. Task: none -- the adapter of the first agent (DM-262) makes no blocking
   call: its network is the core's async client, its signatures are
   in-memory hashes.
4. Trigger: an event ``connection.blocked`` in the log of any instance.
5. Agreed fix: the adapter moves to its own container in velpay's compose
   behind the same interface (TZ 10.15).
6. Rejected: a thread per call (an adapter's state is not made for threads,
   and a stuck thread is not killed either); a watchdog that kills the
   process (a fault of one agent would stop every payment).
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Final, Literal, TypeVar
from urllib.parse import urlsplit

import httpx
from pydantic import JsonValue

from app.agents.interface import (
    RESULTS,
    TRACE,
    Adapter,
    Call,
    CallbackRefused,
    HttpClient,
    OrderOdd,
    PageAction,
    PaymentRequest,
    RawReply,
    RawRequest,
    Trace,
    Unknown,
    Verified,
)
from app.agents.interface import Connection as AdapterConnection
from app.agents.registry import Known
from app.configuration.models import Connection
from app.iso4217 import is_money

logger = logging.getLogger(__name__)

TIMEOUTS: Final[Mapping[Call, float]] = {
    "create_payment": 10.0,
    "status": 10.0,
    "probe": 10.0,
    "parse_callback": 2.0,
    "callback_reply": 2.0,
}

ALLOWED: Final = frozenset(
    {
        "connection",
        "call",
        "order",
        "http_status",
        "agent_status",
        "reason_code",
        "verdict",
        "error_class",
        "amount",
        "currency",
        "counted",
        "reason",
        "failures",
        "allowed",
        "state",
    }
)
"""The fields a line of the boundary holds on a server other than the test
one (TZ 10.13, the gate of DM-313): taken by this list, never "all but"."""

NOT_TAKEN: Final = RawReply(status=503, headers={}, body=b"")
"""The core's own answer to a callback whose reply the adapter could not
make: not 2xx -- the agent sends it again, the money is not lost (TZ 10.9)."""

T = TypeVar("T")
State = Literal["healthy", "unhealthy", "disabled", "absent"]


class ConnectionFailedError(Exception):
    """A call of a connection failed at the boundary."""

    def __init__(self, connection: str, call: str, kind: str = "no_adapter") -> None:
        super().__init__(f"{connection}: {call} failed")
        self.connection = connection
        self.call = call
        self.kind = kind


class NotSupportedError(Exception):
    """A socket the core does not support yet: refunds, captures."""


@dataclass
class _Health:
    adapter: Adapter
    failures_allowed: int
    retry_s: float
    timeouts: Mapping[Call, float]
    hosts: frozenset[str]
    failures: int = 0
    unhealthy_since: float | None = None


def agent_address(url: str, hosts: Collection[str]) -> bool:
    """An https address on one of ``hosts`` exactly as declared: no
    credentials, no port, no space or control character anywhere (DM-261).
    The netloc must equal the host, so ``user@host``, ``host:port`` and a
    backslash -- which a browser reads as ``/`` -- never pass."""
    if any(char.isspace() or ord(char) < 0x20 or ord(char) == 0x7F for char in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:  # a broken bracket of IPv6: no address of a host
        return False
    return parts.scheme == "https" and parts.netloc in hosts


def _page_action(action: object, hosts: Collection[str]) -> bool:
    if not isinstance(action, PageAction):
        return False
    if action.kind == "embedded":
        return (
            action.url is None
            and isinstance(action.params, Mapping)
            and bool(action.params)
        )
    if action.kind in ("external", "frame"):
        return (
            isinstance(action.url, str)
            and agent_address(action.url, hosts)
            and not action.params
        )
    return False


def _verified(verdict: object, payment_id: uuid.UUID | None = None) -> bool:
    if not isinstance(verdict, Verified):
        return False
    return (
        isinstance(verdict.payment_id, uuid.UUID)
        and (payment_id is None or verdict.payment_id == payment_id)
        and verdict.result in RESULTS
        and type(verdict.amount) is int
        and verdict.amount > 0
        and isinstance(verdict.currency, str)
        and is_money(verdict.currency)
    )


def _unknown(verdict: object, payment_id: uuid.UUID) -> bool:
    return isinstance(verdict, Unknown) and verdict.payment_id == payment_id


def _odd(verdict: object, payment_id: uuid.UUID) -> bool:
    return isinstance(verdict, OrderOdd) and verdict.payment_id == payment_id


def _parsed(verdict: object) -> bool:
    if isinstance(verdict, CallbackRefused):
        return verdict.reason in ("unconfirmed", "form")
    return _verified(verdict)


def _reply(reply: object) -> bool:
    return (
        isinstance(reply, RawReply)
        and type(reply.status) is int
        and 100 <= reply.status <= 599
        and isinstance(reply.headers, Mapping)
        and all(
            isinstance(k, str) and isinstance(v, str) for k, v in reply.headers.items()
        )
        and isinstance(reply.body, bytes)
    )


class Connections:
    """The adapters of the instance's profile, behind the boundary."""

    def __init__(
        self,
        connections: Mapping[str, Connection],
        adapters: Mapping[str, AdapterConnection],
        agents: Mapping[str, Known],
        client: HttpClient,
        *,
        finishing: Mapping[str, Connection] | None = None,
        package: Collection[str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[[], None] | None = None,
        raw: bool = False,
    ) -> None:
        """``connections`` -- every connection of the profile; ``adapters``
        -- what each one's adapter gets; ``finishing`` -- the finishing
        connections, read for those the profile does not name; ``package`` --
        the identifiers of every connection of the package
        (``ActiveProfile``). Offered is what the boundary sees itself: an
        adapter of an enabled connection of the profile. Every other adapter
        is finishing, whatever the caller passed (DM-285). ``raw`` -- the
        test server: the lines keep the raw bodies (DM-313)."""
        self._raw = raw
        hooks = client.event_hooks
        hooks["response"] = [*hooks.get("response", []), _seen]
        client.event_hooks = hooks
        self._clock = clock
        self._on_change = on_change or _log_change
        self._configured = dict(connections)
        elsewhere = dict(finishing or {})
        self._package = frozenset(
            package if package is not None else [*connections, *elsewhere]
        )
        self._health: dict[str, _Health] = {}
        self._finishing: dict[str, _Health] = {}
        self._stranded: dict[str, int] = {}
        for ident, given in sorted(adapters.items()):
            named = connections.get(ident)
            config = named if named is not None else elsewhere[ident]
            offered = named is not None and named.enabled
            agent = agents[config.type].agent
            timeouts = {
                call: min(limit, agent.timeouts.get(call, limit))
                for call, limit in TIMEOUTS.items()
            }
            kept = self._health if offered else self._finishing
            kept[ident] = _Health(
                adapter=agent.factory(given, client),
                failures_allowed=config.health.failures,
                retry_s=float(config.health.retry_s),
                timeouts=timeouts,
                hosts=agent.external_hosts,
            )

    # -- the state ------------------------------------------------------------

    def available(self) -> frozenset[str]:
        """The enabled connections that are healthy now."""
        return frozenset(
            ident for ident, h in self._health.items() if h.unhealthy_since is None
        )

    def finishing(self) -> frozenset[str]:
        """The finishing connections (DM-285): asked for the payments started
        on them, never offered."""
        return frozenset(self._finishing)

    def finished_by_nobody(self, stranded: Mapping[str, int]) -> None:
        """The payments started on connections with no adapter, by connection,
        as the last step of the reconciliation counted them (DM-285)."""
        self._stranded = {ident: n for ident, n in stranded.items() if n > 0}

    def hosts(self) -> frozenset[str]:
        """The ``external_hosts`` of the agents of the available connections:
        the hosts an action of the page may lead to now (DM-261)."""
        return frozenset(
            host
            for health in self._health.values()
            if health.unhealthy_since is None
            for host in health.hosts
        )

    def details(self) -> dict[str, JsonValue]:
        """Each connection of the profile, each finishing one and each with
        payments ``stranded`` for ``/health``: its state and its errors in a
        row; no secret. ``stranded`` -- the payments started on it that no
        adapter can finish (DM-285), only when there are any."""
        found: dict[str, JsonValue] = {}
        named = {*self._configured, *self._finishing, *self._stranded}
        for ident in sorted(named):
            health = self._health.get(ident)
            entry: dict[str, JsonValue]
            if health is None:
                gone: State = "disabled" if ident in self._package else "absent"
                entry = {"state": gone, "failures": 0}
            else:
                state: State = (
                    "healthy" if health.unhealthy_since is None else "unhealthy"
                )
                entry = {"state": state, "failures": health.failures}
            stranded = self._stranded.get(ident)
            if stranded is not None:
                entry["stranded"] = stranded
            found[ident] = entry
        return found

    def limits(self, ident: str) -> Mapping[Call, float]:
        """The timeouts of an offered connection's calls, in seconds."""
        return dict(self._health[ident].timeouts)

    def _adapter(self, ident: str) -> _Health | None:
        """The entry of a connection with an adapter, offered or finishing."""
        health = self._health.get(ident)
        return health if health is not None else self._finishing.get(ident)

    def _failed(
        self, ident: str, call: Call, kind: str, event: str, counted: bool = True
    ) -> None:
        """Logged for every connection; counted only for an offered one, and
        only when ``counted``."""
        logger.warning(
            "%s: %s failed (%s)",
            ident,
            call,
            kind,
            extra={
                "event": event,
                "ctx": {"connection": ident, "call": call, "error": kind},
            },
        )
        health = self._health.get(ident)
        if health is None or not counted:
            reason = "finishing" if health is None else "blocked_unconfirmed"
            self._not_counted(ident, call, kind, reason)
            return
        health.failures += 1
        self._line(
            logging.WARNING,
            "connection.health",
            {
                "connection": ident,
                "call": call,
                "error_class": kind,
                "counted": True,
                "failures": health.failures,
                "allowed": health.failures_allowed,
            },
        )
        if health.unhealthy_since is not None:
            health.unhealthy_since = self._clock()
        elif health.failures >= health.failures_allowed:
            health.unhealthy_since = self._clock()
            self._state(ident, "unhealthy", health.failures)
            self._on_change()

    def _not_counted(self, ident: str, call: Call, verdict: str, reason: str) -> None:
        """An answer that might look like an error and is not counted on
        purpose, and why (TZ 10.8, 10.13)."""
        self._line(
            logging.INFO,
            "connection.health",
            {
                "connection": ident,
                "call": call,
                "verdict": verdict,
                "counted": False,
                "reason": reason,
            },
        )

    def _succeeded(self, ident: str, call: Call) -> None:
        health = self._health.get(ident)
        if health is None:
            return
        if health.failures:
            health.failures = 0
            self._line(
                logging.INFO,
                "connection.health",
                {
                    "connection": ident,
                    "call": call,
                    "counted": True,
                    "reason": "reset",
                    "failures": 0,
                    "allowed": health.failures_allowed,
                },
            )
        if health.unhealthy_since is not None:
            health.unhealthy_since = None
            self._state(ident, "healthy", 0)
            self._on_change()

    def _state(self, ident: str, state: State, failures: int) -> None:
        self._line(
            logging.WARNING if state == "unhealthy" else logging.INFO,
            "connection.state",
            {"connection": ident, "state": state, "failures": failures},
        )

    def _line(self, level: int, event: str, ctx: dict[str, JsonValue]) -> None:
        """One line of the boundary; on a server other than the test one its
        fields are taken by ``ALLOWED`` (TZ 10.13)."""
        if not self._raw:
            ctx = {key: value for key, value in ctx.items() if key in ALLOWED}
        words = " ".join(
            str(ctx[key])
            for key in ("connection", "call", "verdict", "state")
            if key in ctx
        )
        logger.log(level, "%s: %s", event, words, extra={"event": event, "ctx": ctx})

    def _outcome(
        self,
        ident: str,
        call: Call,
        order: uuid.UUID | None,
        trace: Trace,
        verdict: str,
        error: str | None = None,
        result: object = None,
    ) -> None:
        """The line of one call: ``agent.call`` (DM-313)."""
        ctx: dict[str, JsonValue] = {
            "connection": ident,
            "call": call,
            "order": None if order is None else str(order),
            "http_status": trace.http_status,
            "agent_status": trace.agent_status,
            "reason_code": trace.reason_code,
            "verdict": verdict,
            "error_class": error,
        }
        if isinstance(result, Verified):
            ctx["amount"] = result.amount
            ctx["currency"] = result.currency
        if self._raw:
            ctx["raw"] = trace.raw
        self._line(
            logging.INFO if error is None else logging.WARNING, "agent.call", ctx
        )

    # -- the boundary ---------------------------------------------------------

    async def _call(
        self,
        ident: str,
        call: Call,
        make: Callable[[Adapter], Awaitable[T]],
        in_form: Callable[[object], bool],
        order: uuid.UUID | None = None,
        body: bytes | None = None,
    ) -> T:
        """One call of an adapter behind the trap, and its line: a ``Trace``
        set for this call alone and reset after it, never inherited by the
        next one (DM-313); ``body`` -- what came to a callback, kept as raw
        on the test server."""
        trace = Trace(keep_raw=self._raw)
        if self._raw and body is not None:
            trace.raw = body.decode("utf-8", errors="replace")
        token = TRACE.set(trace)
        try:
            try:
                result, blocked = await self._guarded(ident, call, make, in_form)
            except ConnectionFailedError as failed:
                self._outcome(ident, call, order, trace, "error", failed.kind)
                raise
            kind = "blocked" if blocked else None
            self._outcome(ident, call, order, trace, _verdict(result), kind, result)
            return result
        finally:
            TRACE.reset(token)

    async def _guarded(
        self,
        ident: str,
        call: Call,
        make: Callable[[Adapter], Awaitable[T]],
        in_form: Callable[[object], bool],
    ) -> tuple[T, bool]:
        """The trap itself (TZ 10.8): the result, and whether the loop stood
        still past the limit over an unconfirmed callback (DM-287)."""
        health = self._adapter(ident)
        if health is None:
            raise ConnectionFailedError(ident, call)
        limit = health.timeouts[call]
        started = time.monotonic()
        try:
            result = await asyncio.wait_for(make(health.adapter), limit)
        except Exception as error:  # the trap of the boundary (TZ 10.8)
            kind = type(error).__name__
            self._failed(ident, call, kind, "connection.error")
            raise ConnectionFailedError(ident, call, kind) from None
        if time.monotonic() - started > limit:
            if _unconfirmed(result):
                # The loop stood still -- a fact to see in the log -- but over
                # a request nothing confirms: anyone may send it, so it never
                # counts (DM-287). It is answered as any unconfirmed one.
                self._failed(ident, call, "blocked", "connection.blocked", False)
                return result, True
            self._failed(ident, call, "blocked", "connection.blocked")
            raise ConnectionFailedError(ident, call, "blocked")
        if not in_form(result):
            self._failed(ident, call, "form", "connection.error")
            raise ConnectionFailedError(ident, call, "form")
        return result, False

    async def create_payment(self, ident: str, request: PaymentRequest) -> PageAction:
        """An address of ``external`` or ``frame`` off the agent's own
        ``external_hosts`` is not in form: an error of the connection. Only
        an offered connection takes a new payment: a finishing one's adapter
        is never asked to create one (DM-285)."""
        health = self._health.get(ident)
        if health is None:
            raise ConnectionFailedError(ident, "create_payment")
        hosts = health.hosts
        action = await self._call(
            ident,
            "create_payment",
            lambda a: a.create_payment(request),
            lambda found: _page_action(found, hosts),
            order=request.payment_id,
        )
        self._succeeded(ident, "create_payment")
        return action

    async def status(
        self, ident: str, payment_id: uuid.UUID
    ) -> Verified | Unknown | OrderOdd:
        """``Unknown`` -- the agent has no such order -- is an answer in form,
        a success of the connection (DM-260). ``OrderOdd`` -- an answer of
        this order not of the agent's form -- is neither a success nor an
        error (DM-281): one order is not the connection. The caller asks
        ``odd_is_the_order`` once for all the odd answers of its step."""
        verdict = await self._call(
            ident,
            "status",
            lambda a: a.status(payment_id),
            lambda v: (
                _verified(v, payment_id)
                or _unknown(v, payment_id)
                or _odd(v, payment_id)
            ),
            order=payment_id,
        )
        if isinstance(verdict, OrderOdd):
            self._not_counted(ident, "status", "order_odd", "order_odd")
        else:
            self._succeeded(ident, "status")
        return verdict

    async def odd_is_the_order(self, ident: str) -> bool:
        """After odd answers of a connection's orders: one ``probe`` (DM-281).
        In form -- the agent answers as itself, so the odd answers are of
        their orders: true, and nothing counted. Not in form -- the format
        changed: one error of the connection, counted and logged as any;
        false. Once a step of the reconciliation, however many odd answers:
        never a call of the agent per odd order."""
        try:
            await self._call(ident, "probe", lambda a: a.probe(), _none)
        except ConnectionFailedError:
            return False
        self._succeeded(ident, "probe")
        return True

    async def parse_callback(
        self, ident: str, request: RawRequest
    ) -> Verified | CallbackRefused:
        """A request not confirmed (``unconfirmed``: no signature that
        holds, whatever the body) is not the connection's error -- anyone may
        send it, and it must not take a merchant down; a confirmed request
        not of the agent's form (``form``) is (DM-278). Not even a parse that
        blocked the loop counts when it is unconfirmed: it is logged
        (``connection.blocked``) and answered as unconfirmed (DM-287)."""
        verdict = await self._call(
            ident,
            "parse_callback",
            lambda a: a.parse_callback(request),
            _parsed,
            body=request.body,
        )
        if isinstance(verdict, CallbackRefused):
            if verdict.reason == "form":
                self._failed(ident, "parse_callback", "form", "connection.error")
            else:
                self._not_counted(
                    ident, "parse_callback", "refused:unconfirmed", "unconfirmed"
                )
            return verdict
        self._succeeded(ident, "parse_callback")
        return verdict

    async def callback_reply(self, ident: str, verdict: Verified) -> RawReply:
        """The adapter's reply, or ``NOT_TAKEN`` when it cannot make one."""
        try:
            reply = await self._call(
                ident,
                "callback_reply",
                lambda a: a.callback_reply(verdict),
                _reply,
                order=verdict.payment_id,
            )
        except ConnectionFailedError:
            return NOT_TAKEN
        self._succeeded(ident, "callback_reply")
        return reply

    async def refund(self, ident: str, payment_id: uuid.UUID) -> None:
        raise NotSupportedError("refund is a socket: not supported")

    async def capture(self, ident: str, payment_id: uuid.UUID) -> None:
        raise NotSupportedError("capture is a socket: not supported")

    # -- trying again ---------------------------------------------------------

    async def probe_due(self) -> None:
        """One ``probe()`` of every unhealthy connection whose ``retry_s``
        has passed."""
        now = self._clock()
        for ident, health in sorted(self._health.items()):
            since = health.unhealthy_since
            if since is None or now - since < health.retry_s:
                continue
            try:
                await self._call(ident, "probe", lambda a: a.probe(), _none)
            except ConnectionFailedError:
                continue
            self._succeeded(ident, "probe")

    async def monitor(self, every_s: float = 1.0) -> None:
        """``probe_due`` for ever, every ``every_s``: the app's task."""
        while True:
            await self.probe_due()
            await asyncio.sleep(every_s)


def _unconfirmed(result: object) -> bool:
    """A callback no signature confirms (DM-278): it says nothing of the
    agent, and nothing of it -- its form, its time -- counts (DM-287)."""
    return isinstance(result, CallbackRefused) and result.reason == "unconfirmed"


def _none(result: object) -> bool:
    return result is None


def _verdict(result: object) -> str:
    """The word of a result in a line of ``agent.call``."""
    if isinstance(result, Verified):
        return f"verified:{result.result}"
    if isinstance(result, Unknown):
        return "unknown"
    if isinstance(result, OrderOdd):
        return "order_odd"
    if isinstance(result, CallbackRefused):
        return f"refused:{result.reason}"
    if isinstance(result, PageAction):
        return f"page:{result.kind}"
    if isinstance(result, RawReply):
        return "reply"
    return "ok"


async def _seen(response: httpx.Response) -> None:
    """The hook of the core's client: the HTTP status of the agent's answer
    to the call running, and on the test server its body whole (DM-313)."""
    trace = TRACE.get()
    if trace is None:
        return
    trace.http_status = response.status_code
    if trace.keep_raw:
        await response.aread()
        trace.raw = response.content.decode("utf-8", errors="replace")


def _log_change() -> None:
    logger.info(
        "the available connections changed", extra={"event": "channels.changed"}
    )
