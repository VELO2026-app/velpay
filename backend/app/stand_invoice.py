"""Sign a test invoice and print the address of its payment page (DM-263).

    python -m app.stand_invoice --amount N --currency C --lang L --ttl S

The owner runs it on a test server, in the container ``app`` of velpay
(``docker compose ... exec app``): the machine gives no verb to a service,
only to a product (pridem v0.1.21, ``verbs`` of ``kind: product``), and the
key the invoice is signed by never leaves the container -- the command prints
the address alone. Root of the server sees the environment anyway: "the key
is not in a person's hands" here means "the command never shows it and never
writes it to a log", nothing more.

The order, and what each step answers:

1. ``Settings`` from the environment of the container; the role of the
   server first: ``VELPAY_SERVER_ROLE`` -- ``server.role`` of the instance's
   passport -- must be the literal ``test``. Absent, empty, ``prod``,
   ``preview`` or any other word -- ``not_test_server`` on stderr, exit 2,
   nothing signed, the arguments not even read. Settings refused for another
   variable -- ``settings:`` and the names, never a value, exit 2.
2. The arguments: the amount in minor units, the currency, the language, the
   lifetime in seconds; ``exp`` is ``iat`` + the lifetime.
3. The invoice of contract 2.2: ``v: 1``, ``key`` -- ``test-`` and a new random
   word on every call, ``iat`` -- now. Signed by ``app.invoices.signature``,
   the function the page checks a token by, never a copy (contract 2.3).
4. The token is read back by ``app.invoices.verify`` before anything is
   printed: an invoice outside contract 2.2 (an amount of 0, ``uah``, a
   lifetime over three years) is ``bad_invoice`` on stderr, exit 2 -- the
   rules of the page, not a second copy of them.
5. Exit 0 and one line on stdout: ``VELPAY_PUBLIC_URL`` + ``#`` + the token.

The currency is not checked against the profile and the amount not against
its limits: on the stand the page turns them into the facts ``bad_currency``
and ``no_method``, which is what the stand measures.

Nothing is written to the database, nothing logged.
"""

import argparse
import base64
import json
import secrets
import sys
import time
from collections.abc import Callable, Sequence
from typing import TextIO

from pydantic import ValidationError

from app.config import Settings
from app.invoices import RefusalError, signature, verify

TEST_ROLE = "test"
"""The one role of the server the command runs on: refusal by default."""

ROLE_VARIABLE = "VELPAY_SERVER_ROLE"
KEY_PREFIX = "test-"
KEY_RANDOM_BYTES = 24
"""``token_urlsafe(24)``: 32 characters of ``A-Z a-z 0-9 _ -``; with the
prefix 37, within the 64 of contract 2.2."""

REFUSED = 2


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def token_of(document: dict[str, object], secret: bytes) -> str:
    """``<payload>.<signature>`` of contract 2.3 for ``document``."""
    payload = _b64(json.dumps(document, separators=(",", ":")).encode("utf-8"))
    return f"{payload}.{_b64(signature(payload, secret))}"


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.stand_invoice",
        description="Sign a test invoice and print its payment page address.",
    )
    parser.add_argument("--amount", type=int, required=True)
    parser.add_argument("--currency", required=True)
    parser.add_argument("--lang", required=True)
    parser.add_argument("--ttl", type=int, required=True)
    return parser.parse_args(argv)


def main(
    argv: Sequence[str] | None = None,
    *,
    clock: Callable[[], float] = time.time,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
) -> int:
    """Steps 1-5; the exit code."""
    try:
        settings = Settings()
    except ValidationError as refused:
        names = sorted({str(item["loc"][0]) for item in refused.errors()})
        if ROLE_VARIABLE in names:
            print("not_test_server", file=err)
        else:
            print("settings: " + " ".join(names), file=err)
        return REFUSED
    if settings.server_role != TEST_ROLE:
        print("not_test_server", file=err)
        return REFUSED

    given = _arguments(argv)
    now = int(clock())
    document: dict[str, object] = {
        "v": 1,
        "key": KEY_PREFIX + secrets.token_urlsafe(KEY_RANDOM_BYTES),
        "amount": given.amount,
        "currency": given.currency,
        "lang": given.lang,
        "iat": now,
        "exp": now + given.ttl,
    }
    secret = settings.invoice_key.get_secret_value().encode("utf-8")
    token = token_of(document, secret)
    try:
        verify(token, secret, now)
    except RefusalError as refusal:
        print(refusal.code, file=err)
        return REFUSED
    print(f"{settings.public_url}#{token}", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
