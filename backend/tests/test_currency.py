"""ISO 4217 in velpay (DM-257): the table of money currencies, and a profile
whose currency is no money -- refused at the start and by the command of
``accepts`` alike."""

import subprocess
import sys
from pathlib import Path

import pytest

from app.configuration.loader import ConfigError
from app.iso4217 import MINOR_UNITS, PUBLISHED, is_money, minor_units
from app.main import create_app
from tests.conftest import BACKEND, TEST_ENV, make_settings
from tests.fakes import profile, write_set


@pytest.mark.parametrize(("code", "digits"), [("UAH", 2), ("JPY", 0), ("KWD", 3)])
def test_the_minor_units_of_iso_4217(code: str, digits: int) -> None:
    assert minor_units(code) == digits
    assert is_money(code)


@pytest.mark.parametrize("code", ["XTS", "XXX", "XAU", "XDR", "ABC", "uah", ""])
def test_a_code_with_no_minor_unit_or_off_the_list_is_no_money(code: str) -> None:
    assert minor_units(code) is None
    assert not is_money(code)


def test_the_table_is_the_edition_it_names() -> None:
    """List One published 2026-09-17: 165 money currencies (178 codes, 13 of
    them with no minor unit)."""
    assert PUBLISHED == "2026-09-17"
    assert len(MINOR_UNITS) == 165


@pytest.mark.parametrize("currency", ["XTS", "ABC"])
def test_a_profile_in_no_money_currency_stops_the_start(
    tmp_path: Path, test_url: str, currency: str
) -> None:
    write_set(tmp_path, profiles={"p1": profile(currency=currency)})
    settings = make_settings({**TEST_ENV, "VELPAY_CONFIG_DIR": str(tmp_path)})
    with pytest.raises(ConfigError) as caught:
        create_app(settings, test_url)
    assert caught.value.problems == [
        f"profiles/p1.yaml: currency: Value error, {currency} is no money"
        " currency of ISO 4217"
    ]


@pytest.mark.parametrize("currency", ["XTS", "ABC"])
def test_a_profile_in_no_money_currency_fails_the_command(
    tmp_path: Path, currency: str
) -> None:
    write_set(tmp_path, profiles={"p1": profile(currency=currency)})
    done = subprocess.run(
        [sys.executable, "-m", "app.validate", "velpay-config", str(tmp_path)],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 1
    assert f"{currency} is no money currency of ISO 4217" in done.stderr


def test_a_profile_in_a_money_currency_passes_both(tmp_path: Path) -> None:
    """The pair: UAH (2 decimals), JPY (0) and KWD (3) are taken."""
    write_set(
        tmp_path,
        profiles={
            code.lower(): profile(currency=code) for code in ("UAH", "JPY", "KWD")
        },
    )
    done = subprocess.run(
        [sys.executable, "-m", "app.validate", "velpay-config", str(tmp_path)],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert "3 profiles (jpy, kwd, uah): the form is right" in done.stdout
