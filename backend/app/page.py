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
  the text of the instance's Brand for it.

A body that is not ``{"token": <string>}`` is ``bad_signature``: nothing
signed came.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine

from app.agents.boundary import Connections
from app.configuration.loader import ActiveProfile
from app.invoices import Outcome, RefusalError, accept
from app.iso4217 import minor_units

router = APIRouter()


@dataclass(frozen=True)
class PageState:
    """What the endpoint reads, set on ``app.state.page`` by ``create_app``."""

    engine: AsyncEngine
    secret: bytes
    active: ActiveProfile
    connections: Connections


def now() -> datetime:
    """The moment of a request, UTC."""
    return datetime.now(UTC)


def _refused(code: str) -> JSONResponse:
    return JSONResponse({"code": code}, status_code=422)


def _answer(outcome: Outcome) -> JSONResponse:
    if outcome.code is not None:
        return _refused(outcome.code)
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
        body: object = json.loads(await request.body())
    except ValueError:
        return _refused("bad_signature")
    if not isinstance(body, dict) or set(body) != {"token"}:
        return _refused("bad_signature")
    connections = state.connections.available()
    try:
        async with state.engine.begin() as conn:
            outcome = await accept(
                conn,
                body["token"],
                state.secret,
                state.active.profile,
                connections,
                request.app.state.clock(),
            )
    except RefusalError as refusal:
        return _refused(refusal.code)
    return _answer(outcome)
