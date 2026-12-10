"""The Brand of the page (DM-261, ``app.brand``) and the command of
``accepts.texts`` (``python -m app.validate payments``): the neutral set, the
language, the contrast, the parts of ``payments/`` and the selftest.

Every planted defect of the format is the selftest's (``PAYMENTS_DEFECTS``
of app/validate.py, run here and in CI); these tests hold what the selftest
does not: the neutral set itself, the choice of the language, the numbers of
the contrast, the forms that pass.

Changed by DM-278: ``SECTION_6`` is the section of the contract v0.14 --
``too_many_attempts`` after ``already_paid``; the fixtures of the Brand have
its text. Changed by DM-281: of v0.15 -- ``attempt_open`` after it.
"""

import json
import shutil
from pathlib import Path

import pytest

from app.brand import (
    CODES,
    KEYS,
    KINDS,
    MIN_CONTRAST,
    NEUTRAL,
    NEUTRAL_BRAND,
    NEUTRAL_SKIN,
    PAIRS,
    Brand,
    BrandError,
    contrast,
    load,
)
from app.invoices import RefusalError
from app.settle import CODES as SETTLE_CODES
from app.validate import main
from tests.conftest import BRAND_SET, CONFIG_SET

SECTION_6 = [
    "bad_signature",
    "expired",
    "already_paid",
    "too_many_attempts",
    "attempt_open",
    "bad_invoice",
    "key_conflict",
    "bad_currency",
    "no_method",
    "declined",
    "cancelled",
    "attempt_expired",
    "agent_unavailable",
]


def test_the_neutral_set_is_the_full_set_of_contract_8() -> None:
    """The keys, written out: contract for products 8.1."""
    assert sorted(KEYS) == sorted(
        [
            "title",
            "item_name",
            "choose",
            "total",
            "fee",
            "pay",
            "wait",
            "close",
            "failure",
            "kind.card",
            "kind.apple_pay",
            "kind.google_pay",
            "kind.qr",
            *(f"code.{code}" for code in SECTION_6),
        ]
    )
    assert list(CODES) == SECTION_6
    assert list(KINDS) == ["card", "apple_pay", "google_pay", "qr"]


def test_no_method_says_payments_are_temporarily_unavailable() -> None:
    assert NEUTRAL["code.no_method"] == "Payments are temporarily unavailable."


def test_every_code_velpay_gives_has_its_text() -> None:
    """The codes of an attempt's end and the codes of the page's refusals are
    all of section 6: none is shown without its own text."""
    assert set(SETTLE_CODES.values()) <= set(CODES)
    assert RefusalError("no_method").code in CODES
    assert all(isinstance(NEUTRAL[f"code.{code}"], str) for code in CODES)


def test_every_neutral_text_is_of_the_form_a_brand_s_must_have() -> None:
    for key, value in NEUTRAL.items():
        assert 1 <= len(value) <= 200, key
        assert value.isprintable(), key


@pytest.mark.parametrize(
    ("lang", "tag"),
    [
        ("uk", "uk"),
        ("uk-UA", "uk"),
        ("UK-ua", "uk"),
        ("pt-br", "pt-br"),
        ("pt-BR", "pt-br"),
        ("pt", "en"),
        ("pt-PT", "en"),
        ("en", "en"),
        ("", "en"),
    ],
)
def test_the_language_is_chosen_exact_then_primary_then_neutral(
    lang: str, tag: str
) -> None:
    brand = load(BRAND_SET)
    chosen, texts = brand.choose(lang)
    assert chosen == tag
    assert texts is (NEUTRAL if tag == "en" else brand.texts[tag])


def test_a_brand_s_own_en_is_its_own() -> None:
    """``en`` of a Brand is the Brand's, not the neutral set."""
    own = {key: f"own {value}" for key, value in NEUTRAL.items()}
    assert Brand(texts={"en": own}).choose("en-GB") == ("en", own)


@pytest.mark.parametrize(
    ("first", "second", "ratio"),
    [
        ("#000000", "#ffffff", 21.0),
        ("#ffffff", "#000000", 21.0),
        ("#777777", "#ffffff", 4.48),
        ("#767676", "#ffffff", 4.54),
        ("#123456", "#123456", 1.0),
    ],
)
def test_the_contrast_is_wcag_2(first: str, second: str, ratio: float) -> None:
    """Known values of WCAG 2.x: #767676 on white is the lightest grey of AA."""
    assert round(contrast(first, second), 2) == ratio


@pytest.mark.parametrize(("text", "taken"), [("#777777", False), ("#767676", True)])
def test_the_threshold_is_4_5_not_less(tmp_path: Path, text: str, taken: bool) -> None:
    """#777777 on white is 4.48: below AA, refused; #767676 is 4.54: taken."""
    (tmp_path / "skin.json").write_text(
        json.dumps({**vars(NEUTRAL_SKIN), "text": text})
    )
    if taken:
        assert load(tmp_path).skin.text == text
    else:
        with pytest.raises(BrandError) as caught:
            load(tmp_path)
        assert caught.value.problems == [
            "skin.json: the contrast of text on background is 4.48, below 4.5"
        ]


def test_the_neutral_skin_holds_the_contrast() -> None:
    colors = vars(NEUTRAL_SKIN)
    for front, back in PAIRS:
        assert contrast(colors[front], colors[back]) >= MIN_CONTRAST


def test_the_brand_of_the_tests_has_every_part() -> None:
    brand = load(BRAND_SET)
    assert brand.skin.font == "serif"
    assert brand.skin.primary == "#0b6e4f"
    assert brand.logo == (BRAND_SET / "logo.svg").read_bytes()
    assert sorted(brand.texts) == ["pt-br", "uk"]


def test_colours_are_taken_in_either_case(tmp_path: Path) -> None:
    (tmp_path / "skin.json").write_text(
        '{"primary": "#0B6E4F", "background": "#FDFDF8", "text": "#202020",'
        ' "error": "#A00000", "font": "monospace"}'
    )
    assert load(tmp_path).skin.primary == "#0b6e4f"


def test_every_part_is_optional(tmp_path: Path) -> None:
    """Twin EMPTY: a directory of no part is the neutral Brand -- the form
    allows it; the machine never brings one (git keeps no empty directory)."""
    assert load(tmp_path) == NEUTRAL_BRAND


@pytest.mark.parametrize("part", ["skin.json", "logo.svg", "texts"])
def test_one_part_alone_is_taken(tmp_path: Path, part: str) -> None:
    source = BRAND_SET / part
    if source.is_dir():
        shutil.copytree(source, tmp_path / part)
    else:
        shutil.copy(source, tmp_path / part)
    brand = load(tmp_path)
    assert (brand.skin != NEUTRAL_SKIN) == (part == "skin.json")
    assert (brand.logo is not None) == (part == "logo.svg")
    assert bool(brand.texts) == (part == "texts")


def test_a_path_that_is_no_directory_is_refused(tmp_path: Path) -> None:
    (tmp_path / "file").write_text("x")
    for path in (tmp_path / "none", tmp_path / "file"):
        with pytest.raises(BrandError):
            load(path)


def test_every_problem_is_said_at_once(tmp_path: Path) -> None:
    (tmp_path / "planted.txt").write_text("x")
    (tmp_path / "skin.json").write_text('{"primary": "x"}')
    (tmp_path / "texts").mkdir()
    (tmp_path / "texts" / "EN.json").write_text("{}")
    with pytest.raises(BrandError) as caught:
        load(tmp_path)
    assert len(caught.value.problems) == 3


def test_a_logo_with_inner_references_is_taken(tmp_path: Path) -> None:
    """``#...`` everywhere it may be: ``href``, ``xlink:href``, ``url(#...)``
    in an attribute and in a style."""
    (tmp_path / "logo.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"'
        ' xmlns:xlink="http://www.w3.org/1999/xlink">'
        "<style>.a{fill:url( '#g' )}</style>"
        '<defs><linearGradient id="g"/><rect id="r"/></defs>'
        '<use href="#r" fill="url(#g)"/><use xlink:href="#r" class="a"/></svg>'
    )
    assert load(tmp_path).logo is not None


def test_a_logo_of_64_kib_is_taken(tmp_path: Path) -> None:
    head = '<svg xmlns="http://www.w3.org/2000/svg"><!--'
    tail = "--></svg>"
    body = head + "x" * (64 * 1024 - len(head) - len(tail)) + tail
    (tmp_path / "logo.svg").write_text(body)
    assert len(body.encode()) == 64 * 1024
    assert load(tmp_path).logo is not None


def test_a_text_of_200_characters_is_taken(tmp_path: Path) -> None:
    (tmp_path / "texts").mkdir()
    document = {key: "я" * 200 for key in KEYS}
    (tmp_path / "texts" / "uk.json").write_text(json.dumps(document))
    assert load(tmp_path).texts["uk"]["close"] == "я" * 200


# -- the command -------------------------------------------------------------


def test_the_command_takes_the_brand_of_the_tests(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["payments", str(BRAND_SET)]) == 0
    assert capsys.readouterr().out == (
        "payments: skin its own, a logo, languages: pt-br, uk: the form is right\n"
    )


def test_the_command_refuses_with_every_problem(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "planted.txt").write_text("x")
    assert main(["payments", str(tmp_path)]) == 1
    assert capsys.readouterr().err == (
        "payments: planted.txt: not a part of payments/\n"
    )


@pytest.mark.parametrize(
    "argv",
    [
        ["payments", "--selftest"],
        ["payments", "--selftest", str(BRAND_SET)],
    ],
)
def test_the_selftest_refuses_each_planted_defect(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(argv) == 0
    found = capsys.readouterr()
    assert found.err == ""
    assert found.out.count(" refused: ") >= 38


def test_the_selftest_of_a_base_that_does_not_pass_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "planted.txt").write_text("x")
    assert main(["payments", "--selftest", str(tmp_path)]) == 1
    assert "the base payments/" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv",
    [
        ["--selftest", str(CONFIG_SET)],
        ["velpay-config", "--selftest", str(CONFIG_SET)],
    ],
)
def test_both_forms_of_the_selftest_of_velpay_config_stay(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """The form of DM-255 is run by the repository velpay-config; the form
    of the command whole is run by ci.yml (ci/check_config.py (f))."""
    assert main(argv) == 0
    assert "'no connections' refused" in capsys.readouterr().out
