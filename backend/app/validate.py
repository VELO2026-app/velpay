"""Check the product's data velpay takes, before a deploy (contract 1.3).

    python -m app.validate velpay-config DIR   the package velpay-config in DIR
    python -m app.validate --selftest [DIR]    planted defects must be refused

The machine runs the first form from ``accepts.velpay-config.validate`` of
``primer.yaml`` in a throwaway container of the new image: no network, no
environment of the instance but the path, DIR the package's copy (protocol
4.5). It reads the whole set -- every profile -- by the loader of the start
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
import shutil
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

import yaml

from app.agents.registry import discover
from app.configuration.loader import (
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
        config = read_set(directory, discover())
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


KINDS: dict[str, Callable[[Path], int]] = {"velpay-config": check_package}
"""The kinds of data velpay takes (``accepts`` of primer.yaml), by name."""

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
        "limits": {"min": 100, "max": None},
        "fee": {"percent": "0", "fixed": 0, "payer": "person"},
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
        "attempt": {"lifetime_s": 900},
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
            "attempt": {"lifetime_s": 900},
        }
        del planted[field]
        document["connections"]["zz-planted"] = planted
        path.write_text(yaml.safe_dump(document), encoding="utf-8")

    return plant


def _contract(root: Path) -> None:
    (root / MANIFEST).write_text('schema: 1\ncontract: "2.0"\n', encoding="utf-8")


FEE = {"percent": "0", "fixed": 0, "payer": "person"}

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
    "min above max": (
        _write(PLANTED, _profile(_channel(limits={"min": 10, "max": 5}))),
        "max is less than min",
    ),
    "a maximum left out": (
        _write(PLANTED, _profile(_channel(limits={"min": 10}))),
        "channels.0.limits.max: Field required",
    ),
    "a fee left out": (
        _write(PLANTED, _profile(_channel(fee=None))),
        "channels.0.fee: Field required",
    ),
    "a percent of 100": (
        _write(PLANTED, _profile(_channel(fee={**FEE, "percent": "100"}))),
        "channels.0.fee.percent",
    ),
    "a percent as a number": (
        _write(PLANTED, _profile(_channel(fee={**FEE, "percent": 1.5}))),
        "channels.0.fee.percent",
    ),
    "a fixed fee not whole": (
        _write(PLANTED, _profile(_channel(fee={**FEE, "fixed": 1.5}))),
        "channels.0.fee.fixed",
    ),
    "a negative fixed fee": (
        _write(PLANTED, _profile(_channel(fee={**FEE, "fixed": -1}))),
        "channels.0.fee.fixed",
    ),
    "a payer other than person": (
        _write(PLANTED, _profile(_channel(fee={**FEE, "payer": "instance"}))),
        "channels.0.fee.payer",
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
    "a contract this velpay does not read": (_contract, f"{MANIFEST}: contract"),
    "no manifest": (_remove(MANIFEST), f"{MANIFEST}: no such file"),
    "no connections": (_remove(CONNECTIONS), f"{CONNECTIONS}: no such file"),
}


def _problems(directory: Path) -> list[str]:
    try:
        read_set(directory, discover())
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


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.validate")
    parser.add_argument("--selftest", nargs="?", const="", metavar="DIR")
    parser.add_argument("kind", nargs="?", choices=sorted(KINDS))
    parser.add_argument("dir", nargs="?", type=Path)
    args = parser.parse_args(argv)
    if args.selftest is not None:
        if args.kind is not None:
            parser.error("--selftest takes a directory, not a kind")
        return selftest(Path(args.selftest) if args.selftest else None)
    if args.kind is None or args.dir is None:
        parser.error("a kind and a directory")
    return KINDS[args.kind](args.dir)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
