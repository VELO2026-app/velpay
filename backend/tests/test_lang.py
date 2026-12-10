"""One form of a language tag (DM-278): ``LANG`` and ``LANG_MAX`` of
``app.invoices``, the invoice's ``lang`` (contract 2.2: BCP 47).

Before, three patterns: the invoice took subtags of 1 to 8 characters, any
number of them, up to 35 in all; the texts of the page (``app.page_view``)
and ``logic.js`` took subtags of 2 to 8, at most four, of any length -- a tag
the invoice took could choose the neutral texts. Now the texts import the
invoice's form, and ``logic.js`` holds the same pattern and length, written
out: compared here as text. ``brand.TAG`` -- the name of a file of the
Brand's texts (contract 8.1, lower case) -- is another thing and stays.
"""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.invoices import LANG, LANG_MAX
from tests.conftest import BACKEND, client_for
from tests.test_invoice_page import CHANNELS, make_app

LOGIC = BACKEND / "app" / "page_static" / "logic.js"


def test_logic_js_holds_the_same_pattern_and_length() -> None:
    source = LOGIC.read_text(encoding="utf-8")
    pattern = re.search(r"^const TAG = /\^(.*)\$/;$", source, re.MULTILINE)
    longest = re.search(r"^const TAG_MAX = (\d+);$", source, re.MULTILINE)
    assert pattern is not None and longest is not None
    assert pattern.group(1) == LANG.pattern
    assert int(longest.group(1)) == LANG_MAX


def test_the_form_is_the_invoice_s() -> None:
    assert LANG.pattern == r"[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*"
    assert LANG_MAX == 35


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


LONGEST = "uk-" + "a" * 8 + "-b" * 12
"""35 characters: the longest tag."""


@pytest.mark.parametrize(
    ("tag", "lang"),
    [
        ("uk-a-bcd", "uk"),  # a singleton: before, the neutral texts
        ("uk-UA-x-a-b-c", "uk"),  # more than four subtags: before, neutral
        ("uk-U", "uk"),  # a subtag of one character: before, neutral
        (LONGEST, "uk"),
        (LONGEST + "-c", "en"),  # 37: longer than the invoice takes
        ("uk", "uk"),
        ("<x>", "en"),
    ],
)
def test_the_texts_take_the_invoice_s_form(
    client: TestClient, tag: str, lang: str
) -> None:
    assert len(LONGEST) == 35
    found = client.get("/v1/page/texts", params={"lang": tag}).json()
    assert found["lang"] == lang
