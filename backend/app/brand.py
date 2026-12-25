"""The Brand of the payment page: ``payments/`` of the product's package of
texts (contract for products 1.5, 8; DM-261).

The directory comes under ``VELPAY_PAYMENTS_DIR``, the variable of
``accepts.texts`` of primer.yaml: the machine copies the section ``payments``
of the package of the slot ``texts`` and gives its path. Each part is
optional; a part that is there has a strict form; nothing else is in the
directory:

* ``skin.json`` -- exactly ``primary``, ``background``, ``text``, ``error``
  (``#rrggbb``) and ``font`` (one of ``FONTS``: no font is loaded); the
  contrast of ``text`` and of ``error`` on ``background``, and of
  ``background`` on ``primary`` (the label of a button), is at least
  ``MIN_CONTRAST`` (WCAG 2.x, AA for normal text);
* ``logo.svg`` -- at most ``LOGO_MAX`` bytes of UTF-8, an ``svg`` of the SVG
  namespace, no DOCTYPE (so no entity), no processing instruction, no
  ``script`` or ``foreignObject``, no attribute ``on*``, every ``href`` an
  inner one (``#...``), no ``url(`` that leads out and no ``@import`` in an
  attribute or a text, and no backslash there: a CSS escape spells ``url(``
  in letters a check of the text does not see;
* ``texts/<tag>.json`` -- ``tag`` of ``TAG``; exactly the keys of
  ``NEUTRAL``, each a string of 1 to ``TEXT_MAX`` characters with no control
  character and no lone surrogate -- JSON may write one, no answer in UTF-8
  can (DM-412). No template: a label and its value are shown apart.

The form is the rule of the check of the package, not a condition of the
start (contract for products 8.1, 8.3, v0.16; DM-291, DM-292): a Brand is
data, changed many times, and velpay and its Brand are updated apart and
in any order. ``read`` reads the directory once and gives both what it
takes and every difference from the form (a problem). ``load`` -- the
command of ``accepts``, ``python -m app.validate payments`` -- refuses with
every problem (``BrandError``): the check stays strict, the machine shows
its refusal as a warning. The start takes ``read`` as it is and logs each
problem (``app.main``); it never refuses for the Brand:

* a key missing or a value not of the form -- the key's name in braces
  (``{code.too_many_attempts}``) in its place: a gap in the Brand is seen on
  the page, never silence (``placeholder``); ``item_name``, which goes to the
  agent, falls back to the neutral English instead (``Brand.item_name``,
  the owner's decision: a gap must not stop the payments);
* a key not of the set, a file or a symlink not a part -- left out;
* a language not read (not JSON, not an object, a tag not of ``TAG``) --
  not there: the choice of the language below;
* a ``skin.json`` not of the form -- the neutral skin whole: the colours
  are not mixed, a contrast is of a pair;
* a ``logo.svg`` not of the form -- no logo;
* a file or a directory that cannot be read (``OSError``, DM-412) -- as one
  not of the form: that part is not there; ``payments/`` itself -- the neutral
  Brand.

A name of a file is written in a problem with what is not UTF-8 escaped
(``_name``): the line of the log is in UTF-8, and would not be written.

With no variable there is no Brand (``NEUTRAL_BRAND``): the page shows the
neutral texts and skin below -- the owner's decision "no package, the
neutral look" (TZ 8.3), not a default of money; a variable with no
directory behind it is the neutral Brand and one problem.

The language is the server's choice (``Brand.choose``): the exact tag of
the invoice's ``lang``, then its primary subtag (``uk-UA`` -> ``uk``), then
the neutral English -- never another language of the Brand. A language
taken holds every key -- its own text or its name -- so the page always
gets the whole set.
"""

import re
import unicodedata
import xml.parsers.expat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, get_args

from app import strict_json
from app.configuration.models import Kind

SKIN: Final = "skin.json"
LOGO: Final = "logo.svg"
TEXTS: Final = "texts"

FONTS: Final = ("system-ui", "sans-serif", "serif", "monospace")
MIN_CONTRAST: Final = 4.5
LOGO_MAX: Final = 64 * 1024
TEXT_MAX: Final = 200
TAG: Final = re.compile(r"[a-z]{2,3}(-[a-z0-9]{2,8})*")
COLOR: Final = re.compile(r"#[0-9a-fA-F]{6}")
SVG_NS: Final = "http://www.w3.org/2000/svg"

CODES: Final = (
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
)
"""The codes of refusal, contract for products 6, in its order."""

KINDS: Final[tuple[str, ...]] = get_args(Kind)

NEUTRAL: Final[Mapping[str, str]] = {
    "title": "Payment",
    "item_name": "Balance top-up",
    "choose": "Choose how to pay",
    "total": "Total",
    "fee": "Fee",
    "pay": "Pay",
    "wait": "Waiting for the payment to be confirmed. You can close this window.",
    "close": "Close",
    "failure": "Something went wrong. Please try again later.",
    "kind.card": "Card",
    "kind.apple_pay": "Apple Pay",
    "kind.google_pay": "Google Pay",
    "kind.qr": "QR code",
    "code.bad_signature": "This payment link is not valid.",
    "code.expired": "This payment link has expired.",
    "code.already_paid": "This invoice is already paid.",
    "code.too_many_attempts": "Too many payments are open. Please try again later.",
    "code.attempt_open": "This payment is opening. Please try again in a few seconds.",
    "code.bad_invoice": "This payment link is not valid.",
    "code.key_conflict": "This payment cannot be made. Please start again.",
    "code.bad_currency": "This currency is not accepted.",
    "code.no_method": "Payments are temporarily unavailable.",
    "code.declined": "The payment was declined.",
    "code.cancelled": "The payment was cancelled.",
    "code.attempt_expired": "The time to pay ran out. Please try again.",
    "code.agent_unavailable": "This way to pay is unavailable now. Please try later.",
}
"""The neutral English, the full set of keys: the language of a page with no
Brand or no language of its own, and the set every language of a Brand
holds exactly."""

KEYS: Final = frozenset(NEUTRAL)
NEUTRAL_LANG: Final = "en"


@dataclass(frozen=True)
class Skin:
    """The colours and the font of the page."""

    primary: str
    background: str
    text: str
    error: str
    font: str

    def css(self) -> str:
        """The skin as the custom properties of ``page.css``."""
        return (
            ":root{"
            f"--velpay-primary:{self.primary};"
            f"--velpay-background:{self.background};"
            f"--velpay-text:{self.text};"
            f"--velpay-error:{self.error};"
            f"--velpay-font:{self.font}"
            "}\n"
        )


NEUTRAL_SKIN: Final = Skin(
    primary="#1f4fd1",
    background="#ffffff",
    text="#1a1a1a",
    error="#b3261e",
    font="system-ui",
)


@dataclass(frozen=True)
class Brand:
    """What the page shows of the instance's Brand."""

    skin: Skin = NEUTRAL_SKIN
    logo: bytes | None = None
    texts: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    gaps: Mapping[str, frozenset[str]] = field(default_factory=dict)
    """The keys of each language that hold their ``placeholder``."""

    def choose(self, lang: str) -> tuple[str, Mapping[str, str]]:
        """The language of ``lang`` and its texts: its exact tag, its primary
        subtag, or the neutral English (``en``)."""
        tag = lang.lower()
        if tag in self.texts:
            return tag, self.texts[tag]
        primary = tag.split("-", 1)[0]
        if primary in self.texts:
            return primary, self.texts[primary]
        return NEUTRAL_LANG, NEUTRAL

    def item_name(self, lang: str) -> str:
        """The name of the item at the agent in ``lang``: the language's own,
        or the neutral English where it has a gap -- never a placeholder,
        which the agent might refuse (contract 8.3)."""
        tag, texts = self.choose(lang)
        if "item_name" in self.gaps.get(tag, frozenset()):
            return NEUTRAL["item_name"]
        return texts["item_name"]


NEUTRAL_BRAND: Final = Brand()


def placeholder(key: str) -> str:
    """What the page shows for a key the Brand misses: its name in braces."""
    return "{" + key + "}"


class BrandError(Exception):
    """A directory ``payments/`` of a wrong form: every problem."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(f"{len(problems)} problems")
        self.problems = problems


# -- contrast ----------------------------------------------------------------


def _channel(value: int) -> float:
    unit = value / 255
    return unit / 12.92 if unit <= 0.03928 else ((unit + 0.055) / 1.055) ** 2.4


def luminance(color: str) -> float:
    """The relative luminance of ``#rrggbb`` (WCAG 2.x)."""
    red, green, blue = (int(color[at : at + 2], 16) for at in (1, 3, 5))
    return 0.2126 * _channel(red) + 0.7152 * _channel(green) + 0.0722 * _channel(blue)


def contrast(first: str, second: str) -> float:
    """The contrast ratio of two colours (WCAG 2.x), 1 to 21."""
    light, dark = sorted((luminance(first), luminance(second)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


PAIRS: Final = (
    ("text", "background"),
    ("error", "background"),
    ("background", "primary"),
)


# -- the parts ---------------------------------------------------------------


def _name(path: Path) -> str:
    """The name of a file as a line of the log can hold it."""
    return path.name.encode("utf-8", "backslashreplace").decode("utf-8")


def _unread(where: str, error: OSError) -> str:
    return f"{where}: cannot be read ({type(error).__name__})"


def _json(path: Path, where: str, problems: list[str]) -> object:
    try:
        raw = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        problems.append(f"{where}: not UTF-8")
        return None
    try:
        return strict_json.loads(raw)
    except ValueError as error:
        problems.append(f"{where}: not JSON of one object: {error}")
        return None


def read_skin(path: Path, problems: list[str]) -> Skin | None:
    """``skin.json``, or ``None`` with its problems."""
    found = _json(path, SKIN, problems)
    if found is None:
        return None
    if not isinstance(found, dict):
        problems.append(f"{SKIN}: not an object")
        return None
    expected = {"primary", "background", "text", "error", "font"}
    if set(found) != expected:
        extra = sorted(set(found) - expected)
        missing = sorted(expected - set(found))
        problems.append(
            f"{SKIN}: keys are not the five: extra {extra}, missing {missing}"
        )
        return None
    sound = True
    for key in ("primary", "background", "text", "error"):
        value = found[key]
        if not isinstance(value, str) or not COLOR.fullmatch(value):
            problems.append(f"{SKIN}: {key} is not #rrggbb")
            sound = False
    if found["font"] not in FONTS:
        problems.append(f"{SKIN}: font is not one of {', '.join(FONTS)}")
        sound = False
    if not sound:
        return None
    colors = {key: str(found[key]).lower() for key in expected - {"font"}}
    for front, back in PAIRS:
        ratio = contrast(colors[front], colors[back])
        if ratio < MIN_CONTRAST:
            problems.append(
                f"{SKIN}: the contrast of {front} on {back} is {ratio:.2f},"
                f" below {MIN_CONTRAST}"
            )
            sound = False
    if not sound:
        return None
    return Skin(font=str(found["font"]), **colors)


_URL = re.compile(r"url\(\s*(['\"]?)\s*(.?)", re.IGNORECASE)


def _css_problems(value: str) -> list[str]:
    """What leads out in a text of the logo: ``url(`` not to ``#``,
    ``@import``, a backslash."""
    found: list[str] = []
    if "\\" in value:
        found.append("a backslash (a CSS escape)")
    if "@import" in value.lower():
        found.append("@import")
    if any(match.group(2) != "#" for match in _URL.finditer(value)):
        found.append("url( that leads out")
    return found


def read_logo(path: Path, problems: list[str]) -> bytes | None:
    """``logo.svg``, or ``None`` with its problems."""
    data = path.read_bytes()
    if len(data) > LOGO_MAX:
        problems.append(f"{LOGO}: {len(data)} bytes, more than {LOGO_MAX}")
        return None
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        problems.append(f"{LOGO}: not UTF-8")
        return None
    found: list[str] = []
    names: list[str] = []
    text: list[list[str]] = []

    def start(name: str, attributes: dict[str, str]) -> None:
        names.append(name)
        text.append([])
        local = name.rsplit(" ", 1)[-1]
        if local.lower() in ("script", "foreignobject"):
            found.append(f"an element {local}")
        for attribute, value in attributes.items():
            short = attribute.rsplit(" ", 1)[-1]
            if short.lower().startswith("on"):
                found.append(f"an attribute {short}")
            if short.lower() == "href" and not value.startswith("#"):
                found.append(f"{short} that is not inner (#...)")
            found.extend(f"{short}: {item}" for item in _css_problems(value))

    def end(name: str) -> None:
        chunks = text.pop()
        found.extend(f"a text: {item}" for item in _css_problems("".join(chunks)))

    def characters(data: str) -> None:
        text[-1].append(data)  # expat reports no text outside the root

    def instruction(target: str, _: str) -> None:
        found.append(f"a processing instruction {target}")

    parser = xml.parsers.expat.ParserCreate("utf-8", " ")
    parser.SetParamEntityParsing(xml.parsers.expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = characters
    parser.ProcessingInstructionHandler = instruction
    if b"<!doctype" in data.lower() or b"<!entity" in data.lower():
        # refused before the parser: no entity of a DTD is ever expanded
        found.append("a DOCTYPE")
    else:
        try:
            parser.Parse(data, True)
        except xml.parsers.expat.ExpatError as error:
            found.append(f"not XML: {error}")
    if names and names[0] != f"{SVG_NS} svg":
        found.append("the root is not an svg of the SVG namespace")
    if found:
        problems.extend(f"{LOGO}: {item}" for item in sorted(set(found)))
        return None
    return data


def _holds(value: str, category: str) -> bool:
    return any(unicodedata.category(char) == category for char in value)


def read_texts(
    directory: Path, problems: list[str]
) -> tuple[dict[str, Mapping[str, str]], dict[str, frozenset[str]]]:
    """Every language of ``texts/`` read as an object, each with every key of
    ``KEYS`` -- its own text, or the ``placeholder`` of a key missing or not
    of the form; the keys so filled, by language. A key not of the set is
    left out; a file not read is no language. Every difference is a
    problem."""
    languages: dict[str, Mapping[str, str]] = {}
    gaps: dict[str, frozenset[str]] = {}
    for path in sorted(directory.iterdir()):
        where = f"{TEXTS}/{_name(path)}"
        try:
            is_file = not path.is_symlink() and path.is_file()
        except OSError as error:
            problems.append(_unread(where, error))
            continue
        if not is_file:
            problems.append(f"{where}: not a file")
            continue
        tag = path.name.removesuffix(".json")
        if not path.name.endswith(".json") or not TAG.fullmatch(tag):
            problems.append(f"{where}: not <tag>.json, tag ^{TAG.pattern}$")
            continue
        try:
            found = _json(path, where, problems)
        except OSError as error:
            problems.append(_unread(where, error))
            continue
        if found is None:
            continue
        if not isinstance(found, dict):
            problems.append(f"{where}: not an object")
            continue
        extra = sorted(set(found) - KEYS)
        missing = sorted(KEYS - set(found))
        if extra:
            problems.append(f"{where}: keys not of the set: {extra}")
        if missing:
            problems.append(f"{where}: keys missing: {missing}")
        gap = set(missing)
        for key, value in sorted(found.items()):
            if key not in KEYS:
                continue
            if not isinstance(value, str):
                problems.append(f"{where}: {key} is not a string")
                gap.add(key)
            elif not 1 <= len(value) <= TEXT_MAX:
                problems.append(f"{where}: {key} is not 1-{TEXT_MAX} characters")
                gap.add(key)
            elif _holds(value, "Cc"):
                problems.append(f"{where}: {key} holds a control character")
                gap.add(key)
            elif _holds(value, "Cs"):
                problems.append(f"{where}: {key} holds a lone surrogate")
                gap.add(key)
        languages[tag] = {
            key: placeholder(key) if key in gap else str(found[key])
            for key in sorted(KEYS)
        }
        gaps[tag] = frozenset(gap)
    return languages, gaps


def read(directory: Path) -> tuple[Brand, list[str]]:
    """What the start takes of ``directory`` (``payments/``) and every
    problem of its form; the one reading of the rules (the module's
    docstring)."""
    problems: list[str] = []
    try:
        if directory.is_symlink() or not directory.is_dir():
            return NEUTRAL_BRAND, [f"{directory}: not a directory"]
        parts = sorted(directory.iterdir())
    except OSError as error:
        return NEUTRAL_BRAND, [_unread(str(directory), error)]
    skin: Skin | None = None
    logo: bytes | None = None
    texts: dict[str, Mapping[str, str]] = {}
    gaps: dict[str, frozenset[str]] = {}
    for path in parts:
        name = _name(path)
        try:
            if path.is_symlink():
                problems.append(f"{name}: a symlink")
            elif name == SKIN and path.is_file():
                skin = read_skin(path, problems)
            elif name == LOGO and path.is_file():
                logo = read_logo(path, problems)
            elif name == TEXTS and path.is_dir():
                texts, gaps = read_texts(path, problems)
            else:
                problems.append(f"{name}: not a part of payments/")
        except OSError as error:
            problems.append(_unread(name, error))
    brand = Brand(skin=skin or NEUTRAL_SKIN, logo=logo, texts=texts, gaps=gaps)
    return brand, problems


def load(directory: Path) -> Brand:
    """The Brand of ``directory`` (``payments/``) of the form, or
    ``BrandError`` with every problem: the strict check of ``accepts``."""
    brand, problems = read(directory)
    if problems:
        raise BrandError(problems)
    return brand
