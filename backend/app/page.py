"""The endpoint of velpay's own payment page: ``POST /v1/page/invoice``.

The page takes the token from the fragment of its address (contract 3.1) and
sends it in the body, ``{"token": "..."}``; no key of the API -- the
signature is the proof. Only velpay's page reads it: its form is velpay's,
not the contract's for products (the answer to the gate of DM-257).

* 200 -- ``{"invoice": {"key", "amount", "currency", "minor_unit",
  "status"}, "channels": [{"id", "kind", "charge", "fee"}]}``: the invoice
  is open, each channel with the amount charged and its fee, in minor units;
  ``minor_unit`` -- the decimals of the currency by ISO 4217
  (``app.iso4217``), so the page shows an amount exactly, never by the
  browser's own table (DM-261);
* 422 -- ``{"code": "<code>"}`` for any refusal (contract 6): the page shows
  the text of the instance's Brand for it;
* 429 -- over the bound of the invoice's requests (``app.page_limit``,
  DM-419).

A body that is not ``{"token": <string>}`` is ``bad_signature``: nothing
signed came. The body is read strictly (``app.strict_json``): a key twice or
nesting too deep is not of the form either (DM-278). The token is checked
before a transaction is opened (``app.invoices.check``): a token not signed
costs no connection to the database.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app import strict_json
from app.invoices import Outcome, RefusalError, accept, check
from app.iso4217 import minor_units
from app.state import PageState, refused

router = APIRouter()


def _answer(outcome: Outcome) -> JSONResponse:
    if outcome.code is not None:
        return refused(outcome.code)
    invoice = outcome.invoice
    unit = minor_units(invoice.currency)
    if unit is None:
        raise RuntimeError("an invoice taken is of a money currency (DM-257)")
    return JSONResponse(
        {
            "invoice": {
                "key": invoice.key,
                "amount": invoice.amount,
                "currency": invoice.currency,
                "minor_unit": unit,
                "status": outcome.status,
            },
            "channels": [
                {
                    "id": quote.channel.id,
                    "kind": quote.channel.kind,
                    "charge": quote.charge,
                    "fee": quote.fee,
                }
                for quote in outcome.channels
            ],
        }
    )


@router.post("/v1/page/invoice")
async def page_invoice(request: Request) -> JSONResponse:
    state: PageState = request.app.state.page
    try:
        body: object = strict_json.loads(await request.body())
    except ValueError:  # not JSON, a key twice, nested too deep
        return refused("bad_signature")
    if not isinstance(body, dict) or set(body) != {"token"}:
        return refused("bad_signature")
    at = state.clock()
    try:
        invoice = check(body["token"], state.secret, at)
    except RefusalError as refusal:
        return refused(refusal.code)  # before any connection (DM-278)
    over = state.limits.invoice(request, invoice.key)
    if over is not None:
        return over
    connections = state.connections.available()
    try:
        async with state.engine.begin() as conn:
            outcome = await accept(conn, invoice, state.active.profile, connections, at)
    except RefusalError as refusal:
        return refused(refusal.code)
    return _answer(outcome)
