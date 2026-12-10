"""The adapter of one connection of this agent (DM-262).

Every form below is the agent's documentation, saved as files by the owner
on 2026-12-09 (the source of the tests too):

* [P] "Accept payment (Purchase)", wiki.wayforpay.com/en/view/852102;
* [C] "Codes of responses", wiki.wayforpay.com/en/view/852131 (saved again
  on 2026-12-10 for the codes of a reason, DM-283);
* [S] "Checking of payment status (Check Status)",
  wiki.wayforpay.com/en/view/852117;
* [T] "Тестові реквізити", wiki.wayforpay.com/view/852472.

``create_payment`` -- a Purchase sent by the server with ``behavior=offline``
([P], "To implement payments in the mobile application"): the fields of
Purchase as a form, POST to ``https://secure.wayforpay.com/pay?behavior=offline``;
the answer is ``{"url": "https://secure.wayforpay.com/page?vkh=..."}`` -- the
address of the agent's payment page, which the page opens as the
connection's ``pages`` say for the method (``frame`` or ``external``). The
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
kept nor logged (TZ 13.11); every other field is dropped. The amount is a
``Decimal`` of the number's own text (TZ 13.4), never a float. A body not
JSON of an object (nested too deep too), a signed field missing or of no
string or number, no ``merchantSignature``, a signature that does not hold,
any exception at all before the signature holds (DM-287): ``unconfirmed`` --
nothing of it comes from the agent. A Check Status answer the same way is
``OrderOdd``. Only after the
signature holds is the rest checked, and a refusal there is ``form``
(DM-278).

``callback_reply`` -- ``{"orderReference", "status": "accept", "time",
"signature"}``, the signature of ``orderReference;status;time`` ([P]).

``status`` -- Check Status ([S]): JSON POST to ``https://api.wayforpay.com/api``
with ``transactionType`` CHECK_STATUS, signed ``merchantAccount;
orderReference``; the answer is signed as the callback is and read the same
way. ``probe`` asks the status of an order that cannot exist and wants the
answer "not found".

The statuses ([C], "Statuses of transaction") and the core's outcome --
the table of the gate of DM-262:

    inProcessing, WaitingAuthComplete, Pending   -> pending
    Approved                                     -> approved
    Declined                                     -> declined
    Refunded, Voided, RefundInProcessing         -> declined (no money kept)
    Expired                                      -> expired

A status not in it is not of the agent's form: an error of the connection,
never a guess.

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

KNOWN CEILING -- the form of an amount in a string of a signature.
1. Mechanics: [P] shows "1547.36" and a price "1000" and nothing between --
   not whether a whole or a ten of kopecks is written "100.00", "100.0" or
   "100", "100.50" or "100.5". The adapter writes the shortest decimal
   (``to_agent``: "100", "100.5", "1547.36") in the field and in its
   signature alike; the agent's callback is checked on the text of its own
   number, as it came.
2. Status: acknowledged by design.
3. Task: DM-263 (the stand) -- the record of the exact forms (TZ 13.6).
4. Trigger: a Purchase refused with reasonCode 1113 (invalid signature), or
   a callback refused as ``signature``, on the stand.
5. Agreed fix: the form the stand records, in ``to_agent`` alone.
6. Rejected: a form per amount guessed from the examples; two forms tried in
   turn (a signature that "passes one way or another" is no check).

KNOWN CEILING -- the answer of Check Status to an order the agent has not.
1. Mechanics: [S] shows only a found order; [C] names code 1127 "Order Not
   Found". The adapter takes an answer with ``reasonCode`` 1127, its own
   ``orderReference`` and no ``transactionStatus`` as ``Unknown``; anything
   else without a status is ``OrderOdd`` (DM-281) -- the boundary tells one
   order from a format changed by ``probe``.
2. Status: acknowledged by design.
3. Task: DM-263 (the stand).
4. Trigger: ``probe`` failing on the stand, or a reconciliation of an
   attempt the agent never got that does not come to ``Unknown``.
5. Agreed fix: the form the stand records, in ``_unknown`` alone.
6. Rejected: any answer without a status taken as ``Unknown`` (an error of
   the agent would expire a paid attempt).

KNOWN CEILING -- the example signature of [P].
1. Mechanics: the hash [P] gives for its example string and key,
   ``b95932786cbe243a76b014846b63fe92``, is not the HMAC_MD5 of that string
   with that key (``4941ea0c7f5b4833c2bd06b1fefcdc0b``, by Python and by
   openssl alike); [S] repeats the same hash as a placeholder. The rule of
   the string is taken from the text of [P]; the tests hold the HMAC of the
   documented base line, not the page's hash.
2. Status: acknowledged by design.
3. Task: DM-263 (the stand).
4. Trigger: the agent refusing a signature of velpay on the stand.
5. Agreed fix: the stand's record of a signed request.
6. Rejected: matching the page's hash by changing the rule.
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
    OrderOdd,
    PageAction,
    PaymentRequest,
    RawReply,
    RawRequest,
    Result,
    Unknown,
    Verified,
    minor_units,
)
from app.agents.wayforpay.config import Params, Secrets

PURCHASE_URL: Final = "https://secure.wayforpay.com/pay?behavior=offline"
API_URL: Final = "https://api.wayforpay.com/api"
PAGE_HOST: Final = "secure.wayforpay.com"
API_VERSION: Final = 1
NOT_FOUND: Final = "1127"
"""[C]: "Order Not Found"."""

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
    "inProcessing": "pending",
    "WaitingAuthComplete": "pending",
    "Pending": "pending",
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


def _text(value: object, name: str) -> str:
    """A field of a signature as its text: a string as it is, a number as
    the text it came in (``Decimal`` of ``parse_float``/``parse_int``)."""
    if isinstance(value, str):
        return value
    if isinstance(value, Decimal):
        return str(value)
    raise _UnconfirmedError(f"{name} is not a string or a number")


def _amount(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation:
            raise FormError("amount is not a number") from None
    raise FormError("amount is not a string or a number")


def _json(body: bytes) -> dict[str, object]:
    """JSON of one object, every number a ``Decimal`` of its own text."""
    try:
        found = json.loads(body, parse_float=Decimal, parse_int=Decimal)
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
        if not isinstance(url, str) or not url.startswith(f"https://{PAGE_HOST}/"):
            raise FormError("Purchase gave no address of the agent's page")
        return PageAction(kind=params.pages[request.method], url=url)

    # -- the callback ------------------------------------------------------------------

    async def parse_callback(self, request: RawRequest) -> Verified | CallbackRefused:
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
        try:
            return self._checked(found, parts)
        except FormError:
            return CallbackRefused(reason="form")

    async def callback_reply(self, verdict: Verified) -> RawReply:
        reference = str(verdict.payment_id)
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

    async def status(self, payment_id: uuid.UUID) -> Verified | Unknown | OrderOdd:
        """Not 200, not JSON of an object: ``FormError`` -- the agent did not
        answer as the agent. Anything wrong within its answer of the order --
        no status and no "not found", the signature, another order, the
        account, a status or an amount not of the agent: ``OrderOdd``
        (DM-281); the boundary tells one order from a format by ``probe``."""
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
            if "transactionStatus" not in found:
                return self._unknown(found, payment_id)
            verdict = self._checked(found, self._confirmed(found))
        except (FormError, _UnconfirmedError):
            return OrderOdd(payment_id=payment_id)
        if verdict.payment_id != payment_id:
            return OrderOdd(payment_id=payment_id)
        return verdict

    def _unknown(self, found: dict[str, object], payment_id: uuid.UUID) -> Unknown:
        code = found.get("reasonCode")
        if (
            isinstance(code, (str, Decimal))
            and str(code) == NOT_FOUND
            and found.get("orderReference") == str(payment_id)
        ):
            return Unknown(payment_id=payment_id)
        raise FormError("Check Status gave no status and no 'not found'")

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
            raise FormError("orderReference is no payment of velpay") from None
        if str(payment_id) != reference:
            raise FormError("orderReference is not in velpay's form")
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
