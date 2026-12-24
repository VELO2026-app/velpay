"""The adapter of one connection of an agent described by data (DM-371).

``create_payment`` -- the request of ``create``, its address of the agent's
page; its host is judged by the boundary alone (``external_hosts``). An
answer with no address is ``FormError``: the boundary tells it by the HTTP
status -- below 5xx, the agent's word of one order, not counted.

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
    Const,
    Created,
    Moment,
    NotFoundByField,
    NotFoundByHttp,
    Param,
    Payment,
    Reading,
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
from app.agents.bricks.signature import sign
from app.agents.interface import (
    CallbackRefused,
    Connection,
    HttpClient,
    NotOurs,
    OrderOdd,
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


def _is_number(text: str | None, expected: int) -> bool:
    """A code by its value, a number or a string alike."""
    try:
        return text is not None and Decimal(text) == expected
    except InvalidOperation:
        return False


def outcome_row(agent: AgentFile, columns: Mapping[str, str | None]) -> int | None:
    """The first row of the table whose every column is exactly as written."""
    for index, row in enumerate(agent.outcomes.rows):
        if all(columns[name] == value for name, value in row.when.items()):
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

    def read_callback(self, body: bytes) -> Verified | NotOurs | CallbackRefused:
        reading = self._agent.readings[self._agent.callback.read]
        try:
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
            name: str(value) if isinstance(value, str) else None
            for name, value in (
                (name, _at(found, path)) for name, path in reading.columns.items()
            )
        }
        return _Confirmed(found, reading, columns)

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
        return Verified(
            payment_id=payment_id, result=result, amount=amount, currency=currency
        )


class Agent(Reader):
    """The adapter of one connection."""

    def __init__(
        self, agent: AgentFile, connection: Connection, client: HttpClient
    ) -> None:
        super().__init__(agent, connection)
        self._client = client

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
        }

    async def _post(
        self, url: str, kind: str, fields: dict[str, str | int]
    ) -> tuple[int, bytes]:
        """The HTTP status and the body of the answer."""
        if kind == "json":
            response = await self._client.post(url, json=fields)
        else:
            texts = {name: str(value) for name, value in fields.items()}
            response = await self._client.post(url, data=texts)
        return response.status_code, response.content

    # -- a payment -------------------------------------------------------------

    async def create_payment(self, request: PaymentRequest) -> PageAction:
        create = self._agent.create
        fields = self._fields(
            create.fields, str(request.payment_id), self._payment(request)
        )
        http_status, body = await self._post(create.url, create.kind, fields)
        if http_status != 200:
            raise FormError(f"the creation answered {http_status}")
        url = _at(_json(body), create.page)
        if type(url) is not str:  # a number of JSON is ``_Number``, a str too
            raise FormError("the creation gave no address of the agent's page")
        return PageAction(kind=self._params[PAGES][request.method], url=url)

    # -- the callback ----------------------------------------------------------

    async def parse_callback(
        self, request: RawRequest
    ) -> Verified | NotOurs | CallbackRefused:
        return self.read_callback(request.body)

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

    async def status(
        self, payment_id: uuid.UUID, agent_order: str | None = None
    ) -> Verified | Unknown | OrderOdd:
        """``agent_order`` is not read: the agent knows its orders by our
        payment id and gives none of its own (DM-369)."""
        status = self._agent.status
        fields = self._fields(status.fields, str(payment_id))
        http_status, body = await self._post(status.url, status.kind, fields)
        return self.read_status(http_status, body, payment_id)

    async def probe(self) -> None:
        answer = await self.status(uuid.uuid4())
        if not isinstance(answer, Unknown):
            raise FormError("an order that cannot exist was found")
