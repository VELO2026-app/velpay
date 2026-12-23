"""The adapter of one connection of this agent (DM-262).

Every form below is the agent's documentation, saved as files by the owner
on 2026-12-09 (the source of the tests too):

* [P] "Accept payment (Purchase)", wiki.wayforpay.com/en/view/852102;
* [C] "Codes of responses", wiki.wayforpay.com/en/view/852131 (saved again
  on 2026-12-10 for the codes of a reason, DM-283);
* [S] "Checking of payment status (Check Status)",
  wiki.wayforpay.com/en/view/852117;
* [T] "Тестові реквізити", wiki.wayforpay.com/view/852472;
* [H] the agent's help of the statuses, help.wayforpay.com/view/3342475
  (TZ 13.3), and its support of 2026-12-15 (``WAIT_FOR_KEEP``).

``create_payment`` -- a Purchase sent by the server with ``behavior=offline``
([P], "To implement payments in the mobile application"): the fields of
Purchase as a form, POST to ``https://secure.wayforpay.com/pay?behavior=offline``;
the answer is ``{"url": "https://secure.wayforpay.com/page?vkh=..."}`` -- the
address of the agent's payment page, which the page opens as the
connection's ``pages`` say for the method (``frame`` or ``external``). Its
host is judged by the boundary alone, by the agent's ``external_hosts``
(DM-261): an address elsewhere is ``off_host`` there (DM-314). An answer
with no address -- the agent's refusal of the order, ``{"reason",
"reasonCode"}`` -- is ``FormError``, and the boundary tells it by the HTTP
status: below 5xx, the agent's word of one order, not counted. The
adapter sets what the agent lets it set ([P], request parameters; TZ 10.7):
``merchantAuthType`` SimpleSignature, ``merchantTransactionType`` SALE
always (TZ 13.3), ``merchantTransactionSecureType`` AUTO, ``apiVersion`` 1
always (TZ 13.7, 13.15), ``language`` from the invoice's BCP 47 tag,
``serviceUrl`` the callback, ``orderReference`` velpay's payment id,
``orderDate`` now, ``orderLifetime`` the attempt's lifetime (TZ 13.13), one
item -- its name the Brand's ``item_name``, its price the amount charged,
its count 1 (TZ 13.12) -- and ``paymentSystems`` and
``defaultPaymentSystem`` the agent's code of the channel's method alone
(TZ 13.5). No field of the client is sent (TZ 13.15). ``returnUrl`` is not
sent: velpay has no page to come back to; without it the agent shows its
own page of the result ([P]).

``parse_callback`` -- the JSON the agent sends to ``serviceUrl`` ([P],
"Parameters of request of gate WayForPay to serviceUrl"): its signature is
HMAC_MD5 with the merchant's secret of ``merchantAccount;orderReference;
amount;currency;authCode;cardPan;transactionStatus;reasonCode``; the fields
money stands on are checked (TZ 10.7); the payer's fields -- ``cardPan``
among them -- live only in the string of the signature, in memory, never
kept nor logged (TZ 13.11); every other field is dropped. A number of the
JSON is kept as the text it came in (``_Number``, DM-308): that text goes
into the string of the signature, and the amount is the ``Decimal`` of it
(TZ 13.4), never a float. A body not
JSON of an object (nested too deep too), a signed field missing or of no
string or number, no ``merchantSignature``, a signature that does not hold,
any exception at all before the signature holds (DM-287): ``unconfirmed`` --
nothing of it comes from the agent. A Check Status answer the same way is
``OrderOdd``. Only after the
signature holds is the rest checked, and a refusal there is ``form``
(DM-278), an ``orderReference`` that is no payment id in velpay's form --
an order of another site of the merchant -- is ``NotOurs``, taken with the
``accept`` of that reference (DM-370); and only then do its
``transactionStatus`` and ``reasonCode`` go to the log of the call
(``note``, DM-313).

The log (TZ 10.13, 13.11, DM-321): the fields of a person this agent sends
in a callback and a Check Status answer ([P], [S]) -- ``email``, ``phone``,
``cardPan``, ``clientName``, ``issuerBankName``, ``issuerBankCountry`` --
are ``PERSON_FIELDS``, written as ``***`` in a raw body of the test server;
``recToken``, the token of the card for charges again, and
``merchantSignature``, the agent's signature (par0 15: no signature in the
log, whole or in part), are ``DROPPED_FIELDS``: never written at all. The
boundary applies both (``AGENT_TYPE``). Of these fields the adapter reads
``cardPan``, in the string of the signature, and ``merchantSignature``, to
check it -- in memory; no other.

``callback_reply`` -- ``{"orderReference", "status": "accept", "time",
"signature"}``, the signature of ``orderReference;status;time`` ([P]).

``status`` -- Check Status ([S]): JSON POST to ``https://api.wayforpay.com/api``
with ``transactionType`` CHECK_STATUS, signed ``merchantAccount;
orderReference``; the answer is signed as the callback is and read the same
way, with one rule before the status: "not found". ``probe`` asks the status
of an order that cannot exist and wants the answer "not found".

The answer "not found" -- as the stand recorded it on 2026-12-14 (DM-308,
the test merchant, its signature by the rule of the callback):
``reasonCode`` 1127 "Order Not Found" ([C]), ``transactionStatus``
``Declined``, the order's own ``orderReference``, ``amount``, ``currency``,
``authCode``, ``cardPan`` and the dates empty strings. Its signature is
checked as any answer's; then 1127 is read before the status: 1127 with
``Declined``, of this account and this order, is ``Unknown`` -- never a
refusal of the payment. 1127 with any other status -- one not seen --
is ``OrderOdd``: ``Unknown`` ends an attempt in time, and that is not
guessed in the code of money (the gate of DM-308). The code is compared by
its value: a number of JSON or a string alike. The answer of a found order,
as recorded: ``amount`` a number (``20``), ``reasonCode`` a number,
``createdDate`` and ``processingDate`` numbers, ``fee`` ``0.4``,
``refundAmount`` and ``settlementAmount`` ``0``, ``settlementDate`` empty --
the fields not read may be of any form; an empty ``amount`` or ``currency``
of a found order is not of the form.

The statuses ([H]; [C], "Statuses of transaction") and the core's outcome
-- the table of the gate of DM-314, each compared exactly as written:

    InProcessing, WaitingAuthComplete, Pending,
    WAIT_FOR_KEEP, inProcessing                  -> pending
    Approved                                     -> approved
    Declined                                     -> declined
    Refunded, RefundInProcessing, Voided         -> declined (no money kept)
    Expired                                      -> expired

``InProcessing`` as [H] writes it, ``inProcessing`` as [P] did -- both
until the stand's log names the form of the API (TZ 13.3); ``WAIT_FOR_KEEP``
-- the person on the agent's page ([H], support); ``Voided`` -- [C]. A
status not in it is not of the agent's form, never a guess: ``OrderOdd`` in
Check Status, ``form`` in a callback -- neither counted (DM-314).

A ``Declined`` says why in its ``reasonCode`` ([C], "Codes of responses");
two codes are not a refusal of the bank but the person's own end, and the
core has an outcome for each (DM-283, ``REASONS``):

    Declined + 1125 "Cardholder canceled the request"     -> cancelled
    Declined + 1124 "Cardholder session expired"          -> expired

Every other code of a ``Declined`` -- of the bank, the merchant, the agent,
one not on the page, an empty one -- is ``declined``: the status is known,
the code only says what kind of unpaid end it is. With any other status the
code is not read: ``Approved`` is a payment whatever its code, and nothing
of ``REASONS`` is ``approved``. A code is compared by its text, a number of
JSON or a string alike. The codes the page leaves in doubt -- 1132
"Transaction Is Delayed", 1108 "Three Ds Fail", 1151 "Invoice Is Awaiting
For Payment" -- are ``declined`` until the stand says otherwise (DM-263).

The stand (2026-12-14, DM-308) settled the signatures: the agent took
velpay's signed Purchase and Check Status, and its callback and answers
held by the rule above -- the example hash of [P], which is not the HMAC of
its own line, is not the agent's rule.

KNOWN CEILING -- the form of a fractional amount.
1. Mechanics: a whole amount is recorded -- velpay sent "20" in a Purchase
   the agent took, and the agent answers the number ``20`` (DM-308). A
   fraction is not: [P] shows "1547.36", nothing says whether ten kopecks
   is "20.5" or "20.50" either way. The adapter writes the shortest decimal
   (``to_agent``: "20", "20.5", "1547.36") in the field and in its
   signature alike; the agent's callback and answer are checked on the text
   of their own number, as it came, and their amount taken by its value.
2. Status: acknowledged by design.
3. Task: DM-263 (the stand) -- the payment of 20.50 UAH.
4. Trigger: a Purchase of a fractional amount refused with reasonCode 1113
   (invalid signature), or a callback of one refused as ``signature``.
5. Agreed fix: the form the stand records, in ``to_agent`` alone.
6. Rejected: a form per amount guessed from the examples; two forms tried in
   turn (a signature that "passes one way or another" is no check).
"""

import hashlib
import hmac
import json
import time
import uuid
from decimal import Decimal, InvalidOperation
from typing import Final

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
    Result,
    Unknown,
    Verified,
    minor_units,
    note,
)
from app.agents.wayforpay.config import Params, Secrets

PURCHASE_URL: Final = "https://secure.wayforpay.com/pay?behavior=offline"
API_URL: Final = "https://api.wayforpay.com/api"
PAGE_HOST: Final = "secure.wayforpay.com"
API_VERSION: Final = 1
NOT_FOUND: Final = Decimal(1127)
"""[C]: "Order Not Found" -- compared by value: ``1127`` or ``"1127"``."""
NOT_FOUND_STATUS: Final = "Declined"
"""The status of "not found", as the stand recorded it (DM-308)."""

PERSON_FIELDS: Final = frozenset(
    {"email", "phone", "cardPan", "clientName", "issuerBankName", "issuerBankCountry"}
)
"""The fields of a person in the agent's bodies: ``***`` in a raw body of
the log (TZ 13.11, DM-321)."""
DROPPED_FIELDS: Final = frozenset({"recToken", "merchantSignature"})
"""In no line, ever: the token of the card for charges again (TZ 13.11) and
the agent's signature (par0 15)."""

CODES: Final = {
    "card": "card",
    "apple_pay": "applePay",
    "google_pay": "googlePay",
    "qr": "qrCode",
}
"""The agent's ``paymentSystems`` code of each method ([P], paymentSystems)."""

LANGUAGES: Final = {
    "uk": "UA",
    "ru": "RU",
    "en": "EN",
    "de": "DE",
    "it": "IT",
    "ro": "RO",
    "es": "ES",
    "pl": "PL",
    "sk": "SK",
    "fr": "FR",
    "lv": "LV",
    "cs": "CS",
}
"""The primary subtag of BCP 47 -> the agent's ``language`` ([P]); a tag not
here is the page's default, ``UA``, said explicitly."""
DEFAULT_LANGUAGE: Final = "UA"

STATUSES: Final[dict[str, Result]] = {
    "InProcessing": "pending",
    "inProcessing": "pending",
    "WaitingAuthComplete": "pending",
    "Pending": "pending",
    "WAIT_FOR_KEEP": "pending",
    "Approved": "approved",
    "Declined": "declined",
    "Refunded": "declined",
    "Voided": "declined",
    "RefundInProcessing": "declined",
    "Expired": "expired",
}

REASONS: Final[dict[tuple[str, str], Result]] = {
    ("Declined", "1125"): "cancelled",
    ("Declined", "1124"): "expired",
}
"""(``transactionStatus``, ``reasonCode``) -> the core's outcome, before
``STATUSES`` ([C], "Codes of responses"; DM-283): the person cancelled, the
person's session ran out. Never ``approved``."""

SIGNED: Final = (
    "merchantAccount",
    "orderReference",
    "amount",
    "currency",
    "authCode",
    "cardPan",
    "transactionStatus",
    "reasonCode",
)
"""The fields of the signature of a callback and of a Check Status answer,
in order ([P], [S])."""


def now() -> int:
    """Seconds of Unix time (``orderDate``, the ``time`` of an accept)."""
    return int(time.time())


class FormError(Exception):
    """An answer of the agent not of its form: an error of the connection."""


class _NotOursError(FormError):
    """An ``orderReference`` that is no payment id in velpay's form: not of
    the form of an answer velpay asked for, an order of somebody else's in a
    callback (DM-370)."""

    def __init__(self, reference: str) -> None:
        super().__init__("orderReference is no payment of velpay")
        self.reference = reference


def sign(key: str, parts: list[str]) -> str:
    """HMAC_MD5 of the parts joined by ``;`` in UTF-8, lower-case hex ([P])."""
    joined = ";".join(parts).encode("utf-8")
    return hmac.new(key.encode("utf-8"), joined, hashlib.md5).hexdigest()


def to_agent(amount: int, currency: str) -> str:
    """Whole minor units -> the agent's decimal, the shortest form (the
    KNOWN CEILING above). The one place of the turn, with ``from_agent``."""
    digits = _digits(currency)
    if amount < 0:
        raise ValueError("an amount is not negative")
    value = Decimal(amount).scaleb(-digits)
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def from_agent(value: Decimal, currency: str) -> int:
    """The agent's decimal -> whole minor units; a value with more decimals
    than the currency has, negative or not finite, is not of the form."""
    digits = _digits(currency)
    if not value.is_finite() or value < 0:
        raise FormError("the amount is not a sum of money")
    scaled = value.scaleb(digits)
    if scaled != scaled.to_integral_value():
        raise FormError("the amount has more decimals than its currency")
    return int(scaled)


def _digits(currency: str) -> int:
    digits = minor_units(currency)
    if digits is None:
        raise FormError(f"{currency!r} is no money currency")
    return digits


def language(tag: str) -> str:
    """The agent's ``language`` of an invoice's BCP 47 tag."""
    return LANGUAGES.get(tag.split("-", 1)[0].lower(), DEFAULT_LANGUAGE)


class _Number(str):
    """A number of the JSON as the text it came in (DM-308): ``20``, ``0.4``,
    ``20.50`` -- the string of a signature takes it as it is."""

    __slots__ = ()


def _text(value: object, name: str) -> str:
    """A field of a signature as its text: a string as it is, a number as
    the text it came in (``_Number``)."""
    if isinstance(value, str):
        return str(value)
    raise _UnconfirmedError(f"{name} is not a string or a number")


def _amount(value: object) -> Decimal:
    """The value of an amount: a number or a string of one, as ``Decimal``."""
    if isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation:
            raise FormError("amount is not a number") from None
    raise FormError("amount is not a string or a number")


def _is_not_found(code: str) -> bool:
    """``reasonCode`` 1127 by its value, a number or a string alike."""
    try:
        return Decimal(code) == NOT_FOUND
    except InvalidOperation:
        return False


def _json(body: bytes) -> dict[str, object]:
    """JSON of one object, every number a ``_Number`` of its own text."""
    try:
        found = json.loads(body, parse_float=_Number, parse_int=_Number)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise FormError("not JSON") from None  # nested too deep is not JSON here
    if not isinstance(found, dict):
        raise FormError("not a JSON object")
    return found


class WayForPay:
    """The adapter of one connection."""

    def __init__(self, connection: Connection, client: HttpClient) -> None:
        params = connection.params
        secrets = connection.secrets
        if not isinstance(params, Params) or not isinstance(secrets, Secrets):
            raise TypeError("a connection of this agent has its params and secrets")
        self._params = params
        self._key = secrets.merchant_secret_key
        self._client = client

    # -- a payment ---------------------------------------------------------------------

    async def create_payment(self, request: PaymentRequest) -> PageAction:
        params = self._params
        amount = to_agent(request.charge, request.currency)
        reference = str(request.payment_id)
        date = str(now())
        code = CODES[request.method]
        signature = sign(
            self._key,
            [
                params.merchant_account,
                params.merchant_domain_name,
                reference,
                date,
                amount,
                request.currency,
                request.item_name,
                "1",
                amount,
            ],
        )
        form: dict[str, str | list[str]] = {
            "merchantAccount": params.merchant_account,
            "merchantAuthType": "SimpleSignature",
            "merchantDomainName": params.merchant_domain_name,
            "merchantTransactionType": "SALE",
            "merchantTransactionSecureType": "AUTO",
            "merchantSignature": signature,
            "apiVersion": str(API_VERSION),
            "language": language(request.lang),
            "serviceUrl": request.callback_url,
            "orderReference": reference,
            "orderDate": date,
            "amount": amount,
            "currency": request.currency,
            "orderLifetime": str(request.lifetime_s),
            "productName[]": [request.item_name],
            "productPrice[]": [amount],
            "productCount[]": ["1"],
            "paymentSystems": code,
            "defaultPaymentSystem": code,
        }
        response = await self._client.post(PURCHASE_URL, data=form)
        if response.status_code != 200:
            raise FormError(f"Purchase answered {response.status_code}")
        found = _json(response.content)
        url = found.get("url")
        if type(url) is not str:  # a number of JSON is ``_Number``, a str too
            raise FormError("Purchase gave no address of the agent's page")
        return PageAction(kind=params.pages[request.method], url=url)

    # -- the callback ------------------------------------------------------------------

    async def parse_callback(
        self, request: RawRequest
    ) -> Verified | NotOurs | CallbackRefused:
        """Two steps (DM-278). Confirmed or not: JSON of an object, every
        signed field and the signature -- anything wrong is ``unconfirmed``,
        whoever sent it, and so is any exception of the step, of whatever
        kind (DM-287): until the signature holds nothing of the request is
        the agent's, and nothing of it may count against the connection.
        Then the form of what the signature confirms -- anything wrong is
        ``form``: the agent changed its format."""
        try:
            found = _json(request.body)
            parts = self._confirmed(found)
        except Exception:  # nothing is confirmed yet: no kind is the agent's
            return CallbackRefused(reason="unconfirmed")
        note(parts[6], parts[7])  # the signature holds: the agent's words
        try:
            return self._checked(found, parts)
        except _NotOursError as other:
            return NotOurs(reference=other.reference)
        except FormError:
            return CallbackRefused(reason="form")

    async def callback_reply(self, verdict: Verified | NotOurs) -> RawReply:
        reference = (
            verdict.reference
            if isinstance(verdict, NotOurs)
            else str(verdict.payment_id)
        )
        moment = str(now())
        body = {
            "orderReference": reference,
            "status": "accept",
            "time": int(moment),
            "signature": sign(self._key, [reference, "accept", moment]),
        }
        return RawReply(
            status=200,
            headers={"Content-Type": "application/json"},
            body=json.dumps(body, separators=(",", ":")).encode("utf-8"),
        )

    # -- reconciliation ----------------------------------------------------------------

    async def status(
        self, payment_id: uuid.UUID, agent_order: str | None = None
    ) -> Verified | Unknown | OrderOdd:
        """Not 200, not JSON of an object: ``FormError`` -- the agent did not
        answer as the agent; counted by the boundary only for 5xx or no
        answer at all (DM-314). Then the signature; then "not found" (the
        module's docstring), before the status; then the order. Anything
        wrong within its answer of the order -- the signature, another
        order, the account, 1127 with a status not seen, a status or an
        amount not of the agent: ``OrderOdd`` (DM-281); the boundary tells
        one order from a format by ``probe``. ``agent_order`` is not read:
        the agent knows its orders by our payment id, the
        ``orderReference``, and gives none of its own (DM-369)."""
        reference = str(payment_id)
        account = self._params.merchant_account
        response = await self._client.post(
            API_URL,
            json={
                "transactionType": "CHECK_STATUS",
                "merchantAccount": account,
                "orderReference": reference,
                "merchantSignature": sign(self._key, [account, reference]),
                "apiVersion": API_VERSION,
            },
        )
        if response.status_code != 200:
            raise FormError(f"Check Status answered {response.status_code}")
        found = _json(response.content)
        try:
            parts = self._confirmed(found)
            note(parts[6], parts[7])  # the signature holds: the agent's words
            if _is_not_found(parts[7]):
                return self._not_found(parts, payment_id)
            verdict = self._checked(found, parts)
        except (FormError, _UnconfirmedError):
            return OrderOdd(payment_id=payment_id)
        if verdict.payment_id != payment_id:
            return OrderOdd(payment_id=payment_id)
        return verdict

    def _not_found(self, parts: list[str], payment_id: uuid.UUID) -> Unknown:
        """A signed 1127: ``Unknown`` if it is ``Declined``, of this account
        and of this order; ``FormError`` otherwise. Nothing else of it --
        the empty amount and currency -- is read."""
        account, reference, _, _, _, _, status, _ = parts
        if account != self._params.merchant_account:
            raise FormError("another merchant's account")
        if reference != str(payment_id):
            raise FormError("'not found' of another order")
        if status != NOT_FOUND_STATUS:
            raise FormError(f"'not found' with transactionStatus {status!r}")
        return Unknown(payment_id=payment_id)

    async def probe(self) -> None:
        answer = await self.status(uuid.uuid4())
        if not isinstance(answer, Unknown):
            raise FormError("an order that cannot exist was found")

    # -- what money stands on ----------------------------------------------------------

    def _confirmed(self, found: dict[str, object]) -> list[str]:
        """The texts of the signed fields of a callback or a Check Status
        answer whose signature holds; ``_UnconfirmedError`` if a signed field or
        the signature is missing or not of its type, or the signature does
        not hold -- nothing of the request is confirmed yet -- and for any
        exception on the way to it, whatever its kind (DM-287): a signature
        of a character ``compare_digest`` does not take (``TypeError``), a
        lone surrogate in a signed field (``UnicodeEncodeError`` of ``sign``),
        or one not met yet. ``CancelledError`` and the like are no
        ``Exception`` and pass."""
        try:
            parts = [_text(found.get(name), name) for name in SIGNED]
            given = found.get("merchantSignature")
            if not isinstance(given, str):
                raise _UnconfirmedError("no merchantSignature")
            if not hmac.compare_digest(sign(self._key, parts), given):
                raise _UnconfirmedError("the signature does not hold")
        except _UnconfirmedError:
            raise
        except Exception as error:  # any kind on the way: still unconfirmed
            raise _UnconfirmedError(type(error).__name__) from None
        return parts

    def _checked(self, found: dict[str, object], parts: list[str]) -> Verified:
        """What the signature confirms, checked: the account, the reference,
        the status, the amount and the currency; ``FormError`` if any is not
        of the agent's form. Nothing else of it is kept."""
        account, reference, _, currency, _, _, status, reason = parts
        if account != self._params.merchant_account:
            raise FormError("another merchant's account")
        try:
            payment_id = uuid.UUID(reference)
        except ValueError:
            raise _NotOursError(reference) from None
        if str(payment_id) != reference:
            raise _NotOursError(reference)
        result = REASONS.get((status, reason)) or STATUSES.get(status)
        if result is None:
            raise FormError(f"transactionStatus {status!r} is not of the agent")
        amount = from_agent(_amount(found.get("amount")), currency)
        return Verified(
            payment_id=payment_id, result=result, amount=amount, currency=currency
        )


class _UnconfirmedError(Exception):
    """Nothing of the request is confirmed: a signed field or the signature
    is missing or not of its type, or the signature does not hold."""
