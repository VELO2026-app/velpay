"""The form of an attempt already begun: its key, and ``POST /v1/page/attempt``
(DM-411).

The document of an embedded form (``app/page_static/embedded.js``) shares its
window with the agent's script, so it is never given the invoice's token: with
it an attempt is begun, not only shown. It is given the key of its attempt,
which stays in its address, so the document loaded again -- its frame
reloaded, "back", a tab restored -- shows the same form.

The key is ``<payload>.<signature>``: the base64url of JSON ``{"payment",
"lang", "key"}`` -- the payment, the language of the page and the invoice's key
-- and HMAC-SHA256 of that string by a key derived from
``VELPAY_INVOICE_KEY`` with a label of its own (``_signing_key``): neither is
the token taken here nor the attempt's key by ``app.invoices``. It holds no
term: whether the attempt lives is the database's to say. What the agent's
script learns of it is the invoice's key alone, which proves nothing without
the token's signature (contract 3.6). The key is never logged.

``POST /v1/page/attempt`` ``{"attempt": "<key>", "channel": "<id>"}`` only
reads -- one SELECT, nothing written or held, the agent not called:

* 200 -- ``{"params": {...}}``: what opens the agent's form, as the agent gave
  it, while the attempt lives: the payment ``created`` or ``pending``, before
  its action's ``expires_at``, the invoice not paid. An invoice past its own
  term is no end of an attempt begun: its late payment is a fact still (TZ
  9.6). Nor is the connection down or a tariff changed: what is begun ends on
  its own amount (TZ 10.4a, 10.10);
* 422 -- ``{"code"}``: ``already_paid`` -- the invoice is, by this attempt or
  another; the code of the payment's unpaid end (``ENDS``);
  ``attempt_expired`` past the term; ``bad_signature`` -- a body not of the
  form, a key not velpay's, checked before any connection to the database, or
  a channel not the attempt's.
"""

import base64
import hashlib
import hmac
import json
import re
import uuid
from typing import Final

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import strict_json
from app.invoices import signature
from app.state import PageState, refused

router = APIRouter()

LABEL: Final = b"velpay attempt key v1"
ENDS: Final = {
    "declined": "declined",
    "cancelled": "cancelled",
    "expired": "attempt_expired",
    "failed": "agent_unavailable",
}
"""The code the page shows for a payment at an unpaid end."""
_KEY: Final = re.compile(r"([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)")

_ATTEMPT = text(
    "SELECT p.status, p.channel, i.status AS invoice, a.params, a.expires_at"
    " FROM payments p JOIN invoices i ON i.id = p.invoice_id"
    " JOIN payment_actions a ON a.payment_id = p.id WHERE p.id = :id"
)


def _signing_key(secret: bytes) -> bytes:
    return hmac.new(secret, LABEL, hashlib.sha256).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def attempt_key(payment: str, lang: str, key: str, secret: bytes) -> str:
    """The key of the attempt ``payment`` of the invoice ``key``: the same for
    the same attempt, however often it is asked for."""
    document = {"payment": payment, "lang": lang, "key": key}
    payload = _b64(json.dumps(document).encode("utf-8"))
    return f"{payload}.{_b64(signature(payload, _signing_key(secret)))}"


def payment_of(key: object, secret: bytes) -> uuid.UUID | None:
    """The payment of a key velpay signed; ``None`` for anything else."""
    found = _KEY.fullmatch(key) if isinstance(key, str) else None
    if found is None:
        return None
    payload, given = found.groups()
    if not hmac.compare_digest(_b64(signature(payload, _signing_key(secret))), given):
        return None
    document = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return uuid.UUID(document["payment"])


@router.post("/v1/page/attempt")
async def page_attempt(request: Request) -> JSONResponse:
    state: PageState = request.app.state.page
    try:
        body: object = strict_json.loads(await request.body())
    except ValueError:  # not JSON, a key twice, nested too deep
        return refused("bad_signature")
    if not isinstance(body, dict) or set(body) != {"attempt", "channel"}:
        return refused("bad_signature")
    payment = payment_of(body["attempt"], state.secret)
    if payment is None:
        return refused("bad_signature")  # before any connection (DM-278)
    async with state.engine.connect() as conn:
        row = (await conn.execute(_ATTEMPT, {"id": payment})).one_or_none()
    if row is None or row.channel != body["channel"]:
        return refused("bad_signature")
    if row.invoice == "paid":
        return refused("already_paid")
    if row.status in ENDS:
        return refused(ENDS[row.status])
    if state.clock() >= row.expires_at:
        return refused("attempt_expired")
    return JSONResponse({"params": row.params})
