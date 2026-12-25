"""What a type of an agent is and what its adapter does, in the core's words
only.

The configuration has three layers (TZ 10.2): the type of an agent, a
connection, a profile. The first is data over the bricks (DM-371, TZ 10.1):
the registry makes an ``AgentType`` of the agent's file in the package -- the
schema of a connection's ``params``, the schema of the connection's secrets,
the codes of the agent's methods, and the ``factory`` that makes the adapter
of one connection (DM-258).

An agent's dictionary -- its name and the terms of its API -- is the ``words``
of its file, the list the guard of the agents' words reads (par0 10) and the
registry too: there is one.

An adapter is an object per connection (``Adapter``): it gets its own
connection -- identifier, parameters, secrets, never another's -- and the
core's one HTTP client (``HttpClient``; it imports no library of the network
itself, ci/check_adapter_imports.py). Every call takes and gives only the
core's types below: nothing of the agent's form leaves the adapter, and what
the agent sends that the core does not know is dropped by the adapter, never
carried (TZ 10.1, 10.7). The core calls an adapter only through the boundary
(``app.agents.boundary``): a timeout and a trap on every call, the form of
what comes back checked.

The agent's own id of an order, where it has one (DM-369): an opaque string
the adapter gives with the action of a payment made (``PageAction``) and with
a verdict (``Verified``) that names it. The core keeps the first at the
payment, compares the second with it, and gives it back to ``status``. An
agent that knows its orders by velpay's payment id gives none.

An agent that knows its orders by its own id alone declares
``repeats_creation`` (DM-370): asked to create a payment again with the same
key -- velpay's payment id -- and the same fields, it answers with the same
order. Its adapter has one call more, ``Repeats.repeat``: the way to the id
when the answer to the creation was lost.

The decimals of a currency by ISO 4217 are ``minor_units``, given here for
the adapters (DM-262).

The sockets of a refund and of the capture of a blocked amount (TZ 10.1) are
the boundary's: it refuses them before any adapter is called.

What the agent said is the log's (TZ 10.13, DM-313): the boundary opens a
``Trace`` for each call and writes one line of its outcome. The HTTP status
and the body of the agent's answer the boundary takes itself, from the
core's client; the agent's own status and code of reason only the adapter
knows -- it gives them by ``note``, and only from an answer whose signature
holds: before that, they are the words of whoever sent it. The fields of a
person in a raw body, and the fields never written at all, only the adapter
knows too -- it declares them in its type (``person_fields``,
``dropped_fields``), and the boundary takes them out of every raw body
before the line is written (TZ 10.13, 13.11, DM-321).

``Stand`` is the other thing a package of an agent may declare instead of an
adapter (DM-368): what the measurement page of a test server needs to open
the agent's embedded form. It is no adapter -- no connection, no channel and
no payment can name it.
"""

import uuid
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol

import httpx
from pydantic import BaseModel, JsonValue

from app.iso4217 import minor_units as minor_units

HttpClient = httpx.AsyncClient
"""The core's client, the only way an adapter reaches its agent."""


@dataclass
class Trace:
    """What one call of an adapter saw, for its line of the log (DM-313):
    set and reset by the boundary around each call, never inherited."""

    keep_raw: bool = False
    """The test server's log keeps the raw bodies (TZ 10.13), the fields of
    a person taken out (DM-321); production's never reads them."""
    http_status: int | None = None
    raw: bytes | None = None
    """The body as it came, in memory only: never written as it is."""
    agent_status: str | None = None
    reason_code: str | None = None


TRACE: ContextVar[Trace | None] = ContextVar("velpay_agent_trace", default=None)
"""The trace of the call running in this context, or none."""


def note(status: str, code: str) -> None:
    """The agent's status and code of reason of the answer being read -- to
    be called only once its signature holds (TZ 10.13, 13.11)."""
    trace = TRACE.get()
    if trace is not None:
        trace.agent_status = status
        trace.reason_code = code


# ``minor_units(currency)`` -- the decimals of a currency by ISO 4217, from
# the core's table (``app.iso4217``), or ``None`` for no money currency: an
# adapter turns the core's whole minor units into its agent's decimals and
# back by it (TZ 13.4, DM-262), the fence letting it import this module alone.

Call = Literal[
    "create_payment", "parse_callback", "callback_reply", "status", "probe", "repeat"
]
"""The calls of an adapter, each under its own timeout."""

Result = Literal["approved", "declined", "cancelled", "expired", "pending", "failed"]
"""The closed set of what a payment came to, in the core's words; an adapter
translates the agent's statuses into it (the table is the data of its file)."""

RESULTS: tuple[Result, ...] = (
    "approved",
    "declined",
    "cancelled",
    "expired",
    "pending",
    "failed",
)


@dataclass(frozen=True)
class Connection:
    """One connection as its adapter gets it: its own identifier, parameters
    and secrets -- never the secrets of another connection, never the
    settings of the service (TZ 10.4)."""

    id: str
    params: BaseModel
    secrets: BaseModel

    def __repr__(self) -> str:
        """The secrets' model is the adapter's: its repr is not trusted to
        hide them, so the connection's repr never shows them."""
        return f"Connection(id={self.id!r}, params={self.params!r}, secrets=...)"


@dataclass(frozen=True)
class PaymentRequest:
    """A payment to create: velpay's id of it is the order's reference at the
    agent (TZ 5.6); the amount charged in minor units of ``currency``;
    ``lifetime_s`` -- how long the attempt lives at the agent, the
    connection's ``attempt.lifetime_s`` (TZ 13.13): the adapter gives the
    agent this number and the core expires the attempt by the same one;
    ``item_name`` -- the name of the one item at the agent, the Brand's text
    ``item_name`` in the invoice's language (TZ 13.12, DM-262): the payer sees
    it on the agent's form, and no adapter holds a text of its own;
    ``created_at`` -- the moment of the attempt: an adapter that repeats a
    creation counts whatever it sends of time from it, never from its own
    clock, so a repeat is the same request (DM-370)."""

    payment_id: uuid.UUID
    charge: int
    currency: str
    method: str
    lang: str
    item_name: str
    callback_url: str
    lifetime_s: int
    created_at: datetime


@dataclass(frozen=True)
class PageAction:
    """What the page does to pay (TZ 5.6), one of three kinds (DM-261):

    * ``external`` -- ``url``, a page of the agent the product opens in an
      external window (contract 3.5, ``velpay.open_external``);
    * ``frame`` -- ``url``, a page of the agent the page shows in its own
      frame;
    * ``embedded`` -- ``params``, what opens the agent's own form: the page
      puts it up in a document of its own (DM-372, ``app.page_view``).

    The address of ``external`` and ``frame`` is on a host of the agent's
    ``external_hosts``; the boundary checks it (``app.agents.boundary``).

    ``agent_order`` -- the agent's own id of the order, ``None`` where the
    order is known by velpay's payment id alone (DM-369): 1-255 of
    ``A-Z a-z 0-9 _ . -``, never a value of ``params`` -- a secret of the
    form is no id. It is the core's, never the page's."""

    kind: Literal["embedded", "frame", "external"]
    params: Mapping[str, JsonValue] = field(default_factory=dict)
    url: str | None = None
    agent_order: str | None = None


class OrderRefusedError(Exception):
    """The agent refused to create this one order (DM-392): its answer is in
    the form velpay knows a refusal of an order by -- its sum, its currency,
    its number. Raised by ``create_payment`` alone; any other answer without
    an action is not of the agent's form, and raises as anything else."""


@dataclass(frozen=True)
class RawRequest:
    """A callback of the agent as it came; its body is never stored."""

    headers: Mapping[str, str]
    body: bytes


@dataclass(frozen=True)
class Verified:
    """What a payment came to, checked by the adapter: signature, reference,
    status, amount and currency of the agent's own answer; ``agent_order`` --
    the agent's id of the order it speaks of, if it names one (DM-369): one
    other than the payment's is not of the payment (``app.settle``)."""

    payment_id: uuid.UUID
    result: Result
    amount: int
    currency: str
    agent_order: str | None = None


@dataclass(frozen=True)
class Unknown:
    """The agent does not know the payment (reconciliation, DM-260): it never
    got the order. An answer, not an error of the connection."""

    payment_id: uuid.UUID


@dataclass(frozen=True)
class OrderOdd:
    """The agent answered of one order, and the answer is not of its form
    (DM-281): a signature that does not hold, another order, no status and no
    "not found", a status or an amount not of the agent. Not an error of the
    connection by itself -- one order is not the connection; the boundary
    asks ``probe`` once to tell one odd order from a format changed."""

    payment_id: uuid.UUID


@dataclass(frozen=True)
class NotAsked:
    """The agent was not asked (DM-369): it knows its orders by its own id
    alone, and the payment has none -- its answer to the creation never came.
    Says nothing of the agent and nothing of the order: the payment is not
    closed by it."""

    payment_id: uuid.UUID


@dataclass(frozen=True)
class Ordered:
    """The answer to a creation repeated (DM-370): the agent's own id of the
    payment's order, and nothing that opens its form -- the page was never
    given one, and is not now."""

    payment_id: uuid.UUID
    agent_order: str


@dataclass(frozen=True)
class NotOurs:
    """A callback confirmed by the agent -- its signature holds -- of no
    payment of velpay (DM-370): an event of another kind, or an order whose
    reference is not of velpay's form (another site of the merchant).
    Taken, and nothing is written. ``reference`` -- what the adapter needs of
    it for its reply; the core never reads nor logs it."""

    reference: str = ""


@dataclass(frozen=True)
class CallbackRefused:
    """A callback the adapter could not take (DM-278).

    * ``unconfirmed`` -- the request is not confirmed by the agent: not JSON
      of an object, a signed field missing or not of its type, no signature,
      or a signature that does not hold. It says nothing of the agent --
      anyone may send it -- and is never an error of the connection;
    * ``form`` -- the signature holds, and what it confirms is not the
      agent's form (an account, a reference, a status, an amount not of the
      agent): the agent changed its format. Never counted either (DM-314); it
      is one of the orders the boundary watches the agent's form by (DM-384).

    ``payment_id`` -- of a ``form`` whose reference, signed, is a payment id
    of velpay's; ``None`` where none was read, and always of an
    ``unconfirmed``.
    """

    reason: Literal["unconfirmed", "form"]
    payment_id: uuid.UUID | None = None


@dataclass(frozen=True)
class RawReply:
    """The answer to the agent's callback, as it goes."""

    status: int
    headers: Mapping[str, str]
    body: bytes


class Adapter(Protocol):
    """The calls of an adapter of one connection."""

    async def create_payment(self, request: PaymentRequest) -> PageAction:
        """The payment at the agent and how the page opens its form;
        ``OrderRefusedError`` -- the agent's refusal of this one order."""
        ...

    async def parse_callback(
        self, request: RawRequest
    ) -> Verified | NotOurs | CallbackRefused:
        """A callback checked: its outcome, that it is of no payment of
        velpay, or why it is not taken."""
        ...

    async def callback_reply(self, verdict: Verified | NotOurs) -> RawReply:
        """The answer that tells the agent its callback is taken. The core
        asks for it only when it takes the callback; a callback it does not
        take it answers itself, not 2xx (DM-260)."""
        ...

    async def status(
        self, payment_id: uuid.UUID, agent_order: str | None = None
    ) -> Verified | Unknown | OrderOdd | NotAsked:
        """What the payment came to, asked of the agent (reconciliation),
        ``Unknown`` when the agent has no such order, ``OrderOdd`` when its
        answer of this order is not of its form. An answer not of the agent at
        all (not 200, not JSON of an object) raises. ``agent_order`` -- the
        id kept at the payment, ``None`` with none: an adapter that cannot
        ask without it answers ``NotAsked`` and calls nobody (DM-369)."""
        ...

    async def probe(self) -> None:
        """A call of service that raises unless the agent answers in form --
        how an unhealthy connection is tried again."""
        ...


class Repeats(Protocol):
    """The call more of an adapter whose type declares ``repeats_creation``
    (DM-370)."""

    async def repeat(self, request: PaymentRequest) -> Ordered | Unknown | OrderOdd:
        """The creation of ``request`` asked again with the same key,
        velpay's payment id: ``Ordered`` -- the order's id; ``Unknown`` --
        the agent refused to create it, so it has no such order;
        ``OrderOdd`` -- an answer that says neither. No answer, or one not of
        the agent, raises."""
        ...


@dataclass(frozen=True)
class EmbeddedForm:
    """How the page puts up the form of an agent (DM-372): the address of the
    agent's script, the names it is called by, and the sources of the policy
    of the document it is in, by directive. Nothing of it is a secret."""

    script: str
    start: str
    create: str
    option: str
    sources: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True)
class Lifetime:
    """The least and the most seconds an attempt to pay may live at an agent
    (DM-409); ``None`` -- the agent names no bound of that side."""

    min_s: int | None = None
    max_s: int | None = None


@dataclass(frozen=True)
class AgentType:
    """The type of an agent, as the registry makes it of the agent's file.

    ``name`` is the name of the file and the ``type`` a
    connection of the package names; ``params`` checks a connection's
    ``params`` and ``secrets`` its entry of ``VELPAY_CONNECTION_SECRETS``;
    ``methods`` are the codes a channel may name as its ``method``;
    ``external_hosts`` are the hosts of the agent's pages a product may open
    in an external window (contract 3.5, 4.7: lower-case DNS names, no
    scheme, port or wildcard -- the form of the data checks it; empty for an
    agent with no external window); ``factory`` makes the adapter of a
    connection; ``person_fields`` -- the names of the fields of a person in
    the agent's bodies, their values written as ``***`` in a raw body of the
    log, the field kept to show the form; ``dropped_fields`` -- the names of
    the fields never written at all, taken out of a raw body whole (TZ
    10.13, 13.11, DM-321): both at any depth, both declared, none by default
    (the form of the data checks it); ``timeouts`` may lower the core's
    timeout of a call, never raise it; ``lifetime`` bounds the
    ``attempt.lifetime_s`` of a connection (DM-409); ``repeats_creation`` -- the agent
    knows its orders by its own id alone, and a creation repeated with the
    same key gives the same order (DM-370): the adapter gives that id with
    every action and has ``Repeats.repeat``; ``embedded`` -- its form the page
    puts up itself, ``None`` for an agent with a page of its own.
    """

    name: str
    params: type[BaseModel]
    secrets: type[BaseModel]
    methods: frozenset[str]
    external_hosts: frozenset[str]
    factory: Callable[[Connection, HttpClient], Adapter]
    person_fields: frozenset[str]
    dropped_fields: frozenset[str]
    timeouts: Mapping[Call, float] = field(default_factory=dict)
    lifetime: Lifetime = Lifetime()
    repeats_creation: bool = False
    embedded: EmbeddedForm | None = None


# -- the measurement of an embedded form (DM-368) --------------------------------


@dataclass(frozen=True)
class StandRequest:
    """One opening of the agent's form on the measurement page: ``run`` --
    the code of the page's load, shown on it and written in the log;
    ``variant`` and ``country`` -- of the lists the agent declares, ``country``
    empty for none; ``return_url`` -- the measurement page itself, where a
    method that leaves for another site comes back."""

    run: str
    variant: str
    country: str
    return_url: str


class StandFailedError(Exception):
    """The agent did not open its form: the HTTP status of its answer, or
    ``None`` with no answer; its own code and the parameter it names, if
    any -- never its text."""

    def __init__(
        self, http_status: int | None, code: str = "", param: str = ""
    ) -> None:
        super().__init__("the agent did not open its form")
        self.http_status = http_status
        self.code = code
        self.param = param


@dataclass(frozen=True)
class Stand:
    """What the package of an agent declares for the measurement page alone.

    ``name`` is the name of the package; ``secrets`` checks its entry
    ``stand-<name>`` of ``VELPAY_CONNECTION_SECRETS``; ``sources`` -- the
    sources its form needs, by the directive of the page's policy;
    ``script`` -- the module of the page that puts the form in; ``variants``
    and ``countries`` -- what the person may choose; ``open`` asks the agent
    for a form and gives the strings the script needs -- never a secret;
    ``StandFailedError`` if it does not."""

    name: str
    secrets: type[BaseModel]
    sources: Mapping[str, tuple[str, ...]]
    script: bytes
    variants: tuple[str, ...]
    countries: tuple[str, ...]
    open: Callable[[HttpClient, BaseModel, StandRequest], Awaitable[Mapping[str, str]]]
