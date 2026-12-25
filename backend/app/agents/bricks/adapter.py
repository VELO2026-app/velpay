"""The adapter of one connection of an agent described by data (DM-371).

``create_payment`` -- the request of ``create``, its address of the agent's
page; its host is judged by the boundary alone (``external_hosts``). An
answer with no address is read by the rows of ``create.refused`` (DM-392): the
agent refused this one order (``OrderRefusedError``) -- or it is not of its
form (``FormError``), an agent that renamed the address among them: the two are
different news to the boundary. An agent whose form the page puts up itself
(``Embedded``, DM-372) gives no address: the action holds the key made
for the browser and what opens this one form.

A body is read in two steps (DM-278). Confirmed or not: JSON of an object,
every signed field a string or a number, the signature -- anything wrong, of
whatever kind (DM-287), is ``unconfirmed``: until the signature holds nothing
of it is the agent's. A number of JSON is kept as the text it came in
(``_Number``, DM-308): that text goes into the signature, and an amount is the
``Decimal`` of it, never a float. Then the form of what the signature confirms:
the parameters the connection expects, the outcome, the reference, the amount
and the currency -- a refusal there is ``form`` in a callback, with the payment
once its reference is read (DM-384), ``OrderOdd`` in an answer of an order
(DM-281). A reference that is no payment id in velpay's form is ``NotOurs`` in
a callback (DM-370), an event the table says is ``not_ours`` too. The agent's
status and code go to the log only once the signature holds (``note``, DM-313);
nothing else of the body is kept.

"Not found" is read before the table (DM-308): the code of "no such order"
with a status not seen is ``OrderOdd`` -- ``Unknown`` ends an attempt in
time, and the table alone would take such an answer for an outcome.

An agent that knows its orders by its own id alone (``ByOrder``, DM-372) is
asked by the id its creation gave: no id -- ``NotAsked``, and nobody is
called; "not found" of an id it gave itself -- ``OrderOdd``: the key is of
another account or mode, and the payment may be paid (TZ 10.9). ``repeat`` --
the creation sent again, the same to the byte: what it holds of time is
counted from the attempt.

A body signed whole in a header (``HeaderSignature``) is checked before it is
read as JSON, its moment within ``tolerance_s`` of now; an answer the agent
does not sign (``AnswerTrusted``) is its word by TLS and velpay's key, and the
form lets no callback be read so.

KNOWN CEILING (DM-372): a payment refunded before the first question of the
reconciliation becomes ``approved``.
1. Mechanics: an event of a payment made is the picture of its moment; where
   the agent names a refund in the answer to ``status`` alone, a callback taken
   after the refund moves a ``pending`` payment to ``approved``. Only a payment
   already at an unpaid end is asked again first (DM-288).
2. Status: acknowledged by design.
3. Task: none -- the agent's own refunds are switched off in its cabinet, and
   a refund by hand follows TZ 9.7; after ``approved`` a refund changes no
   status anyway (TZ 13.3).
4. Trigger: a payment ``approved`` whose refund at the agent is older than its
   ``invoice.paid``.
5. Agreed fix: none agreed yet -- the trigger brings it to the owner.
6. Rejected: asking ``status`` before every ``approved`` callback -- the
   agent's network would stand between its money and the invoice.
"""

import hmac
import json
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Final

from app.agents.bricks.form import (
    PAGES,
    AgentFile,
    Asked,
    Bearer,
    Const,
    Created,
    Header,
    HeaderSignature,
    Moment,
    NotFoundByField,
    NotFoundByHttp,
    Param,
    Payment,
    Reading,
    ReadSignature,
    Reference,
    ReplyEmpty,
    RowResult,
    Signed,
)
from app.agents.bricks.money import (
    FormError,
    currency_from_agent,
    currency_to_agent,
    from_agent,
    number,
    to_agent,
)
from app.agents.bricks.signature import sign, sign_bytes
from app.agents.interface import (
    CallbackRefused,
    Connection,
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
    Unknown,
    Verified,
    note,
)

JSON_TYPE: Final = {"Content-Type": "application/json"}


def now() -> int:
    """Seconds of Unix time."""
    return int(time.time())


class _UnconfirmedError(Exception):
    """Nothing of the body is confirmed: a signed field or the signature is
    missing or not of its type, or the signature does not hold."""


class _NotOursError(FormError):
    """An event of no payment of velpay: not of the form of an answer velpay
    asked for, somebody else's in a callback (DM-370)."""

    def __init__(self, reference: str) -> None:
        super().__init__("of no payment of velpay")
        self.reference = reference


class _OrderFormError(FormError):
    """An answer of this payment of velpay's, not of the agent's form: its
    reference was read under the signature (DM-384)."""

    def __init__(self, payment_id: uuid.UUID, what: str) -> None:
        super().__init__(what)
        self.payment_id = payment_id


class _Number(str):
    """A number of the JSON as the text it came in (DM-308)."""

    __slots__ = ()


def _text(value: object, name: str) -> str:
    """A field of a signature as its text: a string as it is, a number as
    the text it came in."""
    if isinstance(value, str):
        return str(value)
    raise _UnconfirmedError(f"{name} is not a string or a number")


def _json(body: bytes) -> dict[str, object]:
    """JSON of one object, every number a ``_Number`` of its own text."""
    try:
        found = json.loads(body, parse_float=_Number, parse_int=_Number)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise FormError("not JSON") from None  # nested too deep is not JSON here
    if not isinstance(found, dict):
        raise FormError("not a JSON object")
    return found


def _at(found: dict[str, object], path: str) -> object:
    """The value at a path; ``None`` where there is none."""
    value: object = found
    for name in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(name)
    return value


def _word(value: object) -> str | None:
    """A field as a column of the outcomes: a string or a number as its text,
    a truth of JSON as JSON writes it; anything else has no value."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value) if isinstance(value, str) else None


def _order(found: dict[str, object], path: str) -> str | None:
    """The agent's own id of an order, or ``None``: it goes into an address,
    so one of dots alone, a step up, is none."""
    value = _at(found, path)
    if type(value) is not str or not value.strip("."):
        return None
    return value


def _is_number(text: str | None, expected: int) -> bool:
    """A code by its value, a number or a string alike."""
    try:
        return text is not None and Decimal(text) == expected
    except InvalidOperation:
        return False


def outcome_row(agent: AgentFile, columns: Mapping[str, str | None]) -> int | None:
    """The first row of the table whose every column is exactly as written."""
    for index, row in enumerate(agent.outcomes.rows):
        if all(columns.get(name) == value for name, value in row.when.items()):
            return index
    return None


@dataclass(frozen=True)
class _Confirmed:
    """A body whose signature holds."""

    found: dict[str, object]
    reading: Reading
    columns: Mapping[str, str | None]

    def text(self, path: str) -> str | None:
        value = _at(self.found, path)
        return str(value) if isinstance(value, str) else None


class Reader:
    """How the bodies of the agent are read for one connection: no network,
    so a body recorded is read by the very code of a payment
    (``app.agents.registry.sample_problems``)."""

    def __init__(self, agent: AgentFile, connection: Connection) -> None:
        self._agent = agent
        self._params = connection.params.model_dump(by_alias=True)
        secrets = connection.secrets.model_dump(by_alias=True)
        self._key: str = secrets[agent.signature.key]

    def _sign(self, parts: list[str]) -> str:
        rule = self._agent.signature
        return sign(self._key, parts, rule.separator, rule.hash)

    def read_callback(
        self, body: bytes, headers: Mapping[str, str], at: int
    ) -> Verified | NotOurs | CallbackRefused:
        """``at`` -- now, seconds of Unix time."""
        reading = self._agent.readings[self._agent.callback.read]
        try:
            if isinstance(reading.signature, HeaderSignature):
                self._signed_whole(body, headers, reading.signature, at)
            confirmed = self._confirmed(_json(body), reading)
        except Exception:  # nothing is confirmed yet: no kind is the agent's
            return CallbackRefused(reason="unconfirmed")
        self._note(confirmed)
        try:
            return self._checked(confirmed)
        except _NotOursError as other:
            return NotOurs(reference=other.reference)
        except _OrderFormError as order:
            return CallbackRefused(reason="form", payment_id=order.payment_id)
        except FormError:
            return CallbackRefused(reason="form")

    def read_created(self, http_status: int, body: bytes) -> tuple[str, str | None]:
        """What opens the agent's form -- the address of its page or the
        session of the embedded one -- and the agent's id of the order, if it
        has one. With nothing that opens it, ``OrderRefusedError`` by a row of
        ``create.refused`` and ``FormError`` by none; so a row is never read
        of an order that was made."""
        create, embedded = self._agent.create, self._agent.embedded
        found = _json(body)
        if http_status == 200:
            opens = _at(found, embedded.session if embedded else create.page or "")
            # A number of JSON is ``_Number``, a ``str`` too: no address.
            if type(opens) is str and opens:
                order = None if create.order is None else _order(found, create.order)
                if create.order is not None and order is None:
                    raise FormError("the creation gave no id of the order")
                return opens, order
        if self.refusal(http_status, found) is not None:
            raise OrderRefusedError
        raise FormError(f"the creation answered {http_status}, nothing of its form")

    def refusal(self, http_status: int, found: dict[str, object]) -> int | None:
        """The first row of ``create.refused`` an answer falls in."""
        for index, row in enumerate(self._agent.create.refused):
            if row.http == http_status and all(
                _word(_at(found, path)) == text for path, text in row.when.items()
            ):
                return index
        return None

    def refused_row(self, http_status: int, body: bytes) -> int | None:
        """``refusal`` of a body, for the samples."""
        return self.refusal(http_status, _json(body))

    def read_status(
        self, http_status: int, body: bytes, payment_id: uuid.UUID
    ) -> Verified | Unknown | OrderOdd:
        """Not 200, not JSON of an object: ``FormError`` -- the agent did not
        answer as the agent -- unless the HTTP status is how it says "not
        found". Anything wrong within its answer of the order: ``OrderOdd``
        (DM-281)."""
        status = self._agent.status
        missing = status.not_found
        if isinstance(missing, NotFoundByHttp) and http_status == missing.status:
            if status.by_order is not None:  # an id the agent gave itself
                return OrderOdd(payment_id=payment_id)
            return Unknown(payment_id=payment_id)
        if http_status != 200:
            raise FormError(f"the status answered {http_status}")
        found = _json(body)
        try:
            confirmed = self._confirmed(found, self._agent.readings[status.read])
            self._note(confirmed)
            if isinstance(missing, NotFoundByField) and _is_number(
                confirmed.columns[missing.column], missing.number
            ):
                return self._not_found(confirmed, missing, payment_id)
            verdict = self._checked(confirmed)
        except (FormError, _UnconfirmedError):
            return OrderOdd(payment_id=payment_id)
        if verdict.payment_id != payment_id:
            return OrderOdd(payment_id=payment_id)
        return verdict

    def _not_found(
        self, confirmed: _Confirmed, missing: NotFoundByField, payment_id: uuid.UUID
    ) -> Unknown:
        """A signed "not found": ``Unknown`` in the form seen, of this
        connection and of this order; ``FormError`` otherwise. Nothing else
        of it -- an empty amount and currency -- is read."""
        self._expected(confirmed)
        if confirmed.text(confirmed.reading.reference) != str(payment_id):
            raise FormError("'not found' of another order")
        if any(confirmed.columns[name] != v for name, v in missing.when.items()):
            raise FormError("'not found' in a form not seen")
        return Unknown(payment_id=payment_id)

    def row(self, call: str, body: bytes) -> int | None:
        """The row of the outcomes a confirmed body falls in, for the samples:
        a table's every payment is shown by one."""
        used = self._agent.callback if call == "callback" else self._agent.status
        confirmed = self._confirmed(_json(body), self._agent.readings[used.read])
        return outcome_row(self._agent, confirmed.columns)

    # -- what money stands on --------------------------------------------------

    def _confirmed(self, found: dict[str, object], reading: Reading) -> _Confirmed:
        """The body whose signature holds; ``_UnconfirmedError`` for anything
        else, any exception on the way to it too, whatever its kind (DM-287):
        a signature of a character ``compare_digest`` does not take, a lone
        surrogate in a signed field, or one not met yet. ``CancelledError``
        and the like are no ``Exception`` and pass."""
        try:
            rule = reading.signature
            if isinstance(rule, ReadSignature):
                parts = [_text(_at(found, path), path) for path in rule.of]
                given = _at(found, rule.path)
                if not isinstance(given, str):
                    raise _UnconfirmedError("no signature")
                if not hmac.compare_digest(self._sign(parts), given):
                    raise _UnconfirmedError("the signature does not hold")
        except _UnconfirmedError:
            raise
        except Exception as error:  # any kind on the way: still unconfirmed
            raise _UnconfirmedError(type(error).__name__) from None
        columns = {
            name: _word(_at(found, path)) for name, path in reading.columns.items()
        }
        return _Confirmed(found, reading, columns)

    def _signed_whole(
        self, body: bytes, headers: Mapping[str, str], rule: HeaderSignature, at: int
    ) -> None:
        """The body as it came is signed in its header (DM-372), or
        ``_UnconfirmedError``. Every signature given is compared: an agent
        that changes its key signs with both for a while. A moment that is no
        number raises on the way, as anything else not of the form."""
        name = rule.header.lower()
        given = [text for key, text in headers.items() if key.lower() == name]
        if len(given) != 1:
            raise _UnconfirmedError("no header of the signature")
        moments: list[str] = []
        signatures: list[str] = []
        for entry in given[0].split(","):
            mark, _, value = entry.strip().partition("=")
            if mark == rule.time:
                moments.append(value)
            elif mark == rule.value:
                signatures.append(value)
        if len(moments) != 1:
            raise _UnconfirmedError("no one moment of the signature")
        whole = self._agent.signature
        wanted = sign_bytes(
            self._key, [moments[0].encode("ascii"), body], whole.separator, whole.hash
        )
        held = [hmac.compare_digest(wanted, one) for one in signatures]
        if not any(held):
            raise _UnconfirmedError("the signature does not hold")
        if abs(at - int(moments[0])) > rule.tolerance_s:
            raise _UnconfirmedError("the signature is not of now")

    def _note(self, confirmed: _Confirmed) -> None:
        log = confirmed.reading.log
        note(confirmed.columns[log.status] or "", confirmed.columns[log.reason] or "")

    def _expected(self, confirmed: _Confirmed) -> None:
        for expected in confirmed.reading.expects:
            if confirmed.text(expected.path) != self._params[expected.param]:
                raise FormError(f"another {expected.param}")

    def _checked(self, confirmed: _Confirmed) -> Verified:
        """What the signature confirms, checked; ``FormError`` if any of it
        is not of the agent's form. Nothing else of it is kept."""
        self._expected(confirmed)
        reading = confirmed.reading
        reference = confirmed.text(reading.reference) or ""
        row = outcome_row(self._agent, confirmed.columns)
        result: RowResult | None = (
            None if row is None else self._agent.outcomes.rows[row].then
        )
        if result == "not_ours":
            raise _NotOursError(reference)
        try:
            payment_id = uuid.UUID(reference)
        except ValueError:
            raise _NotOursError(reference) from None
        if str(payment_id) != reference:
            raise _NotOursError(reference)
        if result is None:
            raise _OrderFormError(payment_id, "no row of the outcomes")
        form = self._agent.amount
        try:
            currency = currency_from_agent(confirmed.text(reading.currency) or "", form)
            amount = from_agent(number(confirmed.text(reading.amount)), currency, form)
        except FormError as error:
            raise _OrderFormError(payment_id, str(error)) from None
        order = None if reading.order is None else confirmed.text(reading.order)
        if reading.order is not None and order is None:
            raise _OrderFormError(payment_id, "no id of the agent's order")
        return Verified(
            payment_id=payment_id,
            result=result,
            amount=amount,
            currency=currency,
            agent_order=order,
        )


class Agent(Reader):
    """The adapter of one connection."""

    def __init__(
        self, agent: AgentFile, connection: Connection, client: HttpClient
    ) -> None:
        super().__init__(agent, connection)
        self._client = client
        self._secrets: dict[str, str] = connection.secrets.model_dump(by_alias=True)

    # -- a request -------------------------------------------------------------

    def _fields(
        self,
        sources: Mapping[str, Created] | Mapping[str, Asked],
        reference: str,
        payment: Mapping[str, str | int] | None = None,
    ) -> dict[str, str | int]:
        """The fields in the order of the data, each from its source; the
        signatures last, over the texts of the others, in their places.
        ``payment`` -- the values of the fields of a payment, of a creation
        alone."""
        moment = now()
        fields: dict[str, str | int] = {}
        for name, source in sources.items():
            match source:
                case Const():
                    fields[name] = source.value
                case Param():
                    fields[name] = str(self._params[source.name])
                case Reference():
                    fields[name] = reference
                case Moment():
                    fields[name] = moment
                case Payment():
                    fields[name] = (payment or {})[source.field]
                case Signed():
                    fields[name] = ""
        for name, source in sources.items():
            if isinstance(source, Signed):
                fields[name] = self._sign([str(fields[of]) for of in source.of])
        return fields

    def _headers(self, given: Mapping[str, Header], reference: str) -> dict[str, str]:
        """The headers of a request; a secret in one goes to a host of
        ``key_hosts`` alone, by the form of the file."""
        headers: dict[str, str] = {}
        for name, source in given.items():
            match source:
                case Const():
                    headers[name] = str(source.value)
                case Param():
                    headers[name] = str(self._params[source.name])
                case Reference():
                    headers[name] = reference
                case Bearer():
                    headers[name] = f"Bearer {self._secrets[source.key]}"
        return headers

    def _payment(self, request: PaymentRequest) -> dict[str, str | int]:
        """The fields of a payment (``form.Payment``) in the agent's form."""
        agent = self._agent
        amount = to_agent(request.charge, request.currency, agent.amount)
        tag = request.lang.split("-", 1)[0].lower()
        return {
            "amount": int(amount) if agent.amount.kind == "minor" else amount,
            "currency": currency_to_agent(request.currency, agent.amount),
            "method": agent.methods[request.method],
            "lang": agent.languages.tags.get(tag, agent.languages.default),
            "item_name": request.item_name,
            "callback_url": request.callback_url,
            "lifetime_s": request.lifetime_s,
            "expires_at": int(request.created_at.timestamp()) + request.lifetime_s,
        }

    async def _send(
        self,
        url: str,
        kind: str,
        fields: dict[str, str | int],
        headers: dict[str, str],
    ) -> tuple[int, bytes]:
        """The HTTP status and the body of the answer."""
        if kind == "json":
            response = await self._client.post(url, json=fields, headers=headers)
        else:
            texts = {name: str(value) for name, value in fields.items()}
            if kind == "get":
                response = await self._client.get(url, params=texts, headers=headers)
            else:
                response = await self._client.post(url, data=texts, headers=headers)
        return response.status_code, response.content

    # -- a payment -------------------------------------------------------------

    async def _created(self, request: PaymentRequest) -> tuple[int, bytes]:
        """The creation of ``request``, the same however often it is sent."""
        create, reference = self._agent.create, str(request.payment_id)
        fields = self._fields(create.fields, reference, self._payment(request))
        headers = self._headers(create.headers, reference)
        return await self._send(create.url, create.kind, fields, headers)

    async def create_payment(self, request: PaymentRequest) -> PageAction:
        embedded = self._agent.embedded
        opens, order = self.read_created(*await self._created(request))
        if embedded is None:
            kind = self._params[PAGES][request.method]
            return PageAction(kind=kind, url=opens, agent_order=order)
        given = {"key": self._secrets[embedded.key], "session": opens}
        return PageAction(kind="embedded", params=given, agent_order=order)

    async def repeat(self, request: PaymentRequest) -> Ordered | Unknown | OrderOdd:
        """Called of a type with ``create.repeat`` alone (``repeats_creation``)."""
        create, payment_id = self._agent.create, request.payment_id
        if create.repeat is None or create.order is None:
            raise TypeError("the agent repeats no creation")
        http_status, body = await self._created(request)
        if http_status == 200:
            order = _order(_json(body), create.order)
            if order is None:
                return OrderOdd(payment_id=payment_id)
            return Ordered(payment_id=payment_id, agent_order=order)
        if http_status in create.repeat.odd:
            return OrderOdd(payment_id=payment_id)
        if http_status != create.repeat.refused:
            raise FormError(f"the creation repeated answered {http_status}")
        reason = _at(_json(body), create.repeat.used.path)
        if not isinstance(reason, str):
            raise FormError("a refusal not of the agent's form")
        if reason == create.repeat.used.value:
            return OrderOdd(payment_id=payment_id)
        return Unknown(payment_id=payment_id)

    # -- the callback ----------------------------------------------------------

    async def parse_callback(
        self, request: RawRequest
    ) -> Verified | NotOurs | CallbackRefused:
        return self.read_callback(request.body, request.headers, now())

    async def callback_reply(self, verdict: Verified | NotOurs) -> RawReply:
        reply = self._agent.callback.reply
        if isinstance(reply, ReplyEmpty):
            return RawReply(status=200, headers={}, body=b"")
        reference = (
            verdict.reference
            if isinstance(verdict, NotOurs)
            else str(verdict.payment_id)
        )
        fields = self._fields(reply.fields, reference)
        return RawReply(
            status=200,
            headers=dict(JSON_TYPE),
            body=json.dumps(fields, separators=(",", ":")).encode("utf-8"),
        )

    # -- reconciliation --------------------------------------------------------

    async def _asked(self, reference: str, order: str | None) -> tuple[int, bytes]:
        status = self._agent.status
        fields = self._fields(status.fields, reference)
        headers = self._headers(status.headers, reference)
        url = status.url if order is None else status.url + order
        return await self._send(url, status.kind, fields, headers)

    async def status(
        self, payment_id: uuid.UUID, agent_order: str | None = None
    ) -> Verified | Unknown | OrderOdd | NotAsked:
        """``agent_order`` is read for an agent asked by it alone
        (``ByOrder``); any other knows its orders by our payment id."""
        order = None
        if self._agent.status.by_order is not None:
            if agent_order is None:
                return NotAsked(payment_id=payment_id)
            order = agent_order
        http_status, body = await self._asked(str(payment_id), order)
        verdict = self.read_status(http_status, body, payment_id)
        if (
            isinstance(verdict, Verified)
            and order is not None
            and verdict.agent_order not in (None, order)
        ):
            return OrderOdd(payment_id=payment_id)
        return verdict

    async def probe(self) -> None:
        rule = self._agent.status
        if rule.by_order is not None and isinstance(rule.not_found, NotFoundByHttp):
            answered, _ = await self._asked(str(uuid.uuid4()), rule.by_order.probe)
            if answered != rule.not_found.status:
                raise FormError(f"the probe answered {answered}")
            return
        answer = await self.status(uuid.uuid4())
        if not isinstance(answer, Unknown):
            raise FormError("an order that cannot exist was found")
