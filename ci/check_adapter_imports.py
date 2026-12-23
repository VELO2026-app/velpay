"""The fence of the adapters' imports (TZ 10.14, par0 3, par0 10).

    python ci/check_adapter_imports.py              check, print every finding
    python ci/check_adapter_imports.py --selftest   planted defects must be found

Adapters are modules of velpay, in the core's process, with a hard border:

* an adapter imports only the interface of the adapters
  (``app.agents.interface``) and its own modules -- nothing else of velpay
  (``app``, ``primer_report``, ``tests``), not the registry, not another
  adapter; the standard library and third-party packages are its own affair;
* the core imports no concrete adapter: of ``app.agents`` it takes only
  ``app.agents.interface``, ``app.agents.registry`` and
  ``app.agents.boundary`` (the timeouts and the health of the connections,
  DM-258);
* the registry (``app.agents.registry``) is the one module that knows them;
* the bricks every agent is made of (``app.agents.bricks``, DM-371) are an
  adapter to this fence: the interface and their own modules alone, and the
  registry alone takes them;
* the tests of an agent (``backend/tests/agents/<agent>/``) take the package
  of its name and the bricks; every other test is the core's;
* an adapter reaches the network only through the client the core gives it
  (``app.agents.interface.HttpClient``, DM-258): it imports no library of
  the network (``NETWORK``) -- one client, one set of timeouts, no proxy read
  from the environment.

An adapter is a package right under ``backend/app/agents/``. Read: every
Python file under ``backend/`` git lists, tracked or new and not ignored --
``import``, ``from ... import`` (relative ones resolved against the module's
package), and ``importlib.import_module`` / ``__import__`` with a literal
name. A dynamic import whose name is not a literal cannot be seen by the
fence, so outside the registry it is a finding in itself. A file that does not
parse is a finding; no module to read is a finding: a check that reads
nothing proves nothing.

With no adapter (DM-254: the skeleton has none) the fence still reads every
module of the core and finds that none imports a concrete adapter; the run
names how many modules it read.
"""

import argparse
import ast
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from check_consumer_words import ROOT, tree

BACKEND = "backend"
AGENTS = "app.agents"
INTERFACE = "app.agents.interface"
REGISTRY = "app.agents.registry"
BOUNDARY = "app.agents.boundary"
CORE_MAY_TAKE = frozenset({AGENTS, INTERFACE, REGISTRY, BOUNDARY})
FIRST_PARTY = ("app", "primer_report", "tests")
NETWORK = (
    "httpx",
    "requests",
    "aiohttp",
    "urllib3",
    "urllib.request",
    "http.client",
    "socket",
)
"""Libraries of the network an adapter may not import (DM-258)."""
ADAPTER_TESTS = ("tests", "agents")
BRICKS = "bricks"

Files = Sequence[tuple[str, bytes | None]]


@dataclass(frozen=True)
class Module:
    path: str
    name: str  # the dotted name under backend/: app.agents.fakepay.client
    package: str  # the package its relative imports resolve against


def module_of(path: str) -> Module | None:
    """The module of a Python file under ``backend/``; ``None`` for another."""
    pure = PurePosixPath(path)
    if pure.suffix != ".py" or pure.parts[0] != BACKEND or len(pure.parts) < 2:
        return None
    parts = list(pure.with_suffix("").parts[1:])
    if parts[-1] == "__init__":
        parts.pop()
        package = ".".join(parts)
    else:
        package = ".".join(parts[:-1])
    return Module(path, ".".join(parts), package)


def _within(name: str, root: str) -> bool:
    return name == root or name.startswith(root + ".")


def adapter_of(name: str) -> str | None:
    """The adapter a dotted name belongs to: ``app.agents.<adapter>...``,
    neither the interface, the registry nor the boundary."""
    parts = name.split(".")
    if len(parts) < 3 or parts[:2] != ["app", "agents"]:
        return None
    core = (INTERFACE, REGISTRY, BOUNDARY)
    return None if ".".join(parts[:3]) in core else parts[2]


def _resolve(module: Module, level: int, name: str | None) -> str:
    base = module.package.split(".") if module.package else []
    if level > 1:
        base = base[: len(base) - (level - 1)] if level - 1 <= len(base) else []
    return ".".join([*base, *([name] if name else [])])


def imported(module: Module, source: str) -> tuple[list[str], list[str]]:
    """The dotted names ``source`` imports, and the dynamic imports it makes
    that the fence cannot read. ``from X import y`` imports ``X`` and
    ``X.y`` (``y`` may be a submodule)."""
    names: list[str] = []
    dynamic: list[str] = []
    for node in ast.walk(ast.parse(source, filename=module.path)):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = (
                _resolve(module, node.level, node.module)
                if node.level
                else node.module or ""
            )
            names.append(base)
            names += [f"{base}.{alias.name}" for alias in node.names if base]
        elif isinstance(node, ast.Call):
            func = node.func
            called = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id
                if isinstance(func, ast.Name)
                else ""
            )
            if called not in ("import_module", "__import__"):
                continue
            first = node.args[0] if node.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                names.append(first.value)
            else:
                dynamic.append(f"line {node.lineno}: {called}(<not a literal>)")
    return [n for n in names if n], dynamic


def _adapter_test(module: Module) -> str | None:
    parts = module.name.split(".")
    if len(parts) >= 3 and tuple(parts[:2]) == ADAPTER_TESTS:
        return parts[2]
    return None


def findings_of(module: Module, names: list[str], dynamic: list[str]) -> list[str]:
    """What ``module`` may not import, by where it lives."""
    found: list[str] = []
    own = adapter_of(module.name)
    is_registry = _within(module.name, REGISTRY)
    if dynamic and not is_registry:
        found += [f"{module.path}: {d} -- the fence cannot see it" for d in dynamic]
    for name in names:
        if own is not None and any(_within(name, net) for net in NETWORK):
            found.append(
                f"{module.path}: the adapter {own} imports {name}: the network"
                " only through the client the core gives (HttpClient)"
            )
            continue
        if own is not None:
            mine = _within(name, f"{AGENTS}.{own}")
            first_party = any(_within(name, root) for root in FIRST_PARTY)
            if first_party and not mine and not _within(name, INTERFACE):
                if name == AGENTS:
                    continue  # the package app.agents itself, by a relative import
                found.append(
                    f"{module.path}: the adapter {own} imports {name}:"
                    f" only {INTERFACE} and its own modules"
                )
            continue
        target = adapter_of(name)
        if target is None or is_registry:
            continue
        tested = _adapter_test(module)
        if tested is not None and target in (tested, BRICKS):
            continue
        found.append(
            f"{module.path}: imports the adapter {target} ({name}):"
            f" the core takes only {', '.join(sorted(CORE_MAY_TAKE))}"
        )
    return found


def scan(files: Files) -> tuple[list[str], str]:
    """Every finding in ``files`` and a line of what was read."""
    findings: list[str] = []
    core = 0
    adapters: set[str] = set()
    for path, raw in files:
        module = module_of(path)
        if module is None:
            continue
        if raw is None:
            findings.append(f"{path}: listed, but not there to read")
            continue
        try:
            names, dynamic = imported(module, raw.decode("utf-8"))
        except (UnicodeDecodeError, SyntaxError, ValueError) as error:
            findings.append(f"{path}: cannot be read for imports: {error}")
            continue
        own = adapter_of(module.name)
        if own is None:
            core += 1
        else:
            adapters.add(own)
        findings += findings_of(module, names, dynamic)
    if core == 0:
        findings.append("no module of the core to read: nothing was checked")
    done = (
        f"{core} modules of the core, {len(adapters)} adapters:"
        " no concrete adapter imported outside the registry"
        + ("" if adapters else ", no adapter to fence in")
    )
    return findings, done


def check() -> int:
    """Print every finding; 1 if there is any."""
    findings, done = scan(tree(ROOT))
    for finding in findings:
        print(finding, file=sys.stderr)
    if not findings:
        print(done)
    return 1 if findings else 0


A = "backend/app/agents/fakepay"
B = "backend/app/agents/otherpay"
ADAPTER = [
    (f"{A}/__init__.py", b""),
    (f"{A}/client.py", b"import hmac\nfrom app.agents.interface import Adapter\n"),
    (f"{A}/sign.py", b"from . import client\nfrom .client import hmac\n"),
]


def _core(text: str) -> tuple[str, bytes]:
    return ("backend/app/core.py", text.encode())


def _adapter(text: str) -> tuple[str, bytes]:
    return (f"{A}/planted.py", text.encode())


# name -> (files added to the tree, whether a finding is due)
CASES: dict[str, tuple[Sequence[tuple[str, bytes | None]], bool]] = {
    "an adapter taking the interface and its own modules": (ADAPTER, False),
    "the core taking the interface and the registry": (
        [
            *ADAPTER,
            _core("from app.agents.interface import Adapter\n"),
            ("backend/app/x.py", b"from app.agents import registry, interface\n"),
        ],
        False,
    ),
    "the registry taking an adapter": (
        [
            *ADAPTER,
            ("backend/app/agents/registry.py", b"from app.agents import fakepay\n"),
        ],
        False,
    ),
    "the core taking the boundary": (
        [*ADAPTER, _core("from app.agents.boundary import Connections\n")],
        False,
    ),
    "the adapter taking the boundary": (
        [*ADAPTER, _adapter("from app.agents.boundary import Connections\n")],
        True,
    ),
    "the adapter's test taking its adapter": (
        [
            *ADAPTER,
            (
                "backend/tests/agents/fakepay/test_x.py",
                b"from app.agents.fakepay import client\n",
            ),
        ],
        False,
    ),
    "an agent's test taking the bricks": (
        [
            *ADAPTER,
            (
                "backend/tests/agents/fakepay/test_x.py",
                b"from app.agents.bricks import adapter\n",
            ),
        ],
        False,
    ),
    "the core taking the bricks": (
        [_core("from app.agents.bricks.adapter import Agent\n")],
        True,
    ),
    "a test of the core taking the bricks": (
        [("backend/tests/test_x.py", b"import app.agents.bricks.form\n")],
        True,
    ),
    "the bricks taking the core's settings": (
        [("backend/app/agents/bricks/planted.py", b"import app.config\n")],
        True,
    ),
    "the bricks taking the network": (
        [("backend/app/agents/bricks/planted.py", b"import requests\n")],
        True,
    ),
    "the core: import app.agents.fakepay": (
        [*ADAPTER, _core("import app.agents.fakepay\n")],
        True,
    ),
    "the core: from app.agents import fakepay": (
        [*ADAPTER, _core("from app.agents import fakepay\n")],
        True,
    ),
    "the core: from app.agents.fakepay.client import": (
        [*ADAPTER, _core("from app.agents.fakepay.client import X\n")],
        True,
    ),
    "the core: a relative import of an adapter": (
        [*ADAPTER, _core("from .agents import fakepay\n")],
        True,
    ),
    "the core: import_module with the adapter's name": (
        [
            *ADAPTER,
            _core("import importlib\nimportlib.import_module('app.agents.fakepay')\n"),
        ],
        True,
    ),
    "the core: a dynamic import": (
        [*ADAPTER, _core("import importlib\nimportlib.import_module(name)\n")],
        True,
    ),
    "the core: __import__ of an adapter": (
        [*ADAPTER, _core("__import__('app.agents.fakepay.client')\n")],
        True,
    ),
    "a test of the core taking an adapter": (
        [*ADAPTER, ("backend/tests/test_x.py", b"from app.agents.fakepay import c\n")],
        True,
    ),
    "a test of another adapter taking this one": (
        [
            *ADAPTER,
            ("backend/tests/agents/otherpay/test_x.py", b"import app.agents.fakepay\n"),
        ],
        True,
    ),
    "the adapter taking the core's settings": (
        [*ADAPTER, _adapter("from app.config import Settings\n")],
        True,
    ),
    "the adapter taking the registry": (
        [*ADAPTER, _adapter("from app.agents import registry\n")],
        True,
    ),
    "the adapter taking the registry relatively": (
        [*ADAPTER, _adapter("from .. import registry\n")],
        True,
    ),
    "the adapter taking another adapter": (
        [*ADAPTER, (f"{B}/__init__.py", b""), _adapter("import app.agents.otherpay\n")],
        True,
    ),
    "the adapter taking primer_report": (
        [*ADAPTER, _adapter("from primer_report import Health\n")],
        True,
    ),
    "the adapter taking the tests": (
        [*ADAPTER, _adapter("from tests.conftest import TEST_ENV\n")],
        True,
    ),
    "the adapter importing httpx": ([*ADAPTER, _adapter("import httpx\n")], True),
    "the adapter importing from httpx": (
        [*ADAPTER, _adapter("from httpx import AsyncClient\n")],
        True,
    ),
    "the adapter importing urllib.request by from": (
        [*ADAPTER, _adapter("from urllib import request\n")],
        True,
    ),
    "the adapter importing socket": ([*ADAPTER, _adapter("import socket\n")], True),
    "the adapter importing requests": ([*ADAPTER, _adapter("import requests\n")], True),
    "the adapter taking the client from the interface": (
        [*ADAPTER, _adapter("from app.agents.interface import HttpClient\n")],
        False,
    ),
    "the core importing httpx": ([*ADAPTER, _core("import httpx\n")], False),
    "a module that does not parse": ([*ADAPTER, _core("def (:\n")], True),
    "a module not UTF-8": ([("backend/app/bad.py", b"\xff\xfe")], True),
}


def selftest() -> int:
    """The tree must pass, a listing without the core must not; each planted
    defect must be found and each planted clean tree must pass."""
    files = tree(ROOT)
    if scan(files)[0]:
        print("selftest: the tree itself does not pass", file=sys.stderr)
        return 1
    if not scan([])[0]:
        print("selftest: an empty listing passed", file=sys.stderr)
        return 1
    wrong: list[str] = []
    for name, (added, due) in CASES.items():
        found, _ = scan([*files, *added])
        if bool(found) != due:
            wrong.append(f"{name}: {found[0] if found else 'passed'}")
        else:
            print(f"selftest: {name!r} {'found: ' + found[0] if found else 'passed'}")
    for name in wrong:
        print(f"selftest: planted case came out wrong -- {name}", file=sys.stderr)
    return 1 if wrong else 0


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python ci/check_adapter_imports.py")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args(argv)
    return selftest() if args.selftest else check()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
