"""The Brand is read tolerantly at the start; the check of the package stays
strict (DM-292, DM-291; contract for products 8.1, 8.3, v0.16).

A Brand is data, changed many times; the machine no longer stops a rollout
for it, so velpay must not either. ``app.brand.read`` gives what it takes
and every difference from the form; the start takes it and logs each
difference (``brand.problem``); ``python -m app.validate payments``
(``accepts``) still refuses with every one of them.

Each case is paired with the full set of the tests (tests/fixtures/payments:
``uk`` and ``pt-br``, each text prefixed by its tag) -- the same reading
with nothing taken out says nothing. The expected texts are written out as
the page and the agent get them.
"""

import json
import logging
import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.brand import KEYS, NEUTRAL, NEUTRAL_BRAND, NEUTRAL_SKIN, read
from app.validate import main
from primer_report import JsonFormatter
from tests.conftest import BRAND_SET, TEST_ENV, client_for
from tests.fakes import script
from tests.test_invoice_page import token
from tests.test_page_view import brand_app, texts
from tests.test_payment_page import ACTION, pay

UK = json.loads((BRAND_SET / "texts" / "uk.json").read_text())


def brand_copy(tmp_path: Path, name: str = "payments") -> Path:
    """A copy of the full set of the tests, to take a part out of."""
    copy = tmp_path / name
    shutil.copytree(BRAND_SET, copy)
    return copy


def write_uk(payments: Path, texts_of_uk: dict[str, object]) -> None:
    (payments / "texts" / "uk.json").write_text(json.dumps(texts_of_uk))


@pytest.fixture
def payments(tmp_path: Path) -> Path:
    return brand_copy(tmp_path)


# -- the reading ---------------------------------------------------------------------


def test_a_full_set_has_no_problem(payments: Path) -> None:
    """X is there: the set of the tests, read -- its texts, its skin, its
    logo, no problem."""
    brand, problems = read(payments)
    assert problems == []
    assert brand.texts["uk"]["code.too_many_attempts"] == (
        "[uk] Too many payments are open. Please try again later."
    )
    assert brand.skin != NEUTRAL_SKIN
    assert brand.logo is not None
    assert brand.gaps == {"pt-br": frozenset(), "uk": frozenset()}


def test_a_missing_key_shows_its_name(payments: Path) -> None:
    write_uk(payments, {k: v for k, v in UK.items() if k != "code.too_many_attempts"})
    brand, problems = read(payments)
    assert brand.texts["uk"]["code.too_many_attempts"] == "{code.too_many_attempts}"
    assert brand.texts["uk"]["title"] == "[uk] Payment"
    assert set(brand.texts["uk"]) == KEYS
    assert problems == ["texts/uk.json: keys missing: ['code.too_many_attempts']"]


def test_an_extra_key_is_skipped_and_logged(payments: Path) -> None:
    write_uk(payments, {**UK, "planted": "x"})
    brand, problems = read(payments)
    assert "planted" not in brand.texts["uk"]
    assert brand.texts["uk"] == {key: UK[key] for key in KEYS}
    assert problems == ["texts/uk.json: keys not of the set: ['planted']"]


@pytest.mark.parametrize(
    ("value", "problem"),
    [
        (7, "title is not a string"),
        ("", "title is not 1-200 characters"),
        ("x" * 201, "title is not 1-200 characters"),
        ("a\u0007b", "title holds a control character"),
        ("a\ud800b", "title holds a lone surrogate"),
    ],
)
def test_a_value_of_a_wrong_form_shows_its_name(
    payments: Path, value: object, problem: str
) -> None:
    write_uk(payments, {**UK, "title": value})
    brand, problems = read(payments)
    assert brand.texts["uk"]["title"] == "{title}"
    assert brand.texts["uk"]["pay"] == "[uk] Pay"
    assert problems == [f"texts/uk.json: {problem}"]


@pytest.mark.parametrize(
    ("name", "body"),
    [("uk.json", "not json"), ("uk.json", "[1]"), ("UK.json", json.dumps(UK))],
)
def test_a_language_not_read_falls_back_to_neutral(
    payments: Path, name: str, body: str
) -> None:
    (payments / "texts" / "uk.json").unlink()
    (payments / "texts" / name).write_text(body)
    brand, problems = read(payments)
    assert sorted(brand.texts) == ["pt-br"]
    assert brand.choose("uk") == ("en", NEUTRAL)
    assert len(problems) == 1


def test_an_extra_file_is_skipped(payments: Path) -> None:
    (payments / "planted.txt").write_text("x")
    (payments / "linked.json").symlink_to(payments / "skin.json")
    brand, problems = read(payments)
    assert sorted(brand.texts) == ["pt-br", "uk"]
    assert problems == [
        "linked.json: a symlink",
        "planted.txt: not a part of payments/",
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"primary": "blue"},
        {"font": "Comic Sans"},
        {"text": "#fefefe"},  # contrast on #ffffff below 4.5
    ],
)
def test_a_skin_of_a_wrong_form_is_neutral_whole(
    payments: Path, change: dict[str, str]
) -> None:
    """One field wrong -- the whole skin neutral: the right colours of the
    Brand are not mixed with the neutral ones."""
    skin = json.loads((payments / "skin.json").read_text())
    (payments / "skin.json").write_text(json.dumps({**skin, **change}))
    brand, problems = read(payments)
    assert brand.skin == NEUTRAL_SKIN
    assert len(problems) == 1
    assert problems[0].startswith("skin.json: ")


@pytest.mark.parametrize(
    "logo",
    [
        b'<svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><use href="https://x/"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg">' + b" " * 65536 + b"</svg>",
    ],
)
def test_a_logo_of_a_wrong_form_is_none(payments: Path, logo: bytes) -> None:
    (payments / "logo.svg").write_bytes(logo)
    brand, problems = read(payments)
    assert brand.logo is None
    assert brand.skin != NEUTRAL_SKIN
    assert problems and all(p.startswith("logo.svg: ") for p in problems)


def test_a_payments_dir_not_there_is_neutral(tmp_path: Path) -> None:
    brand, problems = read(tmp_path / "none")
    assert brand.texts == {}
    assert brand.skin == NEUTRAL_SKIN
    assert brand.logo is None
    assert problems == [f"{tmp_path / 'none'}: not a directory"]


# -- what cannot be read (DM-412) ----------------------------------------------------


def broken(
    monkeypatch: pytest.MonkeyPatch, method: str, name: str, after: int = 0
) -> None:
    """``Path.<method>`` of the path named ``name`` fails, once called
    ``after`` times: the tests run as root, whom no permission stops."""
    whole = getattr(Path, method)
    calls = 0

    def failing(self: Path, *args: object, **kwargs: object) -> object:
        nonlocal calls
        if self.name == name:
            calls += 1
            if calls > after:
                raise PermissionError(13, "Permission denied", str(self))
        return whole(self, *args, **kwargs)

    monkeypatch.setattr(Path, method, failing)


@pytest.mark.parametrize("method", ["read_bytes", "is_symlink", "is_file"])
def test_a_language_that_cannot_be_read_is_not_there(
    payments: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    """The other language, the skin and the logo are taken."""
    broken(monkeypatch, method, "uk.json")
    brand, problems = read(payments)
    assert problems == ["texts/uk.json: cannot be read (PermissionError)"]
    assert sorted(brand.texts) == ["pt-br"]
    assert brand.choose("uk") == ("en", NEUTRAL)
    assert brand.skin != NEUTRAL_SKIN
    assert brand.logo is not None


@pytest.mark.parametrize("method", ["read_bytes", "is_symlink", "is_file"])
@pytest.mark.parametrize("name", ["skin.json", "logo.svg"])
def test_a_skin_or_a_logo_that_cannot_be_read_is_none(
    payments: Path, monkeypatch: pytest.MonkeyPatch, method: str, name: str
) -> None:
    broken(monkeypatch, method, name)
    brand, problems = read(payments)
    assert problems == [f"{name}: cannot be read (PermissionError)"]
    assert (brand.skin == NEUTRAL_SKIN) is (name == "skin.json")
    assert (brand.logo is None) is (name == "logo.svg")
    assert sorted(brand.texts) == ["pt-br", "uk"]


@pytest.mark.parametrize("method", ["iterdir", "is_dir"])
def test_the_texts_that_cannot_be_read_are_none(
    payments: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    broken(monkeypatch, method, "texts")
    brand, problems = read(payments)
    assert problems == ["texts: cannot be read (PermissionError)"]
    assert brand.texts == {}
    assert brand.skin != NEUTRAL_SKIN
    assert brand.logo is not None


@pytest.mark.parametrize("method", ["iterdir", "is_dir", "is_symlink"])
def test_payments_that_cannot_be_read_are_the_neutral_brand(
    payments: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    broken(monkeypatch, method, "payments")
    brand, problems = read(payments)
    assert brand == NEUTRAL_BRAND
    assert problems == [f"{payments}: cannot be read (PermissionError)"]


NOT_UTF8 = os.fsdecode(b"pl\xffnted.json")


@pytest.mark.parametrize("where", ["", "texts"])
def test_a_name_not_of_utf8_is_said_escaped(payments: Path, where: str) -> None:
    """The line of the log is in UTF-8: with the name as the system gives it,
    the line would not be written at all."""
    (payments / where / NOT_UTF8).write_text("{}")
    _, [problem] = read(payments)
    problem.encode("utf-8")
    assert "pl\\udcffnted.json: " in problem


# -- the start, the page and the agent -----------------------------------------------


@pytest.fixture
def gapped(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    """The app over the set of the tests with ``uk`` missing two keys --
    ``code.too_many_attempts`` and ``item_name`` -- and holding one extra."""
    payments = brand_copy(tmp_path)
    skip = {"code.too_many_attempts", "item_name"}
    write_uk(payments, {**{k: v for k, v in UK.items() if k not in skip}, "x": "y"})
    yield from client_for(brand_app(tmp_path / "set", migrated_db, str(payments)))


@pytest.fixture
def full(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(
        brand_app(tmp_path / "set-full", migrated_db, str(brand_copy(tmp_path, "full")))
    )


def test_the_start_logs_every_problem_and_starts(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    payments = brand_copy(tmp_path)
    write_uk(payments, {**{k: v for k, v in UK.items() if k != "pay"}, "x": "y"})
    caplog.set_level(logging.WARNING)
    for each in client_for(brand_app(tmp_path / "set", migrated_db, str(payments))):
        assert each.get("/health").status_code == 200
    found = [
        (r.levelname, r.ctx)  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", None) == "brand.problem"
    ]
    assert found == [
        ("WARNING", {"problem": "texts/uk.json: keys not of the set: ['x']"}),
        ("WARNING", {"problem": "texts/uk.json: keys missing: ['pay']"}),
    ]


def test_the_start_goes_on_whatever_cannot_be_read_or_said(
    tmp_path: Path,
    migrated_db: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The page, the log and the agent with a file nobody can read, a name not
    of UTF-8 and a surrogate in two texts: the page's answer is written, the
    agent gets the neutral name, each problem is a line that can be written."""
    monkeypatch.setenv("PRIMER_RELEASE", TEST_ENV["PRIMER_RELEASE"])
    payments = brand_copy(tmp_path)
    (payments / NOT_UTF8).write_text("x")
    write = {**UK, "title": "a\ud800", "item_name": "b\udfff"}
    (payments / "texts" / "uk.json").write_text(json.dumps(write))
    broken(monkeypatch, "read_bytes", "logo.svg")
    caplog.set_level(logging.WARNING)
    for each in client_for(brand_app(tmp_path / "set", migrated_db, str(payments))):
        assert each.get("/health").json()["details"]["brand"]["problems"] == 4
        shown = texts(each, "?lang=uk")["texts"]
        script("c1").expect("create_payment", returns=ACTION)
        assert pay(each, token(lang="uk"))[0] == 200
    assert isinstance(shown, dict)
    assert (shown["title"], shown["pay"]) == ("{title}", "[uk] Pay")
    ((_, request),) = script("c1").taken
    assert request.item_name == "Balance top-up"  # type: ignore[attr-defined]
    formatter = JsonFormatter("velpay")
    found = [r for r in caplog.records if getattr(r, "event", "") == "brand.problem"]
    for record in found:
        formatter.format(record).encode("utf-8")
    assert [(r.levelname, r.ctx["problem"]) for r in found] == [  # type: ignore[attr-defined]
        ("WARNING", "logo.svg: cannot be read (PermissionError)"),
        ("WARNING", "pl\\udcffnted.json: not a part of payments/"),
        ("WARNING", "texts/uk.json: item_name holds a lone surrogate"),
        ("WARNING", "texts/uk.json: title holds a lone surrogate"),
    ]


def test_health_counts_the_problems(gapped: TestClient, full: TestClient) -> None:
    assert gapped.get("/health").json()["details"]["brand"]["problems"] == 2
    assert full.get("/health").json()["details"]["brand"]["problems"] == 0


def test_the_page_gets_the_key_s_name(gapped: TestClient, full: TestClient) -> None:
    """Contract 8.3: the page shows the name of a key missing -- the set it
    gets is whole, the extra key is not in it."""
    got = texts(gapped, "?lang=uk")["texts"]
    assert isinstance(got, dict)
    assert got["code.too_many_attempts"] == "{code.too_many_attempts}"
    assert got["item_name"] == "{item_name}"
    assert "x" not in got
    assert set(got) == KEYS
    whole = texts(full, "?lang=uk")["texts"]
    assert isinstance(whole, dict)
    assert whole["code.too_many_attempts"] == (
        "[uk] Too many payments are open. Please try again later."
    )


LANGS = pytest.mark.parametrize("lang", ["uk", "uk-UA"])
"""The invoice's ``lang``: the exact tag of the Brand's language, and a tag
whose primary subtag is it (contract 8.2) -- the gap is the chosen
language's, never looked up by the invoice's tag (DM-292, the dispatcher's
mutation at the acceptance)."""


@LANGS
def test_the_agent_gets_the_neutral_item_name_for_a_gap(
    gapped: TestClient, lang: str
) -> None:
    """The owner's decision (contract 8.3): ``item_name`` goes to the agent
    in the signed Purchase -- a gap gives the neutral English there, never
    ``{item_name}``; ``uk-UA`` is paid in ``uk``, and its gap is ``uk``'s."""
    script("c1").expect("create_payment", returns=ACTION)
    code, _ = pay(gapped, token(lang=lang))
    assert code == 200
    ((call, request),) = script("c1").taken
    assert call == "create_payment"
    assert request.item_name == "Balance top-up"  # type: ignore[attr-defined]
    assert request.lang == lang  # type: ignore[attr-defined]


@LANGS
def test_the_agent_gets_the_brand_s_item_name_of_a_full_set(
    full: TestClient, lang: str
) -> None:
    script("c1").expect("create_payment", returns=ACTION)
    code, _ = pay(full, token(lang=lang))
    assert code == 200
    ((_, request),) = script("c1").taken
    assert request.item_name == "[uk] Balance top-up"  # type: ignore[attr-defined]
    assert request.lang == lang  # type: ignore[attr-defined]


# -- the check of the package --------------------------------------------------------


def test_accepts_stays_strict(
    payments: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The same reading, strict: every difference the start only logs is a
    refusal of ``python -m app.validate payments``, with its list; the full
    set passes."""
    assert main(["payments", str(payments)]) == 0
    write_uk(payments, {**{k: v for k, v in UK.items() if k != "pay"}, "x": "y"})
    capsys.readouterr()
    assert main(["payments", str(payments)]) == 1
    assert capsys.readouterr().err.splitlines() == [
        "payments: texts/uk.json: keys not of the set: ['x']",
        "payments: texts/uk.json: keys missing: ['pay']",
    ]
