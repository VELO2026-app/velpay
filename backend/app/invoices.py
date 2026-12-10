"""The acceptance of a signed invoice from the payment page (DM-257).

A token is ``<payload>.<signature>`` (contract 2.3). The checks, in their
order, and what each writes:

1. the signature -- one dot, both parts base64url without ``=``, a signature
   of 32 bytes equal (in constant time) to HMAC-SHA256 of the payload string
   by ``VELPAY_INVOICE_KEY``; anything wrong so far is ``bad_signature``,
   checked before the payload is read: a key from an unsigned token is never
   trusted, nothing is written by it;
2. the form of the signed invoice (contract 2.2) -- UTF-8 JSON, one object,
   no key twice, exactly the fields of ``v: 1``, each of its type and rule,
   the currency a money currency of ISO 4217, ``iat`` no more than
   ``IAT_SKEW_S`` in the future; anything wrong is ``bad_invoice``;
3. ``exp`` in the past -- ``expired``;
4. the key (``INSERT ... ON CONFLICT DO NOTHING``, then ``SELECT ... FOR
   UPDATE``): a new key is registered ``open``, or ``refused`` with the fact
   ``invoice.refused`` (``bad_currency`` -- the currency is not the
   profile's; ``no_method`` -- no available channel takes the amount); a key
   there already is the invoice of that key: other fields -- ``key_conflict``,
   its fact written once per key; ``paid`` -- ``already_paid``; ``expired``
   -- ``expired``; ``refused`` by ``no_method`` with channels now -- the
   transition ``refused -> open``, without a fact; refused otherwise, or
   ``open`` with no channel now -- the code for the page alone (contract 6,
   v0.7).

The codes ``bad_signature``, ``bad_invoice``, ``expired`` and
``already_paid`` are the page's alone: raised before anything is written.
The page never makes an invoice ``paid`` or ``expired``: those are the
server's paths (DM-260).

``check`` (steps 1-3) needs no database and runs before any transaction;
``accept`` (step 4) writes within the connection it is given and never
commits (DM-278).
"""

import base64
import binascii
import hashlib
import hmac
import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import strict_json
from app.configuration.models import Profile
from app.iso4217 import is_money
from app.ledger import append_fact, create_invoice, transition
from app.models import BIGINT_MAX, THREE_YEARS_S
from app.pricing import Quote, quotes

IAT_SKEW_S = 60
"""How far in the future ``iat`` may be: the clocks of the instance and of
velpay are not one."""

FIELDS = ("v", "key", "amount", "currency", "lang", "iat", "exp")
_PART = re.compile(r"[A-Za-z0-9_-]+")
_KEY = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CURRENCY = re.compile(r"[A-Z]{3}")
LANG: Final = re.compile(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*")
LANG_MAX: Final = 35
"""The form of a language tag (contract 2.2: BCP 47) and its longest length:
the one place of it (DM-278). The invoice's ``lang`` must be of it; the texts
of the page take it (``app.page_view``); ``app/page_static/logic.js`` holds
the same pattern and length, written out -- a test compares the text."""
SIGNATURE_BYTES = 32


class RefusalError(Exception):
    """A refusal with its machine-readable code (contract 6)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Invoice:
    """A signed invoice, its fields as contract 2.2 has them."""

    v: int
    key: str
    amount: int
    currency: str
    lang: str
    iat: int
    exp: int


def _decode(part: str) -> bytes:
    if not _PART.fullmatch(part) or len(part) % 4 == 1:
        raise RefusalError("bad_signature")
    try:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except (binascii.Error, ValueError):
        raise RefusalError("bad_signature") from None


def _whole(value: object, low: int, high: int) -> int:
    """A JSON integer within ``[low, high]`` -- not a bool, not a float."""
    if type(value) is not int or not low <= value <= high:
        raise RefusalError("bad_invoice")
    return value


def _text(value: object, form: re.Pattern[str], longest: int) -> str:
    if not isinstance(value, str) or len(value) > longest or not form.fullmatch(value):
        raise RefusalError("bad_invoice")
    return value


def signature(payload: str, secret: bytes) -> bytes:
    """HMAC-SHA256 of the string ``payload`` by ``secret`` (contract 2.3): the
    one function velpay checks a token by and the stand's command signs by
    (``app.stand_invoice``, DM-263)."""
    return hmac.new(secret, payload.encode("ascii"), hashlib.sha256).digest()


def verify(token: object, secret: bytes, now: int) -> Invoice:
    """The signed invoice of ``token``, or ``RefusalError`` with ``bad_signature``
    or ``bad_invoice`` (steps 1 and 2)."""
    if not isinstance(token, str) or token.count(".") != 1:
        raise RefusalError("bad_signature")
    payload, signed = token.split(".")
    given = _decode(signed)
    _decode(payload)
    expected = signature(payload, secret)
    if len(given) != SIGNATURE_BYTES or not hmac.compare_digest(given, expected):
        raise RefusalError("bad_signature")

    try:
        document: object = strict_json.loads(_decode(payload).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise RefusalError("bad_invoice") from None
    if not isinstance(document, dict) or set(document) != set(FIELDS):
        raise RefusalError("bad_invoice")
    v = _whole(document["v"], 1, 1)
    key = _text(document["key"], _KEY, 64)
    amount = _whole(document["amount"], 1, BIGINT_MAX)
    currency = _text(document["currency"], _CURRENCY, 3)
    if not is_money(currency):
        raise RefusalError("bad_invoice")
    lang = _text(document["lang"], LANG, LANG_MAX)
    iat = _whole(document["iat"], 0, now + IAT_SKEW_S)
    exp = _whole(document["exp"], iat + 1, iat + THREE_YEARS_S)
    return Invoice(v, key, amount, currency, lang, iat, exp)


@dataclass(frozen=True)
class Outcome:
    """What the page gets: the invoice's status and the channels that take
    it, or the code of a refusal written as a fact (``code``)."""

    invoice: Invoice
    status: str
    code: str | None
    channels: list[Quote]


def _decide(
    invoice: Invoice, profile: Profile, connections: Collection[str]
) -> tuple[str | None, list[Quote]]:
    """The code that refuses ``invoice`` now, or ``None`` and its channels."""
    if invoice.currency != profile.currency:
        return "bad_currency", []
    found = quotes(invoice.amount, invoice.currency, profile, connections)
    return (None, found) if found else ("no_method", [])


_ROW = text(
    "SELECT id, v, key, amount, currency, lang, iat, exp, status FROM invoices"
    " WHERE key = :key FOR UPDATE"
)
_REFUSED = text(
    "SELECT data ->> 'code' FROM facts WHERE key = :key AND type = 'invoice.refused'"
    " AND data ->> 'code' <> 'key_conflict' ORDER BY seq DESC LIMIT 1"
)
_CONFLICTED = text(
    "SELECT count(*) FROM facts WHERE key = :key AND type = 'invoice.refused'"
    " AND data ->> 'code' = 'key_conflict'"
)


def check(token: object, secret: bytes, at: datetime) -> Invoice:
    """Steps 1-3 for ``token`` at the moment ``at``, with no database: the
    signed invoice, or ``RefusalError`` with ``bad_signature``,
    ``bad_invoice`` or ``expired``. The page's endpoints call it before they
    open a transaction: a token not signed costs no connection, and is its
    code even when the database is down (DM-278)."""
    now = int(at.timestamp())
    invoice = verify(token, secret, now)
    if invoice.exp <= now:
        raise RefusalError("expired")
    return invoice


async def accept(
    conn: AsyncConnection,
    invoice: Invoice,
    profile: Profile,
    connections: Collection[str],
    at: datetime,
) -> Outcome:
    """Step 4 for ``invoice`` -- signed and in form, ``check`` has passed it --
    at the moment ``at``; ``RefusalError`` for a code of the page alone,
    before any write."""
    code, channels = _decide(invoice, profile, connections)
    status = "open" if code is None else "refused"
    created = await create_invoice(
        conn,
        key=invoice.key,
        v=invoice.v,
        amount=invoice.amount,
        currency=invoice.currency,
        lang=invoice.lang,
        iat=invoice.iat,
        exp=invoice.exp,
        status=status,
        at=at,
    )
    if created is not None:
        if code is not None:
            await append_fact(conn, "invoice.refused", invoice.key, {"code": code}, at)
        return Outcome(invoice, status, code, channels)

    row = (await conn.execute(_ROW, {"key": invoice.key})).one()
    stored = Invoice(
        row.v, row.key, row.amount, row.currency, row.lang, row.iat, row.exp
    )
    if stored != invoice:
        conflicts = (await conn.execute(_CONFLICTED, {"key": invoice.key})).scalar_one()
        if conflicts == 0:
            await append_fact(
                conn, "invoice.refused", invoice.key, {"code": "key_conflict"}, at
            )
        return Outcome(stored, row.status, "key_conflict", [])
    if row.status == "paid":
        raise RefusalError("already_paid")
    if row.status == "expired":
        raise RefusalError("expired")
    if row.status == "refused":
        last = (await conn.execute(_REFUSED, {"key": invoice.key})).scalar_one()
        if last == "no_method" and code is None:
            await transition(conn, "invoice", row.id, row.id, "refused", "open", at)
            return Outcome(invoice, "open", None, channels)
        return Outcome(invoice, "refused", code or last, [])
    return Outcome(invoice, row.status, code, channels)
