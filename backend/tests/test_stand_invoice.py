"""The stand's command (DM-263): a test invoice signed by velpay's own key,
its page address printed, on a test server alone.

The expected token is a literal, computed apart from the code (HMAC-SHA256
of contract 2.3 by hand): a change of ``app.invoices.signature`` moves the
page and the command together, and only the literal sees it (par0 9)."""

import base64
import io
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from starlette.testclient import TestClient

import app.stand_invoice as command
from tests.conftest import BACKEND, TEST_ENV, client_for
from tests.test_invoice_page import CHANNELS, NOW_S, ask, make_app, rows

ADDRESS = "https://pay.instance.test/#"
KEY = TEST_ENV["VELPAY_INVOICE_KEY"]
FIXED = "R" * 32
"""The random word of ``key``, fixed by the test that compares a literal."""

# {"v":1,"key":"test-RRRRRRRRRRRRRRRRRRRRRRRRRRRRRRRR","amount":50000,
#  "currency":"EUR","lang":"en","iat":1796724000,"exp":1796727600}
LITERAL = (
    "https://pay.instance.test/#"
    "eyJ2IjoxLCJrZXkiOiJ0ZXN0LVJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSUlJSIiwiYW1vdW"
    "50Ijo1MDAwMCwiY3VycmVuY3kiOiJFVVIiLCJsYW5nIjoiZW4iLCJpYXQiOjE3OTY3MjQwMDAsImV4c"
    "CI6MTc5NjcyNzYwMH0"
    ".L2nnZKc2Qgbst4t__vplbxE0fzt4OlFogaTl6aYNmro"
)
ARGS = ["--amount", "50000", "--currency", "EUR", "--lang", "en", "--ttl", "3600"]
THREE_YEARS_S = 94_694_400
"""1096 days: the longest three calendar years (contract 2.2, app/models.py)."""


@pytest.fixture
def stand(monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment of the container ``app`` on a test server."""
    for name, value in TEST_ENV.items():
        monkeypatch.setenv(name, value)


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = command.main(argv, clock=lambda: NOW_S, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


def payload_of(line: str) -> dict[str, object]:
    token = line.removeprefix(ADDRESS).strip()
    part = token.split(".")[0]
    raw = part + "=" * (-len(part) % 4)
    document = json.loads(base64.urlsafe_b64decode(raw))
    assert isinstance(document, dict)
    return document


# -- on a test server ---------------------------------------------------------------


@pytest.mark.usefixtures("stand")
def test_the_address_is_the_literal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole line, byte for byte: the address of the page, ``#``, the
    token of contract 2.2-2.3 signed by ``VELPAY_INVOICE_KEY``."""
    monkeypatch.setattr("app.stand_invoice.secrets.token_urlsafe", lambda n: FIXED)
    assert run(ARGS) == (0, LITERAL + "\n", "")


@pytest.mark.usefixtures("stand")
def test_the_invoice_has_the_fields_of_the_contract() -> None:
    code, out, err = run(ARGS)
    assert (code, err) == (0, "")
    assert out.startswith(ADDRESS) and out.endswith("\n") and out.count("\n") == 1
    document = payload_of(out)
    key = document.pop("key")
    assert isinstance(key, str)
    assert re.fullmatch(r"test-[A-Za-z0-9_-]{32}", key)
    assert document == {
        "v": 1,
        "amount": 50000,
        "currency": "EUR",
        "lang": "en",
        "iat": 1796724000,
        "exp": 1796727600,
    }


@pytest.mark.usefixtures("stand")
def test_twice_is_two_invoices() -> None:
    """Twin REPEAT: a new key on every call -- never the same invoice."""
    first, second = run(ARGS), run(ARGS)
    assert first[0] == second[0] == 0
    keys = {payload_of(first[1])["key"], payload_of(second[1])["key"]}
    assert len(keys) == 2


@pytest.mark.usefixtures("stand")
def test_the_key_is_never_printed() -> None:
    """The address is there and not empty -- and the signing key is in
    neither stream, whole or as its marker."""
    code, out, err = run(ARGS)
    assert code == 0 and out.startswith(ADDRESS) and len(out) > len(ADDRESS) + 40
    assert KEY not in out + err
    assert KEY[:16] not in out + err


@pytest.fixture
def page(
    tmp_path: Path, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, str]]:
    for name, value in TEST_ENV.items():
        monkeypatch.setenv(name, value)
    for client in client_for(make_app(tmp_path / "set", migrated_db, CHANNELS)):
        yield client, migrated_db


def test_the_page_takes_the_token(page: tuple[TestClient, str]) -> None:
    """What the command prints, the page of velpay accepts: the invoice is
    registered ``open`` under the command's key."""
    client, url = page
    code, out, _ = run(ARGS)
    assert code == 0
    key = payload_of(out)["key"]
    status, body = ask(client, out.removeprefix(ADDRESS).strip())
    assert status == 200
    assert isinstance(body, dict) and body["invoice"]["status"] == "open"
    assert rows(url)["invoices"] == [(key, "open")]


def test_the_currency_is_not_checked_against_the_profile(
    page: tuple[TestClient, str],
) -> None:
    """The command signs what it is given; the page refuses it by a fact --
    what the stand measures (the profile here is in EUR)."""
    client, url = page
    code, out, err = run([*ARGS[:2], "--currency", "UAH", *ARGS[4:]])
    assert (code, err) == (0, "")
    key = payload_of(out)["key"]
    assert ask(client, out.removeprefix(ADDRESS).strip()) == (
        422,
        {"code": "bad_currency"},
    )
    facts = rows(url)["facts"]
    assert facts == [(key, "invoice.refused", {"code": "bad_currency"})]


@pytest.mark.usefixtures("stand")
@pytest.mark.parametrize(
    "changed",
    [
        ["--amount", "0"],
        ["--amount", "-1"],
        ["--currency", "uah"],
        ["--currency", "XXX"],
        ["--lang", "1"],
        ["--ttl", "0"],
        ["--ttl", str(THREE_YEARS_S + 1)],
    ],
)
def test_an_invoice_outside_the_contract_is_bad_invoice(changed: list[str]) -> None:
    """The rules of the page, by ``verify``: nothing printed on stdout."""
    argv = list(ARGS)
    argv[argv.index(changed[0]) + 1] = changed[1]
    assert run(argv) == (2, "", "bad_invoice\n")


@pytest.mark.usefixtures("stand")
def test_three_years_is_the_longest() -> None:
    """The pair of the refusal above: exactly three years is an invoice."""
    argv = [*ARGS[:6], "--ttl", str(THREE_YEARS_S)]
    code, out, _ = run(argv)
    assert code == 0 and out.startswith(ADDRESS)


# -- not a test server --------------------------------------------------------------


@pytest.mark.usefixtures("stand")
@pytest.mark.parametrize("role", ["prod", "preview", "", "TEST", "test ", "tests"])
def test_any_role_but_test_is_refused(
    role: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VELPAY_SERVER_ROLE", role)
    assert run(ARGS) == (2, "", "not_test_server\n")


@pytest.mark.usefixtures("stand")
def test_no_role_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Twin LACK: the variable absent is not a test server."""
    monkeypatch.delenv("VELPAY_SERVER_ROLE")
    assert run(ARGS) == (2, "", "not_test_server\n")


@pytest.mark.usefixtures("stand")
def test_on_prod_nothing_is_signed_whatever_the_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No input reaches the signature: no arguments at all, or valid ones --
    the same refusal, and the function of the signature never called."""
    monkeypatch.setenv("VELPAY_SERVER_ROLE", "prod")

    def never(payload: str, secret: bytes) -> bytes:
        raise AssertionError("signed on prod")

    monkeypatch.setattr(command, "signature", never)
    assert run([]) == (2, "", "not_test_server\n")
    assert run(ARGS) == (2, "", "not_test_server\n")


@pytest.mark.usefixtures("stand")
def test_settings_refused_name_the_variable_never_its_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VELPAY_INVOICE_KEY", "short-key-value")
    code, out, err = run(ARGS)
    assert (code, out, err) == (2, "", "settings: VELPAY_INVOICE_KEY\n")
    assert "short-key-value" not in err


def test_it_runs_as_a_module() -> None:
    """``python -m app.stand_invoice``, as the owner runs it in the container:
    the address on a test server, the refusal elsewhere."""
    base = {"PATH": os.environ["PATH"], **TEST_ENV}
    cmd = [sys.executable, "-m", "app.stand_invoice", *ARGS]
    done = subprocess.run(
        cmd, cwd=BACKEND, env=base, capture_output=True, text=True, check=False
    )
    assert (done.returncode, done.stderr) == (0, "")
    assert done.stdout.startswith(ADDRESS) and done.stdout.count("\n") == 1
    prod = {**base, "VELPAY_SERVER_ROLE": "prod"}
    done = subprocess.run(
        cmd, cwd=BACKEND, env=prod, capture_output=True, text=True, check=False
    )
    assert (done.returncode, done.stdout, done.stderr) == (2, "", "not_test_server\n")
