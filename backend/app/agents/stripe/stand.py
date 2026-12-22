"""A Checkout Session of the embedded page, for the measurement (DM-368).

The agent's documentation, read on 2026-12-22:

* [S] docs.stripe.com/api/checkout/sessions/create -- the session;
* [M] docs.stripe.com/payments/managed-payments/set-up and
  .../update-checkout -- ``managed_payments[enabled]``, the tax code of the
  product, the parameters not to send;
* [P] docs.stripe.com/security/guide -- the policy of the page's content;
* [R] docs.stripe.com/payments/checkout/custom-success-page --
  ``redirect_on_completion``;
* [L] docs.stripe.com/payments/currencies/localize-prices/adaptive-pricing --
  the test e-mail ``test+location_XX@example.com``: a buyer of a country, no
  person;
* [K] docs.stripe.com/keys -- the publishable key is made for the browser;
  a restricted key begins with ``rk_``, a key of a sandbox has ``_test_``.

One session is one item of 10.00 USD, its tax inside the price, and creates
no payment of velpay: the invoice of the product is not charged. The session
lives 31 minutes: the agent takes 30 at least, counted from its own clock at
the creation, so exactly 30 of velpay's clock would be refused by the time
of the call.

Only keys of a sandbox are taken: the secret one restricted (``rk_test_``),
and an answer with ``livemode`` anything but ``false`` is refused.
"""

import json
import time
from collections.abc import Mapping
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.agents.interface import HttpClient, StandFailedError, StandRequest

SESSIONS_URL: Final = "https://api.stripe.com/v1/checkout/sessions"
API_VERSION: Final = "2026-12-16.endive"
"""The version of the API; ``mount.js`` loads the script of the same name."""
AMOUNT: Final = "1000"
CURRENCY: Final = "usd"
TAX_CODE: Final = "txcd_10000000"
"""[M]: "General - Electronically Supplied Services" -- of the measurement."""
LIFETIME_S: Final = 31 * 60

VARIANTS: Final = ("never", "if_required")
"""[R]: ``never`` -- the methods that leave for another site are off;
``if_required`` -- they are there: the pair that shows which ones."""
COUNTRIES: Final = ("", "US", "BE", "BR")

SOURCES: Final[Mapping[str, tuple[str, ...]]] = {
    "script-src": (
        "https://checkout.stripe.com",
        "https://js.stripe.com",
        "https://*.js.stripe.com",
    ),
    "frame-src": (
        "https://checkout.stripe.com",
        "https://js.stripe.com",
        "https://*.js.stripe.com",
        "https://hooks.stripe.com",
        "https://link.com",
        "https://*.link.com",
    ),
    "connect-src": (
        "https://checkout.stripe.com",
        "https://api.stripe.com",
        "https://link.com",
        "https://*.link.com",
    ),
    "img-src": ("https://*.stripe.com", "https://*.link.com"),
}
"""[P], the lists of Checkout, Stripe.js and Link together. The hosts of the
maps are left out: [P] names them for the Address Element."""


class Secrets(BaseModel):
    """The entry of ``VELPAY_CONNECTION_SECRETS``: keys of a sandbox alone."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    secret_key: Annotated[
        str, StringConstraints(pattern=r"^rk_test_[A-Za-z0-9_]{8,250}$")
    ] = Field(alias="secretKey")
    publishable_key: Annotated[
        str, StringConstraints(pattern=r"^pk_test_[A-Za-z0-9_]{8,250}$")
    ] = Field(alias="publishableKey")

    def __repr__(self) -> str:
        return "Secrets(...)"


def now() -> int:
    """Seconds of Unix time."""
    return int(time.time())


def _object(body: bytes, status: int) -> dict[str, object]:
    try:
        found: object = json.loads(body)
    except (ValueError, RecursionError):
        raise StandFailedError(status, "not_json") from None
    if not isinstance(found, dict):
        raise StandFailedError(status, "not_an_object")
    return found


def _refusal(found: dict[str, object], status: int) -> StandFailedError:
    """The agent's own words of an error: its code, or its type with none,
    and the parameter it names; its message stays unread."""
    error = found.get("error")
    given = error if isinstance(error, dict) else {}
    code = given.get("code") or given.get("type")
    param = given.get("param")
    return StandFailedError(
        status,
        code if isinstance(code, str) else "",
        param if isinstance(param, str) else "",
    )


async def open_form(
    client: HttpClient, secrets: BaseModel, request: StandRequest
) -> Mapping[str, str]:
    """A session of the embedded page: the publishable key and the session's
    secret for the browser, or ``StandFailedError``."""
    if not isinstance(secrets, Secrets):
        raise TypeError("the measurement of this agent has its own secrets")
    item = "line_items[0]"
    form = {
        "mode": "payment",
        "ui_mode": "embedded_page",
        "managed_payments[enabled]": "true",
        f"{item}[quantity]": "1",
        f"{item}[price_data][currency]": CURRENCY,
        f"{item}[price_data][unit_amount]": AMOUNT,
        f"{item}[price_data][tax_behavior]": "inclusive",
        f"{item}[price_data][product_data][name]": "Measurement",
        f"{item}[price_data][product_data][tax_code]": TAX_CODE,
        "redirect_on_completion": request.variant,
        "expires_at": str(now() + LIFETIME_S),
        "client_reference_id": request.run,
    }
    if request.variant != "never":
        form["return_url"] = request.return_url
    if request.country:
        form["customer_email"] = f"test+location_{request.country}@example.com"
    response = await client.post(
        SESSIONS_URL,
        data=form,
        headers={
            "Authorization": f"Bearer {secrets.secret_key}",
            "Stripe-Version": API_VERSION,
        },
    )
    found = _object(response.content, response.status_code)
    if response.status_code != 200:
        raise _refusal(found, response.status_code)
    if found.get("livemode") is not False:
        raise StandFailedError(response.status_code, "not_test_mode")
    session = found.get("client_secret")
    if not isinstance(session, str) or not session:
        raise StandFailedError(response.status_code, "no_session")
    return {"key": secrets.publishable_key, "session": session}
