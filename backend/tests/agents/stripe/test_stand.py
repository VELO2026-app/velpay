"""Stripe's part of the measurement (DM-368): the session asked for, what is
read of the answer, the keys taken and the sources declared.

No call goes to the agent: the client is a ``httpx.MockTransport``. The forms
are the agent's documentation, named in ``app.agents.stripe.stand``; the
answers are its example of a session cut to the fields read.
"""

import asyncio
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import ValidationError

from app.agents.interface import StandFailedError, StandRequest
from app.agents.stripe import STAND, stand
from app.agents.stripe.stand import Secrets, open_form
from app.stand_page import policies

KEY = "rk_test_invented_not_a_key"
PUBLIC = "pk_test_invented_not_a_key"
KEYS = Secrets(secretKey=KEY, publishableKey=PUBLIC)
SESSION = {
    "id": "cs_test_invented",
    "object": "checkout.session",
    "client_secret": "cs_test_invented_secret_x",
    "livemode": False,
}
NOW = 1_800_000_000

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stand, "now", lambda: NOW)


def opened(
    handler: Handler, variant: str = "never", country: str = ""
) -> tuple[Mapping[str, str], list[httpx.Request]]:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    async def run() -> Mapping[str, str]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
            return await open_form(
                client,
                KEYS,
                StandRequest(
                    "ABCDE", variant, country, "https://pay.instance.test/?returned"
                ),
            )

    return asyncio.run(run()), sent


def answers(body: object, status: int = 200) -> Handler:
    return lambda _: httpx.Response(status, json=body)


FORM = {
    "mode": ["payment"],
    "ui_mode": ["embedded_page"],
    "managed_payments[enabled]": ["true"],
    "line_items[0][quantity]": ["1"],
    "line_items[0][price_data][currency]": ["usd"],
    "line_items[0][price_data][unit_amount]": ["1000"],
    "line_items[0][price_data][tax_behavior]": ["inclusive"],
    "line_items[0][price_data][product_data][name]": ["Measurement"],
    "line_items[0][price_data][product_data][tax_code]": ["txcd_10000000"],
    "redirect_on_completion": ["never"],
    "expires_at": ["1800001860"],
    "client_reference_id": ["ABCDE"],
}


def test_the_session_is_the_documented_request() -> None:
    page, sent = opened(answers(SESSION))
    assert page == {"key": PUBLIC, "session": "cs_test_invented_secret_x"}
    (call,) = sent
    assert call.method == "POST"
    assert str(call.url) == "https://api.stripe.com/v1/checkout/sessions"
    assert call.headers["authorization"] == f"Bearer {KEY}"
    assert call.headers["stripe-version"] == "2026-12-16.endive"
    assert call.headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(call.content.decode(), strict_parsing=True) == FORM


def test_the_pair_variant_comes_back_and_a_country_is_an_invented_buyer() -> None:
    _, sent = opened(answers(SESSION), "if_required", "BE")
    assert parse_qs(sent[0].content.decode(), strict_parsing=True) == {
        **FORM,
        "redirect_on_completion": ["if_required"],
        "return_url": ["https://pay.instance.test/?returned"],
        "customer_email": ["test+location_BE@example.com"],
    }


def test_the_secret_key_never_goes_to_the_page() -> None:
    page, _ = opened(answers(SESSION))
    assert KEY not in json.dumps(dict(page))


@pytest.mark.parametrize(
    ("handler", "status", "code", "param"),
    [
        (
            answers(
                {
                    "error": {
                        "type": "invalid_request_error",
                        "code": "parameter_unknown",
                        "param": "managed_payments[enabled]",
                        "message": "a text",
                    }
                },
                400,
            ),
            400,
            "parameter_unknown",
            "managed_payments[enabled]",
        ),
        (
            answers({"error": {"type": "invalid_request_error"}}, 401),
            401,
            "invalid_request_error",
            "",
        ),
        (answers({"error": "text"}, 500), 500, "", ""),
        (lambda _: httpx.Response(502, content=b"<html>"), 502, "not_json", ""),
        (answers([]), 200, "not_an_object", ""),
        (answers({**SESSION, "livemode": True}), 200, "not_test_mode", ""),
        (answers({**SESSION, "livemode": None}), 200, "not_test_mode", ""),
        (answers({**SESSION, "client_secret": None}), 200, "no_session", ""),
        (answers({**SESSION, "client_secret": ""}), 200, "no_session", ""),
    ],
)
def test_an_answer_with_no_form_is_its_code(
    handler: Handler, status: int, code: str, param: str
) -> None:
    with pytest.raises(StandFailedError) as failed:
        opened(handler)
    found = failed.value
    assert (found.http_status, found.code, found.param) == (status, code, param)


@pytest.mark.parametrize(
    "changed",
    [
        {"secretKey": "sk_test_invented_not_a_key"},
        {"secretKey": "rk_live_invented_not_a_key"},
        {"secretKey": PUBLIC},
        {"publishableKey": "pk_live_invented_not_a_key"},
        {"publishableKey": KEY},
        {"secretKey": f"{KEY}\n"},
        {"more": "x"},
    ],
)
def test_only_restricted_keys_of_a_sandbox_are_taken(changed: dict[str, str]) -> None:
    entry = {"secretKey": KEY, "publishableKey": PUBLIC, **changed}
    with pytest.raises(ValidationError):
        Secrets.model_validate(entry)


def test_the_keys_are_taken_and_not_shown() -> None:
    entry = {"secretKey": KEY, "publishableKey": PUBLIC}
    assert Secrets.model_validate(entry) == KEYS
    assert repr(KEYS) == "Secrets(...)"


def test_the_policy_in_force_is_the_documented_list_and_no_more() -> None:
    """docs.stripe.com/security/guide: Checkout, Stripe.js, Link; the hosts of
    the maps are of the Address Element and stay out."""
    enforced, _ = policies(STAND, "https://instance.test/", (), "ABCDE")
    assert enforced == (
        "default-src 'none';"
        " script-src 'self' https://checkout.stripe.com https://js.stripe.com"
        " https://*.js.stripe.com;"
        " style-src 'self';"
        " img-src 'self' https://*.stripe.com https://*.link.com;"
        " connect-src 'self' https://checkout.stripe.com https://api.stripe.com"
        " https://link.com https://*.link.com;"
        " frame-src https://checkout.stripe.com https://js.stripe.com"
        " https://*.js.stripe.com https://hooks.stripe.com https://link.com"
        " https://*.link.com;"
        " report-uri /v1/page/stand/report?run=ABCDE&policy=enforced;"
        " frame-ancestors https://instance.test; form-action 'none'; base-uri 'none';"
        " require-trusted-types-for 'script'"
    )


def test_the_script_and_the_api_are_of_one_version() -> None:
    script = (Path(stand.__file__).parent / "mount.js").read_bytes()
    assert STAND.script == script
    assert script.count(b"https://js.stripe.com/endive/stripe.js") == 1
    assert stand.API_VERSION.endswith(".endive")


def test_the_choices_of_the_measurement() -> None:
    assert STAND.name == "stripe"
    assert STAND.variants == ("never", "if_required")
    assert STAND.countries == ("", "US", "BE", "BR")
