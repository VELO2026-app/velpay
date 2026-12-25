"""The boundary of the adapters and the health of each connection (DM-258).

Every call of an adapter goes through ``Connections``: a timeout of its kind,
a trap around it, the form of what comes back checked. An exception, a
timeout, an answer not in form, a call that blocked the loop past its timeout
-- each is a failure of the call, never of the process (TZ 10.8): it is
written to the log (``connection.error``, ``connection.blocked``: the
connection, the call, the kind of the error -- never its text, which may
carry what the agent sent) and raised to the caller as
``ConnectionFailedError``. ``CancelledError`` and the like are not an
adapter's error and pass.

The counter moves only on what nobody outside can make happen (TZ 10.8,
DM-314; ``_not_counted_reason``), told by the HTTP status of the agent's
answer to the call (``Trace.http_status``, the hook of the core's client) --
the same for every adapter, none has to remember it:

* ``create_payment`` and ``status`` count only with no answer (a timeout, a
  break) or an answer of 5xx. Any other answer is the agent's word of one
  order -- its refusal by the order's data, a strange answer of the
  reconciliation: ``order_answer``, not counted; an answer to a creation that
  is neither an action nor a refusal the adapter knows
  (``OrderRefusedError``) is ``not_in_form`` (DM-392), not counted either --
  whether a person can cause it nobody knows; an action of the page off
  the agent's hosts after such an answer is ``off_host``, not counted, never
  given to the page, its line an error (a substitution or a breakage at the
  agent's side);
* ``probe`` counts whatever fails -- the order is the adapter's, nobody
  outside moves it;
* 429 counts on no call (``rate_limited``): the number of our calls is driven
  by whoever opens the forms;
* ``repeat`` never counts (DM-370): the agent keeps under the key the answer
  it gave to the first request, an error 5xx too -- an old answer, not the
  agent now;
* ``parse_callback`` and ``callback_reply`` never count -- a parse not
  finished, a reply not made, are not a call of the agent (``unfinished_parse``,
  ``reply``) -- and their success takes nothing off the counter either
  (DM-370): on the test server the signing key is public, and a counter
  anyone may reset is a counter moved from outside; nor does a callback
  signed and not of the agent's form (``form``): the agent does not send it
  again on our 503 (TZ 13.2), the reconciliation finishes the payment.

A refusal of an order on ``create_payment``, in a form known or not, may be
our own key typed wrong (the agent refuses every order alike): it marks the
connection for one ``probe`` -- ``probe_due``, at least ``retry_s`` after the
mark, the mark taken off by the probe -- so whoever gets refusals gets at most
one probe a ``retry_s``, and a wrong key is counted by the probe's rule. 401 and 403 on
``status`` and on ``repeat`` say the same of our key and mark it the same way
(DM-391): with no new payment nothing else would, and the payments started
would wait on a connection that looks healthy. The answer itself is not
counted: the probe is. A finishing connection has no health, so no probe is
asked for.

The action of the page is in form (DM-261) when an ``external`` or a
``frame`` leads to an https address on a host of the agent's own
``external_hosts`` -- exactly that host, no credentials, no port -- with no
parameters, and an ``embedded`` has parameters and no address. An address
elsewhere is the agent's answer not in form: the page never gets it, so it
never frames nor asks the product to open a page the profile does not name.

The agent's own id of the order that comes with an action (DM-369) is in
form when it is 1-255 of ``A-Z a-z 0-9 _ . -`` (``ORDER_ID``: an address never
is) and equal to no value of the action's ``params`` -- what opens the
agent's form is no id. Out of form, the page gets no form: a payment that
could not be asked of the agent is not begun; an error of the log
(``agent_order``), never counted -- an adapter's defect, not the agent down.
From an agent that knows its orders by its own id alone
(``repeats_creation``, DM-370) an action with no id is out of form too.

After ``health.failures`` errors in a row a connection is unhealthy: it leaves
``available()`` -- its channels are hidden, the limits recomputed by whoever
reads that set (``app.pricing``). A success counts it back to zero and
healthy -- one of ``create_payment``, ``status`` or ``probe``. Every
``health.retry_s`` seconds an unhealthy connection is tried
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
``disabled`` if the package still has it, ``absent`` if not. An enabled
connection of the profile with no adapter has no key of its form in the
passport (DM-327, ``app.connection_secrets``): ``no_secret``. A finishing
connection with no payment started is let go by the reconciliation
(``let_go``): its adapter and the key in it leave the memory.

The agent's form is watched beside the health (DM-384): an agent that
changed its API answers, so nothing of it is an error of the connection --
no payment is closed by an answer not understood (TZ 10.9), and nobody would
know. Each connection, offered or finishing, has two ``Window``s of its last
``WINDOW`` orders, each order once with its last answer: the creation
(``create_payment``, ``repeat``) and the outcome (``status``, a callback) --
apart, for they are two forms, and new orders created in form would hide the
broken answers of the paid ones. ``RAISED_AT`` orders out of form or more
raise the alarm of a window, ``CLEARED_AT`` or fewer take it off, between
them it stays; each change is one line ``connection.answers`` of the log, an
error. ``out_of_form()`` names the connections with one raised, for the
``warnings`` of ``/health`` (``app.admin_warnings``). It moves no counter,
hides no channel, closes no payment and calls no ``on_change``.

What enters a window (the gate of DM-384) is what nobody outside can make
(TZ 10.8) -- an answer to our call, a callback whose signature holds:

* in form -- the page's action; ``Ordered``; an end of a payment (approved,
  declined, cancelled, expired);
* out of form -- an action off the agent's hosts or with an id not of its
  form; an answer to a creation with no action that is no refusal of an order
  the agent's data tells (``not_in_form``, DM-392): an agent that renamed the
  address answers every creation so; ``OrderOdd``; an answer to ``status``
  that cannot be read at all (``ConnectionFailedError.unread``); a callback
  refused as ``form`` whose payment is known;
* neither, but it takes the mark off its order -- ``pending`` and
  ``Unknown`` of the outcome: understood, and whoever opens forms and leaves
  them makes any number, which must not push the paid orders out;
* nothing at all -- a refusal of an order by the agent's data
  (``OrderRefusedError``: a person can make it), a ``probe`` (a failed one is
  counted by the health), ``NotAsked``, ``NotOurs``, an ``unconfirmed``
  callback, a failure of the call: no answer or one cut short, 5xx, 429, and
  401 and 403, which are our key.

On the test server the signing key is public: there a callback can raise the
alarm and take it off from outside; on production's it cannot.

Our key is watched too (DM-399, ``KeyRefusals``): a key with one right missing
is refused -- 401 or 403 -- on a question of a payment or on a creation, while
the probe, whose rights it has, passes: the connection is healthy, and the
payments wait or do not open. A failed ``status``, ``repeat`` or
``create_payment`` answered so marks its order. The alarm is raised by a
refusal that comes while a mark stands that a probe begun after it has passed
over -- of the same order or of another, on any of the three calls: a refusal
on each side of a probe that passed, so one answer astray raises nothing, and
one order waiting is enough. A probe that failed takes the marks off while
there is no alarm: the key refused whole is the health's. A finishing
connection is never probed by the monitor: there, a mark ``health.retry_s``
old stands for the probe passed, so a key refused whole raises it as well --
nothing else would tell.

A mark of ``status`` or ``repeat`` goes with an answer to either on its order
that is not 401, 403, 429 or 5xx, or when there is nothing to ask of the order
now (``asked_no_more``, from the reconciliation) -- never with the answer of
another order: an order nobody paid may need less of the key's rights. The
marks of a creation go all at once, with a creation of any order that gave the
page its action, and with nothing else: the payment of a creation refused ends
at once and is created no more, and only an order created shows the right to
create (a ``repeat`` may be an old answer). The price: the right given back and
nobody paying, the alarm stands until the next creation or a restart. No mark
left -- the alarm is off. Each change is one line ``connection.key`` of the
log, an error; ``key_refused()`` names the connections for the ``warnings`` of
``/health``. It moves no counter, no window, asks for no probe and closes no
payment. A callback marks nothing: it is no answer to our key.

The state lives in the memory of the process: there is one (``--workers 1``,
backend/Dockerfile). A restart starts every connection healthy and every window
empty, no order marked: the first step of the reconciliation asks the open
orders and fills them again.

The log sees each call and the counter (TZ 10.13, DM-313):

* ``agent.call`` -- one line per call of an adapter, whatever came of it, but
  for the refusals of callbacks anybody makes without a pause: one a minute
  of a kind, with their number, as their ``connection.health``
  (``app.callback_refusals``, DM-419):
  the connection, the call, the order (velpay's payment; ``null`` for a
  probe, whose order is the adapter's; for a callback, the payment of a
  ``Verified`` alone -- known once its signature holds -- and ``null`` for
  one refused, thrown away or failed, DM-321), the HTTP status of the agent's
  answer (taken by a hook of the core's client), the agent's status and code
  of reason (``note`` of the adapter, from a signed answer alone), the
  verdict and the kind of the error, the amount and the currency of a
  ``Verified``; ``agent_order``, the agent's id of the order, only where
  there is one (DM-369);
* ``connection.health`` -- each change of a counter, with the call and the
  error that counted, or its reset; and ``counted: false`` with the reason
  where an answer that might look like an error is not counted on purpose
  -- ``unconfirmed`` and ``blocked_unconfirmed`` (DM-287), ``order_odd``
  (DM-281), ``finishing`` (DM-285), ``order_answer``, ``not_in_form``
  (DM-392), ``off_host``, ``rate_limited``, ``form``, ``unfinished_parse``,
  ``reply`` (DM-314),
  ``agent_order``, ``not_asked`` (DM-369), ``repeat``, ``not_ours``
  (DM-370);
* ``connection.state`` -- healthy -> unhealthy and back;
* ``connection.answers`` -- the alarm of the agent's form raised or cleared
  (DM-384): the call of the window, the orders out of form, the orders in
  it, their share in percent;
* ``connection.key`` -- the alarm of our key raised or cleared (DM-399): the
  call and the HTTP status of the last refusal, at a clearing too, and
  ``refused``, the orders marked.

On the test server (``raw``: the role ``test`` of the passport, as for the
stand's command, DM-263) a line of a call holds the raw body too -- the
agent's answer, a callback's body -- but never as it came: a test with a
real card is a living person (the stand, 2026-12-16). The body is read as
JSON (``strict_json``, its numbers kept as the text they came in: the form
of an amount is the stand's evidence, TZ 13.3), the values of the
adapter's ``person_fields`` become ``***`` and its ``dropped_fields`` go
whole, at any depth, and it is written back (``_redacted``; TZ 10.13,
13.11, DM-321). A body that is not JSON to the strict reading -- not
UTF-8, a key twice, too deep, empty -- or of a connection with no adapter,
whose fields nobody declared, is never written: ``raw_bytes``, its length,
alone.

What opens the agent's form of an order -- the address of its page, the
values of an action's ``params`` -- is in no line, on any server (DM-373):
whoever reads the log is not the payer. The boundary knows them only with an
action in its hands; a body of a status, of a callback or of a creation
that failed may carry them too. So the rule asks nothing of the adapter
(``_scrubbed``), and takes out of every raw body and of the agent's words in
the fields:

* an address, whole or inside a text -> ``https://<its host>/***``;
* a value of the action's ``params`` (a string of it, at any depth) -> ``***``
  -- as a whole run, and from ``INSIDE_LEN`` characters inside one too;
* a run of ``TOKEN_LEN`` characters or more with no space and with a digit
  -> ``***``: a token whoever made it -- but velpay's payment id and the
  agent's id of the order (``agent_order``), which open nothing.

What the lines say instead: ``page_host`` of ``agent.call`` -- the host an
action of ``create_payment`` leads to; that an address was given is its
verdict (``page:external``, ``page:frame``). The cost is a long id of the
agent's that opens nothing, hidden as well; the limit -- a token shorter, or
with no digit, in a body other than that of its own creation.

Anywhere else the lines hold the fields of ``ALLOWED`` alone, by the
list, never "all but": no card, mail, phone, name or address of a person,
and no body read (TZ 13.11). No secret is in any line: the boundary never
sees a request it sends, and a secret is in none of the agent's answers.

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
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Final, Literal, TypeVar, cast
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
    NotAsked,
    NotOurs,
    Ordered,
    OrderOdd,
    OrderRefusedError,
    PageAction,
    PaymentRequest,
    RawReply,
    RawRequest,
    Repeats,
    Trace,
    Unknown,
    Verified,
)
from app.agents.interface import Connection as AdapterConnection
from app.agents.registry import Known
from app.callback_refusals import Refusal, Refusals
from app.configuration.models import Connection
from app.iso4217 import is_money
from app.strict_json import Number
from app.strict_json import loads as strict_loads

logger = logging.getLogger(__name__)

TIMEOUTS: Final[Mapping[Call, float]] = {
    "create_payment": 10.0,
    "status": 10.0,
    "probe": 10.0,
    "parse_callback": 2.0,
    "callback_reply": 2.0,
    "repeat": 10.0,
}

ALLOWED: Final = frozenset(
    {
        "connection",
        "call",
        "order",
        "agent_order",
        "http_status",
        "agent_status",
        "reason_code",
        "verdict",
        "page_host",
        "error_class",
        "amount",
        "currency",
        "counted",
        "reason",
        "failures",
        "allowed",
        "state",
        "out_of_form",
        "answers",
        "share",
        "refused",
    }
)
"""The fields a line of the boundary holds on a server other than the test
one (TZ 10.13, the gate of DM-313): taken by this list, never "all but"."""

ANSWERED: Final[frozenset[Call]] = frozenset({"create_payment", "status"})
"""The calls whose answer below 5xx is the agent's word of one order
(TZ 10.8, DM-314)."""

NEVER_COUNTED: Final[Mapping[Call, str]] = {
    "parse_callback": "unfinished_parse",
    "callback_reply": "reply",
    "repeat": "repeat",
}
"""The calls that never count, and the reason of each: no call of the agent
(TZ 10.8, DM-314), or one it may answer with an old answer (DM-370)."""

TOO_MANY: Final = 429
"""The agent's answer to too many calls: counted on no call (DM-314)."""

NOT_TAKEN: Final = RawReply(status=503, headers={}, body=b"")
"""The core's own answer to a callback whose reply the adapter could not
make: not 2xx, not taken. The agent does not send it again on it (TZ 13.2,
v0.16): a started payment is finished by the reconciliation (TZ 10.9)."""

ORDER_ID: Final = re.compile(r"[A-Za-z0-9_.-]{1,255}")
"""The form of the agent's id of an order (DM-369); the database holds the
same (migration 0008)."""

LOUD: Final = frozenset({"off_host", "agent_order"})
"""The reasons not to count that are an error of the log all the same:
somebody must look (DM-314, DM-369)."""

OUR_KEY: Final = frozenset({401, 403})
"""The agent's answer to a key it does not take: ours, not its form (DM-384)."""

REFUSED: Final = frozenset({"order_answer", "not_in_form"})
"""The reasons not to count a creation that ask for a probe: whatever the
agent refused it by may be our key (DM-314, DM-392)."""

BY_OUR_KEY: Final[frozenset[Call]] = frozenset({"status", "repeat"})
"""The calls whose answer of ``OUR_KEY`` asks for a probe (DM-391); on
``create_payment`` any refusal does."""

BY_KEY: Final[frozenset[Call]] = BY_OUR_KEY | {"create_payment"}
"""The calls whose answer of ``OUR_KEY`` marks its order (DM-399)."""

WINDOW: Final = 6
"""The last orders of a connection its agent's form is watched by (DM-384):
orders, not answers -- the reconciliation asks one strange order every step."""
RAISED_AT: Final = 3
"""The orders out of form in a window that raise the alarm: half of it, and
the least number that is no longer an order or two."""
CLEARED_AT: Final = 1
"""The orders out of form at most that take the alarm off: below the raise by
two, so an order on the border does not blink in the Panel."""
PASSED: Final = 1000
"""The orders out of a window that are remembered, so that one asked for ever
does not come back into it as new."""
CREATIONS: Final = 1000
"""The last creations refused to our key that are remembered (DM-399):
whoever opens the forms makes any number."""

TOKEN_LEN: Final = 20
"""A run of this many characters with no space and with a digit is taken for
a token (DM-373): above the agent's statuses and codes, below any secret that
could not be guessed."""

UNSCRUBBED: Final = frozenset(
    {"connection", "call", "order", "agent_order", "page_host", "verdict"}
    | {"error_class", "reason", "state", "currency", "raw"}
)
"""The fields of a line whose text is velpay's own word, one of the two ids
that open nothing, or a body scrubbed already (DM-373); any other text of a
line is the agent's."""

T = TypeVar("T")
State = Literal["healthy", "unhealthy", "disabled", "absent", "no_secret"]


class ConnectionFailedError(Exception):
    """A call of a connection failed at the boundary."""

    def __init__(self, connection: str, call: str, kind: str = "no_adapter") -> None:
        super().__init__(f"{connection}: {call} failed")
        self.connection = connection
        self.call = call
        self.kind = kind
        self.answered = False
        """Whether the agent answered the call at all (its HTTP status came):
        an answer, whatever it is, is not the agent down (DM-370)."""
        self.unread = False
        """Whether the agent answered the call and the answer cannot be read
        (DM-384; of a creation, ``not_in_form``, DM-392): it came whole, and
        is no 5xx, no 429, no word of our key. One order's, as far as anybody
        knows: the next one is asked."""
        self.off_host = False
        """Whether the page's action led off the agent's hosts (DM-314)."""
        self.action: PageAction | None = None
        """The action thrown away, for the line alone: its values are taken
        out of it (DM-373)."""


class NotSupportedError(Exception):
    """A socket the core does not support yet: refunds, captures."""


@dataclass(frozen=True)
class Stranded:
    """The payments started on a connection with no adapter (DM-332): how
    many, and the age of the oldest in seconds by the clock of the
    reconciliation -- below zero if the clock went back, as it is."""

    payments: int
    oldest_s: int


@dataclass
class Window:
    """The last ``WINDOW`` orders of one kind of the agent's answers, each
    with whether its last answer was out of form (DM-384), in the order they
    first came: an answer more of an order in it moves nothing. An order
    pushed out does not come back while it is one of the last ``PASSED``."""

    orders: dict[uuid.UUID, bool] = field(default_factory=dict)
    passed: dict[uuid.UUID, None] = field(default_factory=dict)
    raised: bool = False

    def answered(self, order: uuid.UUID, out_of_form: bool) -> None:
        if order in self.passed:
            del self.passed[order]
            self.passed[order] = None  # seen now: forgotten last
            return
        self.orders[order] = out_of_form
        if len(self.orders) > WINDOW:
            oldest = next(iter(self.orders))
            del self.orders[oldest]
            self.passed[oldest] = None
            if len(self.passed) > PASSED:
                del self.passed[next(iter(self.passed))]

    def understood(self, order: uuid.UUID) -> None:
        """An answer in form that is no end: the mark of the order goes, and
        its place with it."""
        if self.orders.get(order):
            del self.orders[order]

    def count(self) -> int:
        return sum(self.orders.values())

    def changed(self) -> bool:
        """Whether the alarm is to change by the orders as they are, and the
        change of it."""
        count = self.count()
        raised = count > CLEARED_AT if self.raised else count >= RAISED_AT
        if raised == self.raised:
            return False
        self.raised = raised
        return True


@dataclass(eq=False)
class Mark:
    """An order our key was refused on (DM-399): when first, and whether a
    probe begun after that has passed."""

    at: float
    passed: bool = False


@dataclass
class KeyRefusals:
    """The orders of a connection our key is refused on, and its alarm
    (DM-399): ``asked`` by ``status`` and ``repeat``, ``creations`` by
    ``create_payment`` -- apart, for they are taken off apart."""

    asked: dict[uuid.UUID, Mark] = field(default_factory=dict)
    creations: dict[uuid.UUID, Mark] = field(default_factory=dict)
    raised: bool = False
    last: tuple[Call, int] | None = None
    """The call and the HTTP status of the last refusal."""

    def marks(self) -> list[Mark]:
        return [*self.asked.values(), *self.creations.values()]

    def refused(
        self, call: Call, order: uuid.UUID, http_status: int, at: float
    ) -> None:
        marked = self.creations if call == "create_payment" else self.asked
        marked.setdefault(order, Mark(at))
        self.last = (call, http_status)
        if len(self.creations) > CREATIONS:
            del self.creations[next(iter(self.creations))]

    def clear(self) -> None:
        self.asked.clear()
        self.creations.clear()

    def count(self) -> int:
        return len(self.asked.keys() | self.creations.keys())


@dataclass
class _Health:
    adapter: Adapter
    failures_allowed: int
    retry_s: float
    timeouts: Mapping[Call, float]
    hosts: frozenset[str]
    person: frozenset[str]
    dropped: frozenset[str]
    repeats: bool = False
    failures: int = 0
    unhealthy_since: float | None = None
    probe_wanted_since: float | None = None
    """When a refusal of an order on ``create_payment`` (DM-314), or of our
    key on a question of a payment started (DM-391), asked for a probe;
    ``None`` -- none asked since the last probe."""
    creation: Window = field(default_factory=Window)
    outcome: Window = field(default_factory=Window)
    key: KeyRefusals = field(default_factory=KeyRefusals)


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


def _order_id(value: object) -> bool:
    return isinstance(value, str) and ORDER_ID.fullmatch(value) is not None


def _holds(value: object, word: str) -> bool:
    """Whether ``word`` is a value anywhere in ``value``, at any depth."""
    if isinstance(value, Mapping):
        return any(_holds(item, word) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_holds(item, word) for item in value)
    return value == word


def _order_in_form(action: PageAction, needed: bool) -> bool:
    """No id of the agent's, or one of its form that is no value of what
    opens the agent's form (DM-369); ``needed`` -- the agent knows its orders
    by that id alone (DM-370): none is not in form."""
    found = action.agent_order
    if found is None:
        return not needed
    return _order_id(found) and not _holds(action.params, found)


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
        and (verdict.agent_order is None or _order_id(verdict.agent_order))
    )


def _unknown(verdict: object, payment_id: uuid.UUID) -> bool:
    return isinstance(verdict, Unknown) and verdict.payment_id == payment_id


def _odd(verdict: object, payment_id: uuid.UUID) -> bool:
    return isinstance(verdict, OrderOdd) and verdict.payment_id == payment_id


def _not_asked(verdict: object, payment_id: uuid.UUID) -> bool:
    return isinstance(verdict, NotAsked) and verdict.payment_id == payment_id


def _repeated(answer: object, payment_id: uuid.UUID) -> bool:
    if isinstance(answer, Ordered):
        return answer.payment_id == payment_id and _order_id(answer.agent_order)
    return _unknown(answer, payment_id) or _odd(answer, payment_id)


def _parsed(verdict: object) -> bool:
    if isinstance(verdict, CallbackRefused):
        if verdict.payment_id is None:
            return verdict.reason in ("unconfirmed", "form")
        return verdict.reason == "form" and isinstance(verdict.payment_id, uuid.UUID)
    if isinstance(verdict, NotOurs):
        return isinstance(verdict.reference, str)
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
        self._refusals = Refusals({*self._package, *connections, *elsewhere})
        self._health: dict[str, _Health] = {}
        self._finishing: dict[str, _Health] = {}
        self._stranded: dict[str, Stranded] = {}
        self._odd: dict[str, int] = {}
        self._asks: dict[str, int] = {}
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
                person=agent.person_fields,
                dropped=agent.dropped_fields,
                repeats=agent.repeats_creation,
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

    def let_go(self, ident: str) -> None:
        """A finishing connection with no payment started (DM-327): its
        adapter -- and the key it holds -- leaves the boundary, its alarms of
        the agent's form (DM-384) and of the key (DM-399) taken off."""
        health = self._finishing[ident]
        for window in (health.creation, health.outcome):
            window.orders.clear()
            self._watched(ident, health, window)
        health.key.clear()
        self._key_cleared(ident, health.key)
        del self._finishing[ident]

    def finished_by_nobody(self, stranded: Mapping[str, Stranded]) -> None:
        """The payments started on connections with no adapter, by connection,
        and the age of the oldest, as the last step of the reconciliation
        counted them (DM-285, DM-332)."""
        self._stranded = {
            ident: counted
            for ident, counted in stranded.items()
            if counted.payments > 0
        }

    def odd_overdue(self, odd: Mapping[str, int]) -> None:
        """The payments past their term whose last answer of the agent was
        odd, by connection, as the reconciliation counted them (DM-314): not
        closed, asked on."""
        self._odd = {ident: n for ident, n in odd.items() if n > 0}

    def asks_due(self, asks: Mapping[str, int]) -> None:
        """The open asks due -- payments at an unpaid end velpay must still
        ask the agent of -- by connection, as the reconciliation counted
        them in the database (DM-319)."""
        self._asks = {ident: n for ident, n in asks.items() if n > 0}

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
        adapter can finish (DM-285), ``stranded_oldest_s`` -- the age of the
        oldest of them in seconds, from its ``created_at`` by the clock of the
        reconciliation (DM-332); ``odd`` -- the payments past their term
        whose last answer of the agent was odd (DM-314); ``confirm`` -- the
        open asks due (DM-319); each only when there are any, a number, no
        order and no amount."""
        found: dict[str, JsonValue] = {}
        named = {
            *self._configured,
            *self._finishing,
            *self._stranded,
            *self._odd,
            *self._asks,
        }
        for ident in sorted(named):
            health = self._health.get(ident)
            entry: dict[str, JsonValue]
            if health is None:
                configured = self._configured.get(ident)
                gone: State = (
                    "no_secret"
                    if configured is not None
                    and configured.enabled
                    and ident not in self._finishing
                    else "disabled"
                    if ident in self._package
                    else "absent"
                )
                entry = {"state": gone, "failures": 0}
            else:
                state: State = (
                    "healthy" if health.unhealthy_since is None else "unhealthy"
                )
                entry = {"state": state, "failures": health.failures}
            stranded = self._stranded.get(ident)
            if stranded is not None:
                entry["stranded"] = stranded.payments
                entry["stranded_oldest_s"] = stranded.oldest_s
            odd = self._odd.get(ident)
            if odd is not None:
                entry["odd"] = odd
            asks = self._asks.get(ident)
            if asks is not None:
                entry["confirm"] = asks
            found[ident] = entry
        return found

    def out_of_form(self, call: Call | None = None) -> list[str]:
        """The connections, offered and finishing, whose agent answers out of
        the form velpay knows (DM-384), by name: in the window of ``call`` --
        ``create_payment`` or ``status``, as its line names it -- or in
        either."""
        return sorted(
            ident
            for ident, health in {**self._health, **self._finishing}.items()
            if (call != "status" and health.creation.raised)
            or (call != "create_payment" and health.outcome.raised)
        )

    def key_refused(self) -> list[str]:
        """The connections, offered and finishing, whose agent refuses our
        key (DM-399), by name."""
        return sorted(
            ident
            for ident, health in {**self._health, **self._finishing}.items()
            if health.key.raised
        )

    def refused_orders(self) -> frozenset[uuid.UUID]:
        """The orders our key was refused on by ``status`` or ``repeat``
        (DM-399): the reconciliation tells those there is nothing to ask of."""
        kept = (*self._health.values(), *self._finishing.values())
        return frozenset(order for health in kept for order in health.key.asked)

    def asked_no_more(self, orders: Collection[uuid.UUID]) -> None:
        """The orders there is nothing to ask of now: their marks go; those
        of a creation stay (DM-399)."""
        for ident, health in {**self._health, **self._finishing}.items():
            for order in health.key.asked.keys() & set(orders):
                del health.key.asked[order]
            self._key_cleared(ident, health.key)

    def limits(self, ident: str) -> Mapping[Call, float]:
        """The timeouts of an offered connection's calls, in seconds."""
        return dict(self._health[ident].timeouts)

    def repeats(self, ident: str) -> bool:
        """Whether the agent of a connection with an adapter knows its orders
        by its own id alone and repeats a creation (DM-370)."""
        health = self._adapter(ident)
        return health is not None and health.repeats

    def refusal(self, ident: str, verdict: object) -> Refusal | None:
        """The kind of the refusal of a callback of ``ident``, whose lines are
        written once in a while (DM-419); ``None`` -- each has its own.
        ``verdict`` -- what ``parse_callback`` gave, ``None`` when it failed."""
        if verdict is None and self._adapter(ident) is None:
            return "unknown_connection"
        if _unconfirmed(verdict):
            return "unconfirmed"
        return "not_ours" if isinstance(verdict, NotOurs) else None

    def refused(self, line: str, ident: str, kind: Refusal) -> int | None:
        """The number of the refusals of ``kind`` since the last ``line`` of
        them, when it is due now (``app.callback_refusals``)."""
        return self._refusals.due(line, ident, kind, self._clock())

    def _adapter(self, ident: str) -> _Health | None:
        """The entry of a connection with an adapter, offered or finishing."""
        health = self._health.get(ident)
        return health if health is not None else self._finishing.get(ident)

    def _failed(
        self,
        ident: str,
        call: Call,
        kind: str,
        event: str,
        reason: str | None,
        http_status: int | None = None,
    ) -> None:
        """Logged for every connection; counted only for an offered one, and
        only with no ``reason`` not to (``_not_counted_reason``). A refusal of
        an order on ``create_payment``, or of our key by ``http_status``
        (``BY_OUR_KEY``), marks the connection for a probe."""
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
        if health is None:
            self._not_counted(ident, call, kind, "finishing")
            return
        if reason is not None:
            self._not_counted(ident, call, kind, reason)
            refused = call == "create_payment" and reason in REFUSED
            wanted = refused or (call in BY_OUR_KEY and http_status in OUR_KEY)
            if wanted and health.probe_wanted_since is None:
                health.probe_wanted_since = self._clock()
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

    def _not_counted(
        self,
        ident: str,
        call: Call,
        verdict: str,
        reason: str,
        refusal: Refusal | None = None,
    ) -> None:
        """An answer that might look like an error and is not counted on
        purpose, and why (TZ 10.8, 10.13); one of ``LOUD`` is an error of
        the log all the same. ``refusal`` -- of a callback, once in a while
        (DM-419)."""
        ctx: dict[str, JsonValue] = {
            "connection": ident,
            "call": call,
            "verdict": verdict,
            "counted": False,
            "reason": reason,
        }
        if refusal is not None:
            count = self.refused("connection.health", ident, refusal)
            if count is None:
                return
            ctx["refused"] = count
        self._line(
            logging.ERROR if reason in LOUD else logging.INFO, "connection.health", ctx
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

    def _created(self, ident: str, order: uuid.UUID, out_of_form: bool) -> None:
        """An answer to a creation of ``order``, for the agent's form."""
        health = self._adapter(ident)
        if health is not None:
            health.creation.answered(order, out_of_form)
            self._watched(ident, health, health.creation)

    def _ended(self, ident: str, order: uuid.UUID, verdict: object) -> None:
        """An answer of the agent on the outcome of ``order``, for its form;
        ``None`` -- one that cannot be read."""
        health = self._adapter(ident)
        if health is None:
            return
        if isinstance(verdict, NotAsked):
            return
        window = health.outcome
        if isinstance(verdict, Unknown) or (
            isinstance(verdict, Verified) and verdict.result == "pending"
        ):
            window.understood(order)
        else:
            window.answered(order, not isinstance(verdict, Verified))
        self._watched(ident, health, window)

    def _watched(self, ident: str, health: _Health, window: Window) -> None:
        """The alarm of a window after an answer, its change a line."""
        if not window.changed():
            return
        answers, count = len(window.orders), window.count()
        call: Call = "status" if window is health.outcome else "create_payment"
        self._line(
            logging.ERROR,
            "connection.answers",
            {
                "connection": ident,
                "call": call,
                "state": "raised" if window.raised else "cleared",
                "out_of_form": count,
                "answers": answers,
                "share": 100 * count // answers if answers else 0,
            },
        )

    def _key_answered(
        self, ident: str, call: Call, order: uuid.UUID, trace: Trace, failed: bool
    ) -> None:
        """What an answer to a call of ``BY_KEY`` says of our key (DM-399): a
        failure by ``OUR_KEY`` marks its order and may raise the alarm; no
        answer, 429 and 5xx say nothing."""
        health, http_status = self._adapter(ident), trace.http_status
        if health is None or http_status is None:
            return
        key = health.key
        if failed and http_status in OUR_KEY:
            now = self._clock()
            again = any(
                mark.passed
                if ident in self._health
                else now - mark.at >= health.retry_s
                for mark in key.marks()
            )
            key.refused(call, order, http_status, now)
            if again and not key.raised:
                key.raised = True
                self._key_line(ident, key)
            return
        if call == "create_payment":
            if not failed:
                key.creations.clear()
        elif http_status != TOO_MANY and http_status < 500:
            key.asked.pop(order, None)
        self._key_cleared(ident, key)

    def _key_cleared(self, ident: str, key: KeyRefusals) -> None:
        """The alarm of our key taken off once no order is marked."""
        if key.raised and not key.count():
            key.raised = False
            self._key_line(ident, key)

    def _key_line(self, ident: str, key: KeyRefusals) -> None:
        call, http_status = key.last or (None, None)
        self._line(
            logging.ERROR,
            "connection.key",
            {
                "connection": ident,
                "call": call,
                "http_status": http_status,
                "state": "raised" if key.raised else "cleared",
                "refused": key.count(),
            },
        )

    def _state(self, ident: str, state: State, failures: int) -> None:
        self._line(
            logging.WARNING if state == "unhealthy" else logging.INFO,
            "connection.state",
            {"connection": ident, "state": state, "failures": failures},
        )

    def _line(self, level: int, event: str, ctx: dict[str, JsonValue]) -> None:
        """One line of the boundary; on a server other than the test one its
        fields are taken by ``ALLOWED`` (TZ 10.13); on any, a text of the
        agent's is scrubbed (DM-373)."""
        ctx = {
            key: _words(value, frozenset(), frozenset())
            if isinstance(value, str) and key not in UNSCRUBBED
            else value
            for key, value in ctx.items()
        }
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
        agent_order: str | None,
        trace: Trace,
        verdict: str,
        error: str | None = None,
        result: object = None,
        refusal: Refusal | None = None,
    ) -> None:
        """The line of one call: ``agent.call`` (DM-313); a callback's order
        is the payment of its ``Verified`` (DM-321); the agent's id of the
        order -- the one given to the call, or that of its result -- only
        where there is one (DM-369); the raw body on the test server by
        ``_written``, with nothing of ``result`` that opens the agent's form
        (DM-373); of the ``refusal`` of a callback -- once in a while
        (DM-419)."""
        count = None
        if refusal is not None:
            count = self.refused(f"agent.call {call}", ident, refusal)
            if count is None:
                return
        if order is None and isinstance(result, Verified):
            order = result.payment_id
        if agent_order is None and isinstance(result, (PageAction, Verified)):
            agent_order = None if error else result.agent_order
        if isinstance(result, Ordered):
            agent_order = result.agent_order
        secret = _values(result) if isinstance(result, PageAction) else frozenset()
        kept = frozenset(
            word
            for word in (None if order is None else str(order), agent_order)
            if word is not None
        )
        ctx: dict[str, JsonValue] = {
            "connection": ident,
            "call": call,
            "order": None if order is None else str(order),
            "http_status": trace.http_status,
            "agent_status": _said(trace.agent_status, secret, kept),
            "reason_code": _said(trace.reason_code, secret, kept),
            "verdict": verdict,
            "error_class": error,
        }
        if count is not None:
            ctx["refused"] = count
        if isinstance(result, Verified):
            ctx["amount"] = result.amount
            ctx["currency"] = result.currency
        if agent_order is not None:
            ctx["agent_order"] = agent_order
        if isinstance(result, PageAction):
            host = _host(result.url)
            health = self._adapter(ident)
            if host is not None:
                known = health is not None and host in health.hosts
                ctx["page_host"] = host if known else _word(host, secret, kept)
        if self._raw:
            ctx.update(_written(trace.raw, self._adapter(ident), secret, kept))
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
        agent_order: str | None = None,
        body: bytes | None = None,
        refusal: Callable[[object], Refusal | None] = lambda _: None,
    ) -> T:
        """One call of an adapter behind the trap, and its line: a ``Trace``
        set for this call alone and reset after it, never inherited by the
        next one (DM-313); ``body`` -- what came to a callback, kept as raw
        on the test server; ``refusal`` -- whether its result, ``None`` of a
        failure, is a refused callback (DM-419)."""
        trace = Trace(keep_raw=self._raw)
        if self._raw and body is not None:
            trace.raw = body
        token = TRACE.set(trace)
        try:
            try:
                result, blocked = await self._guarded(ident, call, make, in_form, trace)
            except ConnectionFailedError as failed:
                failed.answered = trace.http_status is not None
                self._outcome(
                    ident,
                    call,
                    order,
                    agent_order,
                    trace,
                    "error",
                    failed.kind,
                    failed.action,
                    refusal(None),
                )
                if call in BY_KEY and order is not None:
                    self._key_answered(ident, call, order, trace, True)
                raise
            kind = "blocked" if blocked else None
            self._outcome(
                ident,
                call,
                order,
                agent_order,
                trace,
                _verdict(result),
                kind,
                result,
                refusal(result),
            )
            if call in BY_KEY and order is not None:
                self._key_answered(ident, call, order, trace, False)
            return result
        finally:
            TRACE.reset(token)

    async def _guarded(
        self,
        ident: str,
        call: Call,
        make: Callable[[Adapter], Awaitable[T]],
        in_form: Callable[[object], bool],
        trace: Trace,
    ) -> tuple[T, bool]:
        """The trap itself (TZ 10.8): the result, and whether the loop stood
        still past the limit over an unconfirmed callback (DM-287); a failure
        counted or not by ``trace`` (DM-314)."""
        health = self._adapter(ident)
        if health is None:
            raise ConnectionFailedError(ident, call)
        limit = health.timeouts[call]
        started = time.monotonic()
        try:
            result = await asyncio.wait_for(make(health.adapter), limit)
        except Exception as error:  # the trap of the boundary (TZ 10.8)
            kind = type(error).__name__
            reason = _not_counted_reason(call, trace, False)
            broken = isinstance(error, (TimeoutError, httpx.TransportError))
            unread = _is_unread(reason, trace) and not broken
            if call == "create_payment":
                unread = unread and not isinstance(error, OrderRefusedError)
                reason = "not_in_form" if unread else reason
            self._failed(
                ident, call, kind, "connection.error", reason, trace.http_status
            )
            failed = ConnectionFailedError(ident, call, kind)
            failed.unread = unread
            raise failed from None
        if time.monotonic() - started > limit:
            if _unconfirmed(result):
                # The loop stood still -- a fact to see in the log -- but over
                # a request nothing confirms: anyone may send it, so it never
                # counts (DM-287). It is answered as any unconfirmed one.
                self._failed(
                    ident, call, "blocked", "connection.blocked", "blocked_unconfirmed"
                )
                return result, True
            reason = _not_counted_reason(call, trace, False)
            self._failed(
                ident, call, "blocked", "connection.blocked", reason, trace.http_status
            )
            raise ConnectionFailedError(ident, call, "blocked")
        if not in_form(result):
            reason = _not_counted_reason(call, trace, True)
            self._failed(
                ident, call, "form", "connection.error", reason, trace.http_status
            )
            thrown = _thrown_away(ident, call, "form", result)
            thrown.unread = _is_unread(reason, trace)
            thrown.off_host = reason == "off_host"
            raise thrown
        if isinstance(result, PageAction) and not _order_in_form(
            result, health.repeats
        ):
            self._failed(ident, call, "agent_order", "connection.error", "agent_order")
            raise _thrown_away(ident, call, "agent_order", result)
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
        try:
            action = await self._call(
                ident,
                "create_payment",
                lambda a: a.create_payment(request),
                lambda found: _page_action(found, hosts),
                order=request.payment_id,
            )
        except ConnectionFailedError as failed:
            if failed.off_host or failed.unread or failed.kind == "agent_order":
                self._created(ident, request.payment_id, True)
            raise
        self._succeeded(ident, "create_payment")
        self._created(ident, request.payment_id, False)
        return action

    async def status(
        self, ident: str, payment_id: uuid.UUID, agent_order: str | None = None
    ) -> Verified | Unknown | OrderOdd | NotAsked:
        """``agent_order`` -- the agent's id kept at the payment, or ``None``
        (DM-369). ``Unknown`` -- the agent has no such order -- is an answer in form,
        a success of the connection (DM-260). ``OrderOdd`` -- an answer of
        this order not of the agent's form -- is neither a success nor an
        error (DM-281): one order is not the connection. The caller asks
        ``odd_is_the_order`` once for all the odd answers of its step.
        ``NotAsked`` -- the adapter needs an id the payment has not -- is
        neither too: nobody was called (DM-369); only an agent that declares
        ``repeats_creation`` may need one (DM-370)."""
        repeats = self.repeats(ident)
        try:
            verdict = await self._call(
                ident,
                "status",
                lambda a: a.status(payment_id, agent_order),
                lambda v: (
                    _verified(v, payment_id)
                    or _unknown(v, payment_id)
                    or _odd(v, payment_id)
                    or (repeats and _not_asked(v, payment_id))
                ),
                order=payment_id,
                agent_order=agent_order,
            )
        except ConnectionFailedError as failed:
            if failed.unread:
                self._ended(ident, payment_id, None)
            raise
        self._ended(ident, payment_id, verdict)
        if isinstance(verdict, OrderOdd):
            self._not_counted(ident, "status", "order_odd", "order_odd")
        elif isinstance(verdict, NotAsked):
            self._not_counted(ident, "status", "not_asked", "not_asked")
        else:
            self._succeeded(ident, "status")
        return verdict

    async def repeat(
        self, ident: str, request: PaymentRequest
    ) -> Ordered | Unknown | OrderOdd:
        """The creation of ``request`` asked of the agent again (DM-370), for
        the id of the order alone, of an offered connection or a finishing
        one: a payment started is finished on either. Never counted, in
        neither direction."""
        answer = await self._call(
            ident,
            "repeat",
            lambda a: cast(Repeats, a).repeat(request),
            lambda found: _repeated(found, request.payment_id),
            order=request.payment_id,
        )
        if isinstance(answer, OrderOdd):
            self._not_counted(ident, "repeat", "order_odd", "order_odd")
        if not isinstance(answer, Unknown):
            self._created(ident, request.payment_id, isinstance(answer, OrderOdd))
        return answer

    async def odd_is_the_order(self, ident: str) -> bool:
        """After odd answers of a connection's orders: one ``probe`` (DM-281).
        In form -- the agent answers as itself, so the odd answers are of
        their orders: true, and nothing counted. Not in form -- the format
        changed: one error of the connection, counted and logged as any;
        false. Once a step of the reconciliation, however many odd answers:
        never a call of the agent per odd order."""
        return await self._probed(ident)

    async def _probed(self, ident: str) -> bool:
        """One ``probe``: whether it passed. Of an offered connection it says
        of our key too (DM-399): passed -- of the orders marked before it
        began; failed -- the marks go, unless the alarm is raised."""
        health = self._health.get(ident)
        before = [] if health is None else health.key.marks()
        try:
            await self._call(ident, "probe", lambda a: a.probe(), _none)
        except ConnectionFailedError:
            if health is not None and not health.key.raised:
                health.key.clear()
            return False
        for mark in before:
            mark.passed = True
        self._succeeded(ident, "probe")
        return True

    async def parse_callback(
        self, ident: str, request: RawRequest
    ) -> Verified | NotOurs | CallbackRefused:
        """A request not confirmed (``unconfirmed``: no signature that
        holds, whatever the body) is not the connection's error -- anyone may
        send it, and it must not take a merchant down. Nor, since DM-314, is
        a confirmed request not of the agent's form (``form``): on the test
        server the signing key is public, and the agent does not send it
        again on our 503 -- the reconciliation finishes the payment. A parse
        that blocked the loop is logged (``connection.blocked``); unconfirmed,
        it is answered as such (DM-287). Whatever comes of it, the counter
        does not move, a success takes nothing off it (DM-370)."""
        verdict = await self._call(
            ident,
            "parse_callback",
            lambda a: a.parse_callback(request),
            _parsed,
            body=request.body,
            refusal=lambda found: self.refusal(ident, found),
        )
        refusal = self.refusal(ident, verdict)
        if isinstance(verdict, CallbackRefused):
            reason = "form" if verdict.reason == "form" else "unconfirmed"
            self._not_counted(
                ident, "parse_callback", f"refused:{reason}", reason, refusal
            )
            if verdict.payment_id is not None:
                self._ended(ident, verdict.payment_id, verdict)
        elif isinstance(verdict, NotOurs):
            self._not_counted(ident, "parse_callback", "not_ours", "not_ours", refusal)
        else:
            self._ended(ident, verdict.payment_id, verdict)
        return verdict

    async def callback_reply(self, ident: str, verdict: Verified | NotOurs) -> RawReply:
        """The adapter's reply, or ``NOT_TAKEN`` when it cannot make one."""
        ours = verdict if isinstance(verdict, Verified) else None
        try:
            return await self._call(
                ident,
                "callback_reply",
                lambda a: a.callback_reply(verdict),
                _reply,
                order=None if ours is None else ours.payment_id,
                agent_order=None if ours is None else ours.agent_order,
                refusal=lambda _: self.refusal(ident, verdict),
            )
        except ConnectionFailedError:
            return NOT_TAKEN

    async def refund(self, ident: str, payment_id: uuid.UUID) -> None:
        raise NotSupportedError("refund is a socket: not supported")

    async def capture(self, ident: str, payment_id: uuid.UUID) -> None:
        raise NotSupportedError("capture is a socket: not supported")

    # -- trying again ---------------------------------------------------------

    async def probe_due(self) -> None:
        """One ``probe()`` of every unhealthy connection whose ``retry_s``
        has passed, and of every healthy one a refusal of an order or of our
        key marked ``retry_s`` ago or more (DM-314, DM-391); the mark is taken
        off by the probe."""
        now = self._clock()
        for ident, health in sorted(self._health.items()):
            since = health.unhealthy_since
            wanted = health.probe_wanted_since
            if since is not None:
                if now - since < health.retry_s:
                    continue
            elif wanted is None or now - wanted < health.retry_s:
                continue
            health.probe_wanted_since = None
            await self._probed(ident)

    async def monitor(self, every_s: float = 1.0) -> None:
        """``probe_due`` for ever, every ``every_s``: the app's task."""
        while True:
            await self.probe_due()
            await asyncio.sleep(every_s)


def _unconfirmed(result: object) -> bool:
    """A callback no signature confirms (DM-278): it says nothing of the
    agent, and nothing of it -- its form, its time -- counts (DM-287)."""
    return isinstance(result, CallbackRefused) and result.reason == "unconfirmed"


def _not_counted_reason(call: Call, trace: Trace, out_of_form: bool) -> str | None:
    """Why a failure of ``call`` is not counted, or ``None``: counted (TZ
    10.8, DM-314; the module's docstring). ``out_of_form`` -- the adapter's
    result is not in form, an action of the page off the agent's hosts."""
    reason = NEVER_COUNTED.get(call)
    if reason is not None:
        return reason
    status = trace.http_status
    if status == TOO_MANY:
        return "rate_limited"
    if call in ANSWERED and status is not None and status < 500:
        return (
            "off_host" if out_of_form and call == "create_payment" else "order_answer"
        )
    return None


def _is_unread(reason: str | None, trace: Trace) -> bool:
    """Whether a failure of a call is an answer of the agent nobody can
    read (DM-384), by the ``reason`` it is not counted: ``order_answer`` is
    any below 5xx but 429; our key is not the agent's form."""
    return reason == "order_answer" and trace.http_status not in OUR_KEY


def _thrown_away(
    ident: str, call: Call, kind: str, result: object
) -> ConnectionFailedError:
    """The failure of a call whose result is not in form, an action kept with
    it for its line (DM-373)."""
    failed = ConnectionFailedError(ident, call, kind)
    if isinstance(result, PageAction):
        failed.action = result
    return failed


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
    if isinstance(result, NotAsked):
        return "not_asked"
    if isinstance(result, Ordered):
        return "ordered"
    if isinstance(result, NotOurs):
        return "not_ours"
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
        trace.raw = response.content


def _written(
    body: bytes | None,
    health: _Health | None,
    secret: frozenset[str],
    kept: frozenset[str],
) -> dict[str, JsonValue]:
    """What a line of the test server holds of a raw body (DM-321): ``raw``
    -- the body with the fields of a person taken out (``_redacted``) and
    what opens the agent's form too (``_scrubbed``, DM-373), or
    ``null`` when no body came; ``raw_bytes`` alone -- its length -- for a
    body the strict reading does not take, or of a connection with no
    adapter: nobody declared its fields, so nothing of it is written."""
    if body is None:
        return {"raw": None}
    if health is None:
        return {"raw_bytes": len(body)}
    try:
        return {"raw": _redacted(body, health.person, health.dropped, secret, kept)}
    except (ValueError, RecursionError):  # not JSON, a key twice, too deep
        return {"raw_bytes": len(body)}


_ADDRESS: Final = re.compile(
    r"""(?<![A-Za-z0-9+.-])[A-Za-z0-9+.-]*://(?P<rest>[^\s"'<>]*)"""
)
"""An address of any scheme, up to a space or a quote. It starts where a run
of the characters of a scheme starts, never inside one: a body anyone may send
is read in the time of its length."""

INSIDE_LEN: Final = 8
"""A value of an action's ``params`` this long is looked for inside a longer
run too; a shorter one, only as a whole run -- ``1`` or ``uk`` is in half the
words of a body."""


def _host(url: object) -> str | None:
    """The host of an address, or ``None``: never its user, port or path."""
    if not isinstance(url, str):
        return None
    try:
        return urlsplit(url).hostname
    except ValueError:  # a broken bracket of IPv6
        return None


def _strings(value: object) -> frozenset[str]:
    """Every string that is a value in ``value``, at any depth, but the
    empty one."""
    if isinstance(value, Mapping):
        return frozenset().union(*map(_strings, value.values()))
    if isinstance(value, (list, tuple)):
        return frozenset().union(*map(_strings, value))
    return frozenset({value}) if isinstance(value, str) and value else frozenset()


def _values(action: PageAction) -> frozenset[str]:
    """What opens the agent's form of an order: the values of ``params``; the
    address is known by its form (``_ADDRESS``)."""
    return _strings(action.params)


def _word(run: str, secret: frozenset[str], kept: frozenset[str]) -> str:
    """One run of characters with no space and no address in it (DM-373)."""
    if run in kept:
        return run
    token = len(run) >= TOKEN_LEN and any(char.isdigit() for char in run)
    return "***" if token or run in secret else run


def _run(run: str, secret: frozenset[str], kept: frozenset[str]) -> str:
    """One run with no space: each address in it by its host alone, the rest
    by ``_word``."""
    found, at = "", 0
    for address in _ADDRESS.finditer(run):
        found += _word(run[at : address.start()], secret, kept)
        found += f"https://{_host('//' + address['rest']) or '***'}/***"
        at = address.end()
    return found + _word(run[at:], secret, kept)


def _words(text: str, secret: frozenset[str], kept: frozenset[str]) -> str:
    """A text with nothing in it that opens the agent's form (DM-373)."""
    if text in secret:
        return "***"
    for value in secret:
        if len(value) >= INSIDE_LEN and not any(value in word for word in kept):
            text = text.replace(value, "***")
    return "".join(
        part if part.isspace() else _run(part, secret, kept)
        for part in re.split(r"(\s+)", text)
    )


def _said(text: str | None, secret: frozenset[str], kept: frozenset[str]) -> str | None:
    return None if text is None else _words(text, secret, kept)


def _scrubbed(value: object, secret: frozenset[str], kept: frozenset[str]) -> object:
    """A document of JSON with every text of it, the names of the fields
    too, by ``_words`` (DM-373); a number stays as it came -- its text is the
    stand's evidence (TZ 13.3) -- unless it is a value of the action."""
    if isinstance(value, dict):
        return {
            _words(str(key), secret, kept): _scrubbed(item, secret, kept)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_scrubbed(item, secret, kept) for item in value]
    if isinstance(value, Number):  # a ``str`` too: before any other text
        return "***" if str(value) in secret else value
    return _words(value, secret, kept) if isinstance(value, str) else value


def _redacted(
    body: bytes,
    person: frozenset[str],
    dropped: frozenset[str],
    secret: frozenset[str],
    kept: frozenset[str],
) -> str:
    """The body read as JSON, every value of a field of ``person`` ``***``,
    every field of ``dropped`` gone, at any depth, the rest by ``_scrubbed``,
    and written back: compact,
    the keys in their order, every number as the text it came in;
    ``ValueError`` if the body is not JSON to the strict reading."""
    document = strict_loads(body, numbers=True)
    return _dump(_scrubbed(_cleaned(document, person, dropped), secret, kept))


def _cleaned(value: object, person: frozenset[str], dropped: frozenset[str]) -> object:
    if isinstance(value, dict):
        return {
            key: "***" if key in person else _cleaned(item, person, dropped)
            for key, item in value.items()
            if key not in dropped
        }
    if isinstance(value, list):
        return [_cleaned(item, person, dropped) for item in value]
    return value


def _dump(value: object) -> str:
    """JSON of what ``strict_loads(..., numbers=True)`` gives, a ``Number``
    as its own text."""
    if isinstance(value, Number):
        return str(value)
    if isinstance(value, dict):
        pairs = (f"{_dump(str(key))}:{_dump(item)}" for key, item in value.items())
        return "{" + ",".join(pairs) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_dump(item) for item in value) + "]"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if value is None:
        return "null"
    if isinstance(value, str):
        return json.dumps(value)
    raise ValueError(f"{type(value).__name__} is not of a JSON document")


def _log_change() -> None:
    logger.info(
        "the available connections changed", extra={"event": "channels.changed"}
    )
