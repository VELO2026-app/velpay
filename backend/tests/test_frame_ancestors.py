"""The extra origins the payment page may be framed in (DM-404).

A product open in a frame of a platform's is one frame more above the page, and
a browser checks ``frame-ancestors`` against each of them. The platform's
origin is the instance's data, ``VELPAY_FRAME_ANCESTORS``: in the policy of
every document of the page, in nothing else -- the signals go to the product's
frontend alone. A value of a wrong form is taken in no part, and said loudly.

Three documents: the payment page and the document of an agent's embedded form
(the app of ``tests.test_embedded``), the measurement page (``test_stand_page``).
"""

import json
import logging
import re
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.frame_ancestors import FrameAncestors, read
from tests.conftest import TEST_ENV, client_for
from tests.test_embedded import Metas, document, make_app
from tests.test_stand_page import Agent, app_of

FRONT = "https://instance.test"
PLATFORM = "https://web.telegram.org"
OTHER = "https://app.platform.example"
FOREIGN = "https://foreign.example"
WARNING = (
    "The extra origins the payment page may be framed in are not of their form,"
    " so the page opens in the product's own frame alone. Fix the value of"
    " VELPAY_FRAME_ANCESTORS in the passport."
)
Opened = Callable[[str | None], TestClient]


@pytest.fixture
def opened(
    tmp_path: Path, migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Opened]:
    """The page's app over the parameter's text; ``None`` -- no variable."""
    running: list[Iterator[TestClient]] = []

    def start(text: str | None) -> TestClient:
        if text is None:
            monkeypatch.delitem(TEST_ENV, "VELPAY_FRAME_ANCESTORS")
        else:
            monkeypatch.setitem(TEST_ENV, "VELPAY_FRAME_ANCESTORS", text)
        root = tmp_path / f"set-{len(running)}"
        running.append(client_for(make_app(root, migrated_db, document())))
        return next(running[-1])

    yield start
    for one in running:
        assert next(one, None) is None


def framed_by(client: TestClient, path: str) -> list[str]:
    """The sources of ``frame-ancestors`` of a document, as a browser reads
    them."""
    response = client.get(path)
    assert response.status_code == 200
    held = str(response.headers["content-security-policy"]).split("; ")
    [found] = [part for part in held if part.startswith("frame-ancestors ")]
    return found.split(" ")[1:]


# -- the value, each row of the gate's grid ------------------------------------------

LONG = "https://" + ".".join(["a" * 63] * 3 + ["b" * 61])
"""A host of 253 characters: the longest name of DNS."""

TAKEN = {
    "absent": (None, []),
    "empty": ("", []),
    "none": ("[]", []),
    "one": (f'["{PLATFORM}"]', [PLATFORM]),
    "several": (f'["{PLATFORM}", "{OTHER}"]', [PLATFORM, OTHER]),
    "twice": (f'["{PLATFORM}", "{OTHER}", "{PLATFORM}"]', [PLATFORM, OTHER]),
    "the frontend itself": (f'["{FRONT}", "{PLATFORM}"]', [PLATFORM]),
}


@pytest.mark.parametrize(("text", "extra"), TAKEN.values(), ids=TAKEN)
def test_every_document_is_framed_by_the_frontend_and_the_origins_taken(
    opened: Opened,
    text: str | None,
    extra: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The document of a channel with no form of its own too. No alarm."""
    client = opened(text)
    for path in ("/", "/v1/page/embedded/card", "/v1/page/embedded/none"):
        assert framed_by(client, path) == [FRONT, *extra]
    body = client.get("/health").json()
    assert "warnings" not in body
    assert body["details"]["ancestors"]["malformed"] is False
    assert "ancestors.malformed" not in [
        getattr(r, "event", "") for r in caplog.records
    ]


MARK = "zq-mark"
"""In every wrong value below: in no line of the log, nowhere in ``/health``."""
ENTRY = "1: not https:// and a host name alone"
WRONG = {
    "a path": (f'["https://{MARK}.example/k"]', ENTRY),
    "a slash at the end": (f'["https://{MARK}.example/"]', ENTRY),
    "http": (f'["http://{MARK}.example"]', ENTRY),
    "no scheme": (f'["{MARK}.example"]', ENTRY),
    "any": ('["*"]', ENTRY),
    "any host": ('["https://*"]', ENTRY),
    "any subdomain": (f'["https://*.{MARK}.example"]', ENTRY),
    "a port": (f'["https://{MARK}.example:8443"]', ENTRY),
    "its own port": (f'["https://{MARK}.example:443"]', ENTRY),
    "an address": ('["https://127.0.0.1"]', ENTRY),
    "an address of IPv6": ('["https://[::1]"]', ENTRY),
    "one label": (f'["https://{MARK}"]', ENTRY),
    "a dot at the end": (f'["https://{MARK}.example."]', ENTRY),
    "a label of 64": (f'["https://{"a" * 64}.{MARK}.example"]', ENTRY),
    "a name of 254": (f'["{LONG}b"]', ENTRY),
    "upper case": (f'["https://{MARK.upper()}.example"]', ENTRY),
    "credentials": (f'["https://{MARK}@host.example"]', ENTRY),
    "one directive more": (f'["https://{MARK}.example; script-src *"]', ENTRY),
    "two in one": (f'["https://{MARK}.example https://b.example"]', ENTRY),
    "a line more": (f'["https://{MARK}.example\\n"]', ENTRY),
    "an empty entry": ('[""]', ENTRY),
    "right beside wrong": (f'["{PLATFORM}", "http://{MARK}.example"]', f"2{ENTRY[1:]}"),
    "wrong beside right": (f'["http://{MARK}.example", "{PLATFORM}"]', ENTRY),
    "not a string": (f'["{PLATFORM}", 7]', "2: not a string"),
    "not JSON": (f"https://{MARK}.example", "(the list): not JSON"),
    "too deep": ("[" * 100_000, "(the list): not JSON"),
    "one string": (f'"https://{MARK}.example"', "(the list): not a list"),
    "an object": (f'{{"https://{MARK}.example": 1}}', "(the list): not a list"),
    "eleven": (
        json.dumps([f"https://{MARK}{n}.example" for n in range(11)]),
        "(the list): more than 10 entries",
    ),
}


@pytest.mark.parametrize(("text", "problem"), WRONG.values(), ids=WRONG)
def test_a_value_of_a_wrong_form_is_taken_in_no_part(text: str, problem: str) -> None:
    assert read(text) == FrameAncestors(origins=(), problems=(problem,))


def test_each_wrong_entry_is_named_by_its_number() -> None:
    assert read(f'["*", "{PLATFORM}", 7]').problems == (ENTRY, "3: not a string")


def test_ten_origins_and_the_longest_name_are_of_the_form() -> None:
    """The pairs of "eleven" and "a name of 254"."""
    ten = [f"https://p{n}.example" for n in range(10)]
    assert read(json.dumps(ten)).origins == tuple(ten)
    assert len(LONG) == len("https://") + 253
    assert read(f'["{LONG}"]').origins == (LONG,)
    assert read('["https://xn--e1afmkfd.xn--p1ai"]').malformed is False


@pytest.mark.parametrize("name", ["a path", "any", "right beside wrong", "not JSON"])
def test_a_wrong_value_is_an_alarm_and_the_page_as_it_was(
    opened: Opened, name: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The start goes on; the policies are those of no extra origin; the line
    of the log, ``details`` and the warning say it, the value nowhere."""
    text, problem = WRONG[name]
    client = opened(text)
    for path in ("/", "/v1/page/embedded/card"):
        assert framed_by(client, path) == [FRONT]
    body = client.get("/health").json()
    assert body["warnings"] == [WARNING]
    assert body["details"]["ancestors"] == {"malformed": True, "origins": []}
    assert (body["status"], client.get("/ready").status_code) == ("ok", 200)
    [line] = [
        r for r in caplog.records if getattr(r, "event", "") == "ancestors.malformed"
    ]
    assert line.levelno == logging.ERROR
    assert line.ctx == {"problems": [problem]}  # type: ignore[attr-defined]
    said = json.dumps(body) + "".join(f"{vars(r)}" for r in caplog.records)
    assert MARK not in said


def test_the_origins_taken_are_named_in_the_details_each_once(opened: Opened) -> None:
    body = opened(TAKEN["twice"][0]).get("/health").json()
    assert body["details"]["ancestors"] == {
        "malformed": False,
        "origins": [PLATFORM, OTHER],
    }


# -- the chain of the frames ---------------------------------------------------------

CHAINS = {
    "the frontend": ([FRONT], True),
    "the platform, the frontend": ([PLATFORM, FRONT], True),
    "a foreign one, the frontend": ([FOREIGN, FRONT], False),
    "the platform, a foreign one": ([PLATFORM, FOREIGN], False),
    "the platform alone": ([PLATFORM], True),
}


@pytest.mark.parametrize(("chain", "opens"), CHAINS.values(), ids=CHAINS)
def test_a_page_opens_when_every_frame_above_it_is_allowed(
    opened: Opened, chain: list[str], opens: bool
) -> None:
    """The rule of the browser (CSP 3, ``frame-ancestors``): every ancestor
    matches a source. The sources here are origins alone, so a match is
    equality."""
    client = opened(f'["{PLATFORM}"]')
    for path in ("/", "/v1/page/embedded/card"):
        allowed = framed_by(client, path)
        assert all(ancestor in allowed for ancestor in chain) is opens


# -- the signals ---------------------------------------------------------------------


def test_the_signals_go_to_the_frontend_alone(opened: Opened) -> None:
    """``page.js`` signals to the origin of its ``meta`` and no other
    (``tests/js/framed.test.mjs``): the extra one is in no document."""
    client = opened(f'["{PLATFORM}"]')
    body = client.get("/").text
    assert Metas(body).found["velpay-product-origin"] == FRONT
    for text in (body, client.get("/v1/page/embedded/card").text):
        assert "telegram" not in text


# -- the measurement page ------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "ancestors"),
    [
        ("[]", FRONT),
        (f'["{PLATFORM}", "{OTHER}"]', f"{FRONT} {PLATFORM} {OTHER}"),
        (f'["{PLATFORM}/"]', FRONT),
    ],
    ids=["none", "two", "wrong"],
)
def test_the_measurement_page_is_framed_as_the_payment_page(
    tmp_path: Path,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    ancestors: str,
) -> None:
    monkeypatch.setitem(TEST_ENV, "VELPAY_FRAME_ANCESTORS", text)
    for client in client_for(app_of(tmp_path / "set", migrated_db, Agent())):
        measured = client.get("/")
        assert re.search(r'name="stand-run"', measured.text) is not None
        for response in (measured, client.get("/?usual")):
            held = response.headers["content-security-policy"].split("; ")
            assert f"frame-ancestors {ancestors}" in held
