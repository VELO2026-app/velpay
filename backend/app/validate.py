"""Check the product's data velpay takes, before a deploy (contract 1.3, 1.5).

    python -m app.validate velpay-config DIR              the package velpay-config
    python -m app.validate payments DIR                   the Brand's payments/
    python -m app.validate velpay-config --selftest [DIR] planted defects refused
    python -m app.validate payments --selftest [DIR]      planted defects refused
    python -m app.validate --selftest [DIR]               as velpay-config --selftest

The machine runs the first two forms from ``accepts`` of ``primer.yaml``
(``accepts.velpay-config``, ``accepts.texts``) in a throwaway container of
the new image: no network, no environment of the instance but the path, DIR
the copy of the data (protocol 4.5). The last form is the one of DM-255,
which the repository velpay-config runs; it stays.

``payments`` reads the directory by the reading of the start, strictly
(``app.brand.load``, DM-261): exit 0 and a line of what it holds, or exit 1
and every problem. The start itself takes the Brand as it is and logs the
problems (DM-292); this check is where the form is a rule.
It reads the whole set -- every type of an agent with its samples, every
profile -- by the loader of the start
(``app.configuration.loader.read_set``); which profile the instance takes and
its secrets are the start's to check, they are not in that container. Exit 0
and a line of what was read, or exit 1 and every problem.

``--selftest`` plants each defect in a copy of a valid package -- DIR, or a
minimal one written here -- and each must be refused with its own problem,
not just refused: a check that refuses for another reason hides the one it
lost. The defects are added to the copy and change nothing else of it, so
they plant in any valid package.
"""

import argparse
import json
import shutil
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

import yaml

from app.brand import (
    LOGO,
    NEUTRAL,
    NEUTRAL_SKIN,
    SKIN,
    TEXTS,
    BrandError,
)
from app.brand import load as load_brand
from app.configuration.loader import (
    AGENTS,
    CONNECTIONS,
    MANIFEST,
    PROFILES,
    ConfigError,
    read_set,
)


def check_package(directory: Path) -> int:
    """The package ``velpay-config`` in ``directory``: every problem, or a
    line of what it holds."""
    try:
        config = read_set(directory, {})
    except ConfigError as refused:
        for problem in refused.problems:
            print(f"velpay-config: {problem}", file=sys.stderr)
        return 1
    labels = ", ".join(sorted(config.profiles))
    print(
        f"velpay-config: {len(config.connections)} connections,"
        f" {len(config.profiles)} profiles ({labels}): the form is right"
    )
    return 0


def check_payments(directory: Path) -> int:
    """The Brand's ``payments/`` in ``directory``: every problem, or a line of
    what it holds."""
    try:
        brand = load_brand(directory)
    except BrandError as refused:
        for problem in refused.problems:
            print(f"payments: {problem}", file=sys.stderr)
        return 1
    skin = "its own" if brand.skin != NEUTRAL_SKIN else "neutral"
    logo = "a logo" if brand.logo is not None else "no logo"
    languages = ", ".join(sorted(brand.texts)) or "none"
    print(f"payments: skin {skin}, {logo}, languages: {languages}: the form is right")
    return 0


KINDS: dict[str, Callable[[Path], int]] = {
    "velpay-config": check_package,
    "payments": check_payments,
}
"""The kinds of data velpay takes (``accepts`` of primer.yaml), by the name of
the command; ``payments`` is the command of ``accepts.texts``."""

# -- selftest ----------------------------------------------------------------

MINIMAL = {
    MANIFEST: 'schema: 1\ncontract: "1.0"\n',
    CONNECTIONS: "connections: {}\n",
    f"{PROFILES}/base.yaml": "currency: EUR\nchannels: []\n",
}

PLANTED = f"{PROFILES}/zz-planted.yaml"


def _channel(**changed: object) -> dict[str, object]:
    """A channel of a valid form, with ``changed`` fields; a field given
    ``None`` is left out."""
    channel: dict[str, object] = {
        "id": "planted",
        "kind": "card",
        "direction": "topup",
        "connection": "planted-none",
        "method": "planted",
    }
    channel.update(changed)
    return {key: value for key, value in channel.items() if value is not None}


def _profile(*channels: dict[str, object], currency: str | None = "EUR") -> str:
    document: dict[str, object] = {"channels": list(channels)}
    if currency is not None:
        document["currency"] = currency
    return str(yaml.safe_dump(document, sort_keys=False))


def _write(name: str, text: str) -> Callable[[Path], None]:
    def plant(root: Path) -> None:
        (root / name).write_text(text, encoding="utf-8")

    return plant


def _write_agent(name: str, text: str) -> Callable[[Path], None]:
    def plant(root: Path) -> None:
        (root / AGENTS).mkdir(exist_ok=True)
        (root / AGENTS / name).write_text(text, encoding="utf-8")

    return plant


def _remove(name: str) -> Callable[[Path], None]:
    def plant(root: Path) -> None:
        (root / name).unlink()

    return plant


def _add_connection(root: Path) -> None:
    path = root / CONNECTIONS
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["connections"]["zz-planted"] = {
        "type": "zz-planted-type",
        "enabled": False,
        "params": {},
        "health": {"failures": 3, "retry_s": 60},
        "attempt": {"lifetime_s": 900, "per_minute": 60},
        "reconcile": {"first_s": 60, "every_s": 30},
    }
    path.write_text(yaml.safe_dump(document), encoding="utf-8")


def _add_connection_without(field: str) -> Callable[[Path], None]:
    def plant(root: Path) -> None:
        path = root / CONNECTIONS
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        planted: dict[str, object] = {
            "type": "zz-planted-type",
            "enabled": False,
            "params": {},
            "health": {"failures": 3, "retry_s": 60},
            "attempt": {"lifetime_s": 900, "per_minute": 60},
            "reconcile": {"first_s": 60, "every_s": 30},
        }
        del planted[field]
        document["connections"]["zz-planted"] = planted
        path.write_text(yaml.safe_dump(document), encoding="utf-8")

    return plant


def _add_connection_attempt(attempt: dict[str, int]) -> Callable[[Path], None]:
    def plant(root: Path) -> None:
        path = root / CONNECTIONS
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        document["connections"]["zz-planted"] = {
            "type": "zz-planted-type",
            "enabled": False,
            "params": {},
            "health": {"failures": 3, "retry_s": 60},
            "attempt": attempt,
            "reconcile": {"first_s": 60, "every_s": 30},
        }
        path.write_text(yaml.safe_dump(document), encoding="utf-8")

    return plant


ZZ_LIFETIME = (60, 3600)
"""The least and the most seconds of the planted agent."""
_SIGNED = {"kind": "signature", "of": ["ref"]}
ZZ_AGENT: dict[str, object] = {
    "words": ["zz-planted"],
    "params": {},
    "secrets": ["key"],
    "external_hosts": ["pay.planted.example"],
    "person_fields": [],
    "dropped_fields": [],
    "timeouts": {},
    "lifetime": {"min_s": ZZ_LIFETIME[0], "max_s": ZZ_LIFETIME[1]},
    "methods": {"planted": "planted"},
    "languages": {"default": "en", "tags": {}},
    "amount": {"kind": "minor", "currency": "upper"},
    "signature": {"kind": "hmac", "hash": "sha256", "separator": ";", "key": "key"},
    "create": {
        "url": "https://api.planted.example/orders",
        "kind": "json",
        "fields": {"ref": {"kind": "reference"}, "sign": _SIGNED},
        "page": "page",
        "refused": [],
    },
    "readings": {
        "order": {
            "signature": {
                "kind": "field",
                "path": "sign",
                "of": ["ref", "sum", "currency", "state"],
            },
            "expects": [],
            "reference": "ref",
            "amount": "sum",
            "currency": "currency",
            "columns": {"state": "state"},
            "log": {"status": "state", "reason": "state"},
        }
    },
    "callback": {"read": "order", "reply": {"kind": "empty"}},
    "status": {
        "url": "https://api.planted.example/order",
        "kind": "json",
        "fields": {"ref": {"kind": "reference"}, "sign": _SIGNED},
        "read": "order",
        "not_found": {"kind": "http", "status": 404},
    },
    "outcomes": {
        "columns": ["state"],
        "rows": [{"when": {"state": "paid"}, "then": "approved"}],
    },
}
"""An agent that no agent is, of the form of ``agents/<type>.yaml``."""


def _lifetime(seconds: int) -> Callable[[Path], None]:
    """A connection of the planted agent whose attempt lives ``seconds``."""

    def plant(root: Path) -> None:
        _write_agent("zz-planted-type.yaml", yaml.safe_dump(ZZ_AGENT))(root)
        _add_connection_attempt({"lifetime_s": seconds, "per_minute": 60})(root)

    return plant


def _aliases(levels: int) -> str:
    """A few lines whose aliases are 2 ** ``levels`` nodes."""
    lines = ["currency: EUR", "a0: &a0 [x, x]"]
    for level in range(1, levels):
        lines.append(f"a{level}: &a{level} [*a{level - 1}, *a{level - 1}]")
    return "\n".join(lines) + "\n"


def _contract(root: Path) -> None:
    (root / MANIFEST).write_text('schema: 1\ncontract: "2.0"\n', encoding="utf-8")


# defect -> (how to plant it, a text its problem must hold)
DEFECTS: dict[str, tuple[Callable[[Path], None], str]] = {
    "a key twice": (
        _write(PLANTED, "currency: EUR\ncurrency: EUR\nchannels: []\n"),
        "a key twice",
    ),
    "a file not of the package": (
        _write("planted.txt", "x\n"),
        "planted.txt: not a file of the package",
    ),
    "a profile not named <label>.yaml": (
        _write(f"{PROFILES}/Planted.yml", _profile()),
        "Planted.yml: not a profile",
    ),
    "no currency": (_write(PLANTED, _profile(currency=None)), "currency: Field"),
    "a currency of another form": (
        _write(PLANTED, _profile(currency="xts")),
        "currency: String should match",
    ),
    "a currency that is no money (no minor unit)": (
        _write(PLANTED, _profile(currency="XTS")),
        "XTS is no money currency of ISO 4217",
    ),
    "a currency off the list of ISO 4217": (
        _write(PLANTED, _profile(currency="ABC")),
        "ABC is no money currency of ISO 4217",
    ),
    # DM-330: the numbers of a channel are the passport's
    # (VELPAY_CHANNEL_TARIFFS); a package that still carries them is of a
    # wrong form -- one source of a tariff, never two (TZ 3.6).
    "limits in the package": (
        _write(PLANTED, _profile(_channel(limits={"min": 100, "max": None}))),
        "channels.0.limits: Extra inputs are not permitted",
    ),
    "a fee in the package": (
        _write(
            PLANTED,
            _profile(_channel(fee={"percent": "0", "fixed": 0, "payer": "person"})),
        ),
        "channels.0.fee: Extra inputs are not permitted",
    ),
    "a direction other than topup": (
        _write(PLANTED, _profile(_channel(direction="withdraw"))),
        "channels.0.direction",
    ),
    "a kind off the list": (
        _write(PLANTED, _profile(_channel(kind="planted"))),
        "channels.0.kind",
    ),
    "a channel id twice": (
        _write(PLANTED, _profile(_channel(), _channel())),
        "a channel id twice",
    ),
    "a channel on no connection": (
        _write(PLANTED, _profile(_channel())),
        "'planted-none' is no connection",
    ),
    "a connection of no agent's type": (
        _add_connection,
        "'zz-planted-type' is no agent's type",
    ),
    "a connection without its health": (
        _add_connection_without("health"),
        "connections.zz-planted.health: Field required",
    ),
    "a connection without its attempt": (
        _add_connection_without("attempt"),
        "connections.zz-planted.attempt: Field required",
    ),
    "a connection without its orders a minute": (
        _add_connection_attempt({"lifetime_s": 900}),
        "connections.zz-planted.attempt.per_minute: Field required",
    ),
    "a connection without its reconcile": (
        _add_connection_without("reconcile"),
        "connections.zz-planted.reconcile: Field required",
    ),
    # DM-371: a type of an agent is data of the package, of a closed form.
    "an agent of another form": (
        _write_agent("zz-planted.yaml", "words: [zz-planted]\n"),
        "agents/zz-planted.yaml: outcomes: Field required",
    ),
    "an agent with a field more": (
        _write_agent("zz-planted.yaml", "expression: a > 1\n"),
        "agents/zz-planted.yaml: expression: Extra inputs are not permitted",
    ),
    "samples of no agent": (
        _write_agent("zz-planted.samples.yaml", "samples: []\n"),
        "agents/zz-planted.samples.yaml: samples of no type",
    ),
    "a file not of an agent": (
        _write_agent("zz-planted.json", "{}\n"),
        "agents/zz-planted.json: not a type of an agent",
    ),
    "an attempt longer than the agent lets": (
        _lifetime(ZZ_LIFETIME[1] + 1),
        "attempt.lifetime_s: 3601 is more than the most",
    ),
    "an attempt shorter than the agent lets": (
        _lifetime(ZZ_LIFETIME[0] - 1),
        "attempt.lifetime_s: 59 is less than the least",
    ),
    "an agent without its lifetime": (
        _write_agent("zz-planted.yaml", "words: []\n"),
        "agents/zz-planted.yaml: lifetime: Field required",
    ),
    "an alias inside itself": (
        _write(PLANTED, "currency: EUR\nchannels: &a [*a]\n"),
        f"{PLANTED}: an alias inside itself",
    ),
    "aliases of aliases without end": (
        _write(PLANTED, _aliases(levels=14)),
        f"{PLANTED}: its aliases repeat more than",
    ),
    "a file nested too deep": (
        _write(PLANTED, "channels: " + "[" * 3000 + "]" * 3000 + "\n"),
        f"{PLANTED}: nested too deep",
    ),
    "a contract this velpay does not read": (_contract, f"{MANIFEST}: contract"),
    "no manifest": (_remove(MANIFEST), f"{MANIFEST}: no such file"),
    "no connections": (_remove(CONNECTIONS), f"{CONNECTIONS}: no such file"),
}


def _problems(directory: Path) -> list[str]:
    try:
        read_set(directory, {})
    except ConfigError as refused:
        return refused.problems
    return []


def selftest(base: Path | None) -> int:
    """The base package must pass; each defect planted in a copy of it must
    be refused with its own problem."""
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "base"
        if base is None:
            for name, text in MINIMAL.items():
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                (source / name).write_text(text, encoding="utf-8")
        else:
            shutil.copytree(base, source, symlinks=True)
        found = _problems(source)
        if found:
            for problem in found:
                print(f"selftest: the base package: {problem}", file=sys.stderr)
            return 1
        wrong: list[str] = []
        for name, (plant, expected) in DEFECTS.items():
            copy = Path(tmp) / "copy"
            shutil.copytree(source, copy, symlinks=True)
            plant(copy)
            found = _problems(copy)
            shutil.rmtree(copy)
            hit = [problem for problem in found if expected in problem]
            if hit:
                print(f"selftest: {name!r} refused: {hit[0]}")
            else:
                wrong.append(f"{name!r} not refused with {expected!r}: {found}")
    for line in wrong:
        print(f"selftest: {line}", file=sys.stderr)
    return 1 if wrong else 0


# -- selftest of payments/ ----------------------------------------------------

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">{}</svg>\n'
GOOD_SKIN = {
    "primary": NEUTRAL_SKIN.primary,
    "background": NEUTRAL_SKIN.background,
    "text": NEUTRAL_SKIN.text,
    "error": NEUTRAL_SKIN.error,
    "font": NEUTRAL_SKIN.font,
}
PLANTED_TEXTS = f"{TEXTS}/zz.json"


def _json_text(document: object) -> str:
    return json.dumps(document, ensure_ascii=False)


def _skin(**changed: object) -> str:
    return _json_text({**GOOD_SKIN, **changed})


def _texts(**changed: object) -> str:
    document: dict[str, object] = {**NEUTRAL, **changed}
    return _json_text({k: v for k, v in document.items() if v is not None})


def _write_bytes(name: str, data: bytes) -> Callable[[Path], None]:
    def plant(root: Path) -> None:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(data)

    return plant


def _write_text(name: str, text: str) -> Callable[[Path], None]:
    return _write_bytes(name, text.encode("utf-8"))


def _symlink(root: Path) -> None:
    (root / "zz-link").symlink_to(TEXTS)


def _subdirectory(root: Path) -> None:
    (root / TEXTS / "zz").mkdir(parents=True)


MINIMAL_PAYMENTS = {
    SKIN: _skin(),
    LOGO: SVG.format('<rect width="10" height="10" fill="#1f4fd1"/>'),
    f"{TEXTS}/en.json": _texts(),
}

PAYMENTS_DEFECTS: dict[str, tuple[Callable[[Path], None], str]] = {
    "a file not of payments/": (
        _write_text("planted.txt", "x\n"),
        "planted.txt: not a part of payments/",
    ),
    "a symlink": (_symlink, "zz-link: a symlink"),
    "a skin not JSON": (_write_text(SKIN, "{"), f"{SKIN}: not JSON"),
    "a skin not an object": (_write_text(SKIN, "[]"), f"{SKIN}: not an object"),
    "a skin with a key twice": (
        _write_text(SKIN, _skin()[:-1] + ', "font": "serif"}'),
        "the key 'font' twice",
    ),
    "a skin with a key more": (
        _write_text(SKIN, _skin(shadow="#000000")),
        "extra ['shadow']",
    ),
    "a skin with a key missing": (
        _write_text(
            SKIN, _json_text({k: v for k, v in GOOD_SKIN.items() if k != "error"})
        ),
        "missing ['error']",
    ),
    "a colour not #rrggbb": (
        _write_text(SKIN, _skin(primary="blue")),
        "primary is not #rrggbb",
    ),
    "a font off the list": (
        _write_text(SKIN, _skin(font="Planted Sans")),
        "font is not one of",
    ),
    "text on background below 4.5": (
        _write_text(SKIN, _skin(text="#777777")),
        "the contrast of text on background",
    ),
    "error on background below 4.5": (
        _write_text(SKIN, _skin(error="#e0453b")),
        "the contrast of error on background",
    ),
    "background on primary below 4.5": (
        _write_text(SKIN, _skin(primary="#3d7be0")),
        "the contrast of background on primary",
    ),
    "a logo over 64 KiB": (
        _write_text(LOGO, SVG.format("<!--" + "x" * 65536 + "-->")),
        "more than 65536",
    ),
    "a logo not UTF-8": (
        _write_bytes(LOGO, SVG.format("<title>\xe9</title>").encode("latin-1")),
        f"{LOGO}: not UTF-8",
    ),
    "a logo with a DOCTYPE": (
        _write_text(LOGO, '<!DOCTYPE svg [<!ENTITY a "b">]>' + SVG.format("&a;")),
        "a DOCTYPE",
    ),
    "a logo with a script": (
        _write_text(LOGO, SVG.format("<script>1</script>")),
        "an element script",
    ),
    "a logo with a foreignObject": (
        _write_text(LOGO, SVG.format("<foreignObject/>")),
        "an element foreignObject",
    ),
    "a logo with an attribute on*": (
        _write_text(LOGO, SVG.format('<rect onload="1"/>')),
        "an attribute onload",
    ),
    "a logo with an outer href": (
        _write_text(LOGO, SVG.format('<use href="https://planted.example/a#b"/>')),
        "href that is not inner",
    ),
    "a logo with an outer xlink:href": (
        _write_text(
            LOGO,
            '<svg xmlns="http://www.w3.org/2000/svg"'
            ' xmlns:xlink="http://www.w3.org/1999/xlink">'
            '<image xlink:href="https://planted.example/a.png"/></svg>',
        ),
        "href that is not inner",
    ),
    "a logo with url( out in an attribute": (
        _write_text(LOGO, SVG.format('<rect fill="url(https://planted.example)"/>')),
        "fill: url( that leads out",
    ),
    "a logo with url( spelled by a character reference": (
        _write_text(LOGO, SVG.format('<rect fill="&#117;rl(//planted.example)"/>')),
        "fill: url( that leads out",
    ),
    "a logo with url( out in a style": (
        _write_text(LOGO, SVG.format("<style>a{b:url('//planted.example')}</style>")),
        "a text: url( that leads out",
    ),
    "a logo with @import": (
        _write_text(LOGO, SVG.format("<style>@import 'planted.css';</style>")),
        "a text: @import",
    ),
    "a logo with a CSS escape": (
        _write_text(LOGO, SVG.format("<style>a{b:\\75rl(//planted.example)}</style>")),
        "a backslash",
    ),
    "a logo with a processing instruction": (
        _write_text(
            LOGO,
            '<?xml-stylesheet href="https://planted.example/a.css"?>' + SVG.format(""),
        ),
        "a processing instruction xml-stylesheet",
    ),
    "a logo whose root is not svg": (
        _write_text(LOGO, '<html xmlns="http://www.w3.org/1999/xhtml"/>'),
        "the root is not an svg",
    ),
    "a logo not XML": (_write_text(LOGO, "<svg"), "not XML"),
    "a language not named <tag>.json": (
        _write_text(f"{TEXTS}/EN.json", _texts()),
        "texts/EN.json: not <tag>.json",
    ),
    "a language with a key more": (
        _write_text(PLANTED_TEXTS, _texts(planted="x")),
        "keys not of the set: ['planted']",
    ),
    "a language with a key missing": (
        _write_text(PLANTED_TEXTS, _texts(close=None)),
        "keys missing: ['close']",
    ),
    "a language with a key twice": (
        _write_text(PLANTED_TEXTS, _texts()[:-1] + ', "close": "x"}'),
        "the key 'close' twice",
    ),
    "a language not an object": (
        _write_text(PLANTED_TEXTS, '"x"'),
        f"{PLANTED_TEXTS}: not an object",
    ),
    "a text not a string": (
        _write_text(PLANTED_TEXTS, _texts(close=1)),
        "close is not a string",
    ),
    "an empty text": (
        _write_text(PLANTED_TEXTS, _texts(close="")),
        "close is not 1-200 characters",
    ),
    "a text over 200 characters": (
        _write_text(PLANTED_TEXTS, _texts(close="x" * 201)),
        "close is not 1-200 characters",
    ),
    "a text with a control character": (
        _write_text(PLANTED_TEXTS, _texts(close="a\u0007b")),
        "close holds a control character",
    ),
    "a directory in texts/": (_subdirectory, "texts/zz: not a file"),
}


def _payments_problems(directory: Path) -> list[str]:
    try:
        load_brand(directory)
    except BrandError as refused:
        return refused.problems
    return []


def selftest_payments(base: Path | None) -> int:
    """The base ``payments/`` must pass; each defect planted in a copy of it
    must be refused with its own problem."""
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "base"
        if base is None:
            for name, text in MINIMAL_PAYMENTS.items():
                (source / name).parent.mkdir(parents=True, exist_ok=True)
                (source / name).write_text(text, encoding="utf-8")
        else:
            shutil.copytree(base, source, symlinks=True)
        found = _payments_problems(source)
        if found:
            for problem in found:
                print(f"selftest: the base payments/: {problem}", file=sys.stderr)
            return 1
        wrong: list[str] = []
        for name, (plant, expected) in PAYMENTS_DEFECTS.items():
            copy = Path(tmp) / "copy"
            shutil.copytree(source, copy, symlinks=True)
            plant(copy)
            found = _payments_problems(copy)
            shutil.rmtree(copy)
            hit = [problem for problem in found if expected in problem]
            if hit:
                print(f"selftest: {name!r} refused: {hit[0]}")
            else:
                wrong.append(f"{name!r} not refused with {expected!r}: {found}")
    for line in wrong:
        print(f"selftest: {line}", file=sys.stderr)
    return 1 if wrong else 0


SELFTESTS: dict[str, Callable[[Path | None], int]] = {
    "velpay-config": selftest,
    "payments": selftest_payments,
}


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.validate")
    parser.add_argument("--selftest", nargs="?", const="", metavar="DIR")
    parser.add_argument("kind", nargs="?", choices=sorted(KINDS))
    parser.add_argument("dir", nargs="?", type=Path)
    args = parser.parse_args(argv)
    if args.selftest is not None:
        if args.dir is not None:
            parser.error("--selftest takes one directory")
        kind = args.kind or "velpay-config"  # the form of DM-255
        return SELFTESTS[kind](Path(args.selftest) if args.selftest else None)
    if args.kind is None or args.dir is None:
        parser.error("a kind and a directory")
    return KINDS[args.kind](args.dir)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
