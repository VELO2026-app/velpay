"""The page is never blank (DM-277): the neutral text of a failure is in the
page itself, set in by the server at the start from the one place it lives
(``NEUTRAL["failure"]`` of ``app.brand``).

What page.js does with it is run in ``tests/js/page.test.mjs``. Here: the
text the server serves, the start refused without its mark, and the rule of
page.css that shows it when page.js never ran -- the last checked as text
only: no browser runs here.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.page_view as page_view
from app.brand import NEUTRAL
from tests.conftest import client_for
from tests.test_invoice_page import CHANNELS, make_app

STATIC = Path(page_view.__file__).parent / "page_static"


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


def test_the_page_holds_the_neutral_text_of_a_failure(
    client: TestClient,
) -> None:
    body = client.get("/").text
    expected = (
        '<p id="fallback" role="alert">'
        "Something went wrong. Please try again later.</p>"
    )
    assert body.count(expected) == 1
    assert NEUTRAL["failure"] == "Something went wrong. Please try again later."
    assert "__VELPAY_FAILURE__" not in body


def test_an_index_without_the_mark_stops_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("index.html", "page.css", "logic.js", "page.js"):
        (tmp_path / name).write_bytes((STATIC / name).read_bytes())
    index = tmp_path / "index.html"
    index.write_text(
        index.read_text(encoding="utf-8").replace("__VELPAY_FAILURE__", ""),
        encoding="utf-8",
    )
    monkeypatch.setattr(page_view, "STATIC", tmp_path)
    with pytest.raises(RuntimeError, match="__VELPAY_FAILURE__ not once"):
        page_view.read_page()


def test_page_css_shows_the_text_after_a_delay_and_at_once_on_now() -> None:
    css = (STATIC / "page.css").read_text(encoding="utf-8")
    assert (
        "  visibility: hidden;\n  animation: velpay-fallback 0s 4s forwards;\n" in css
    )
    assert "#fallback.now { visibility: visible; animation: none; }" in css
    assert "@keyframes velpay-fallback { to { visibility: visible; } }" in css
