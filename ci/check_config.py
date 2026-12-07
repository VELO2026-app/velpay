"""The places of one configuration agree (par0 10, par0 14).

    python ci/check_config.py              check, print every problem
    python ci/check_config.py --selftest   planted defects must be refused

A key of the configuration lives in several places at once: ``env`` of
``primer.yaml``, the compose file, the environment of CI (the stack job's
throwaway values, ``STACK_KEYS`` of ci/check_stack.py) and ``Settings`` of
the app. ``pridem check`` reads ``primer.yaml`` and compose each by the
machine's rules, but not every place against the others. This check does:

a) every key of ``env`` is a variable of the compose file (``${KEY``), but
   the named exceptions; every variable of the compose file is a key of
   ``env``;
b) the keys of ``env`` the compose file uses are exactly the environment of
   CI -- a key CI does not give leaves the stack job without it, a value CI
   gives that ``env`` lacks is one the machine will never give;
c) every field of ``Settings`` is required (refusal by default, par0 3) and
   its variable comes in the environment of the ``app`` service in compose,
   or is one the machine sets itself (``MACHINE_SETS``); every variable of
   the ``app`` service is read -- by ``Settings`` or by the module named in
   ``READ_ELSEWHERE``;
d) the seams have their agreed forms (contract for products 1.2, DM-254):
   ``provides`` and ``requires`` are exactly ``PROVIDES`` and ``REQUIRES``,
   each seam a key of ``env`` with its source, and ``PROVIDES`` of
   app/main.py -- what ``/health`` reports -- is ``provides``;
e) the ``app`` service and every ``test.services`` of a stack are services of
   its compose file;
f) the workflow runs every check of ci/ and its ``--selftest`` (par0 6.6).

Exceptions to (a) and (c) are named in ``NOT_IN_COMPOSE`` with the reason,
and each is checked to be one: a key of ``env`` with ``source: address``
that neither compose nor ``Settings`` names. An exception that stopped being
one, or a second name added without that form, is a problem.

Nothing checked is a problem too: a check that finds no key, no service or no
required field to check proves nothing.
"""

import argparse
import ast
import importlib.util
import re
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PRIMER_YAML = "primer.yaml"
SETTINGS_FILE = "backend/app/config.py"
MAIN_FILE = "backend/app/main.py"
STACK_FILE = "ci/check_stack.py"
WORKFLOW = ".github/workflows/ci.yml"

# Keys of env no compose file and no Settings carry -> why.
NOT_IN_COMPOSE: Mapping[str, str] = {
    "VELPAY_URL": (
        "source: address -- the machine renders the app's internal address for"
        " the product's seam and reads it back from the env file of the stack;"
        " the app never needs its own address"
    ),
}

# Variables of the app the machine sets itself, not compose: the build
# arguments of every build, which the Dockerfile turns into the image's
# environment. Source: contract 3 rule 19; pridem/steps/build.py, build_args.
MACHINE_SETS = {
    "PRIMER_RELEASE": "contract 3 rule 19 (pridem/steps/build.py build_args)",
    "PRIMER_COMMIT": "contract 3 rule 19 (pridem/steps/build.py build_args)",
}

# Variables of the app service read by a module of their own, not Settings:
# variable -> (module, the text that reads it).
READ_ELSEWHERE = {
    "DATABASE_URL": ("backend/app/database.py", 'os.environ.get("DATABASE_URL"'),
}

# The seams as agreed (contract for products 1.2; DM-254): name -> source.
PROVIDES = {
    "VELPAY_URL": "address",
    "VELPAY_INVOICE_KEY": "minted",
    "VELPAY_API_KEY": "minted",
}
REQUIRES = ("VELPAY_PUBLIC_URL", "VELPAY_PRODUCT_ORIGIN")

VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)")
RUN = re.compile(r"python ci/(check_[a-z_]+\.py)(.*)$", re.MULTILINE)


def _mapping(value: object, where: str) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ValueError(f"{where} is not a mapping")
    return {str(k): v for k, v in value.items()}


def _load(path: Path) -> dict[str, object]:
    loaded: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    return _mapping(loaded, str(path.name))


def _strings(value: object) -> Iterator[str]:
    """Every string of a parsed YAML document, keys and values."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _environment(service: dict[str, object]) -> set[str]:
    """The names of a compose service's ``environment``, map or list form."""
    env = service.get("environment")
    if isinstance(env, dict):
        return {str(name) for name in env}
    if isinstance(env, list):
        return {str(item).split("=", 1)[0] for item in env}
    return set()


def _load_module(root: Path, module_file: str, name: str) -> object:
    spec = importlib.util.spec_from_file_location(name, root / module_file)
    if spec is None or spec.loader is None:
        raise ValueError(f"{module_file} cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def settings_fields(root: Path) -> list[tuple[str, bool]]:
    """(variable, required) of every field of ``Settings`` in ``root``."""
    module = _load_module(root, SETTINGS_FILE, "_checked_config")
    fields: object = getattr(getattr(module, "Settings", None), "model_fields", None)
    if not isinstance(fields, dict):
        raise ValueError(f"{SETTINGS_FILE}: Settings has no model_fields")
    found: list[tuple[str, bool]] = []
    for name, info in fields.items():
        alias: object = info.validation_alias
        if not isinstance(alias, str):
            raise ValueError(f"Settings.{name}: its variable is not one name")
        found.append((alias, bool(info.is_required())))
    return found


def stack_keys(root: Path) -> set[str]:
    """``STACK_KEYS`` of ci/check_stack.py in ``root``: the environment of CI."""
    module = _load_module(root, STACK_FILE, "_checked_stack")
    keys: object = getattr(module, "STACK_KEYS", None)
    if not isinstance(keys, frozenset):
        raise ValueError(f"{STACK_FILE}: STACK_KEYS is not a frozenset")
    return {str(key) for key in keys}


def main_provides(root: Path) -> list[str]:
    """``PROVIDES`` of app/main.py, read as a literal (importing the app would
    need its whole stack)."""
    tree = ast.parse((root / MAIN_FILE).read_text(encoding="utf-8"))
    for node in tree.body:
        targets: list[ast.expr]
        if isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, given = [node.target], node.value
        elif isinstance(node, ast.Assign):
            targets, given = list(node.targets), node.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "PROVIDES" for t in targets):
            value: object = ast.literal_eval(given)
            if isinstance(value, tuple | list):
                return [str(item) for item in value]
    raise ValueError(f"{MAIN_FILE}: no literal PROVIDES")


def seam_problems(primer: dict[str, object], env: dict[str, object]) -> list[str]:
    """(d): the seams of primer.yaml in their agreed forms."""
    problems: list[str] = []
    provides = primer.get("provides")
    requires = primer.get("requires")
    if provides != list(PROVIDES):
        problems.append(f"provides is {provides!r}, not {list(PROVIDES)!r}")
    if requires != list(REQUIRES):
        problems.append(f"requires is {requires!r}, not {list(REQUIRES)!r}")
    for name, source in PROVIDES.items():
        given = env.get(name)
        if given != {"source": source}:
            problems.append(f"env.{name} is {given!r}, not {{'source': {source!r}}}")
    for name in REQUIRES:
        given = env.get(name)
        if given != {"source": "seam", "from": "product"}:
            problems.append(f"env.{name} is {given!r}, not a seam from the product")
    return problems


def exception_problems(
    env: dict[str, object],
    used: set[str],
    settings: set[str],
    exceptions: Mapping[str, str],
) -> list[str]:
    """Each named exception is one: an address of env nobody else names."""
    problems: list[str] = []
    for key, reason in exceptions.items():
        raw = env.get(key)
        if not reason:
            problems.append(f"the exception {key} gives no reason")
        if raw is None:
            problems.append(f"the exception {key} is no key of env")
        elif _mapping(raw, f"env.{key}").get("source") != "address":
            problems.append(f"the exception {key} is not source: address")
        if key in used:
            problems.append(f"the exception {key} is a variable of compose after all")
        if key in settings:
            problems.append(f"the exception {key} is read by Settings after all")
    return problems


def workflow_problems(root: Path) -> list[str]:
    """(f): every ci/check_*.py runs in the workflow, and with --selftest."""
    text = (root / WORKFLOW).read_text(encoding="utf-8")
    runs: dict[str, set[str]] = {}
    for match in RUN.finditer(text):
        runs.setdefault(match.group(1), set()).add(match.group(2).strip())
    checks = sorted(p.name for p in (root / "ci").glob("check_*.py"))
    if not checks:
        return ["ci/: no check to run"]
    problems: list[str] = []
    for name in checks:
        given = runs.get(name, set())
        if "--selftest" not in given:
            problems.append(f"{WORKFLOW}: ci/{name} --selftest is not run")
        if not given - {"--selftest"}:
            problems.append(f"{WORKFLOW}: ci/{name} itself is not run")
    return problems


def collect(
    root: Path,
    exceptions: Mapping[str, str] = NOT_IN_COMPOSE,
) -> list[str]:
    """Every problem of the configuration under ``root``."""
    problems: list[str] = []
    primer = _load(root / PRIMER_YAML)
    env = _mapping(primer.get("env", {}), "env")
    stacks = _mapping(primer.get("stacks", {}), "stacks")
    if not env:
        problems.append("primer.yaml: no key in env to check")
    if not stacks:
        problems.append("primer.yaml: no stack to check")

    used: set[str] = set()
    app_env: set[str] = set()
    for entry, raw in stacks.items():
        stack = _mapping(raw, f"stacks.{entry}")
        compose_file = str(stack.get("compose", ""))
        compose = _load(root / compose_file)
        services = _mapping(compose.get("services", {}), f"{compose_file} services")
        used |= {m.group(1) for s in _strings(compose) for m in VARIABLE.finditer(s)}
        app = _mapping(stack.get("app", {}), f"stacks.{entry}.app")
        app_service = app.get("service")
        if app_service not in services:
            problems.append(
                f"stacks.{entry}.app.service {app_service!r}"
                f" is not a service of {compose_file}"
            )
        else:
            app_env |= _environment(_mapping(services[app_service], "app"))
        test = _mapping(stack.get("test", {}), f"stacks.{entry}.test")
        needed = test.get("services", [])
        for name in needed if isinstance(needed, list) else [needed]:
            if name not in services:
                problems.append(
                    f"stacks.{entry}.test.services {name!r}"
                    f" is not a service of {compose_file}"
                )

    # (a)
    for key in env:
        if key not in used and key not in exceptions:
            problems.append(f"env.{key} is no variable of any compose file")
    for name in sorted(used - env.keys()):
        problems.append(f"compose uses ${{{name}}}, which is no key of env")

    # (b)
    ci = stack_keys(root)
    given = set(env) - set(exceptions)
    for name in sorted(given - ci):
        problems.append(f"env.{name}: the environment of CI does not give it")
    for name in sorted(ci - given):
        problems.append(f"CI gives {name}, which is no key of env the stack uses")

    # (c)
    fields = settings_fields(root)
    if not fields:
        problems.append(f"{SETTINGS_FILE}: no field of Settings to check")
    settings = {name for name, _ in fields}
    for name, required in fields:
        if not required:
            problems.append(f"Settings.{name} has a default: every field is required")
        if name not in app_env and name not in MACHINE_SETS:
            problems.append(
                f"Settings needs {name}: not in the environment of the app"
                " service and not set by the machine"
            )
    for name in sorted(app_env - settings):
        if name in READ_ELSEWHERE:
            module, text = READ_ELSEWHERE[name]
            if text not in (root / module).read_text(encoding="utf-8"):
                problems.append(f"{name}: {module} does not read it")
            continue
        problems.append(f"compose gives the app {name}, which nothing reads")

    problems += exception_problems(env, used, settings, exceptions)

    # (d)
    problems += seam_problems(primer, env)
    shown = main_provides(root)
    if shown != list(PROVIDES):
        problems.append(f"{MAIN_FILE} PROVIDES is {shown!r}, not {list(PROVIDES)!r}")

    # (f)
    problems += workflow_problems(root)
    return problems


def check(root: Path) -> int:
    """Print every problem; 1 if there is any."""
    problems = collect(root)
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print(
            "primer.yaml, compose, the environment of CI and Settings agree;"
            f" exceptions: {', '.join(NOT_IN_COMPOSE)}"
        )
    return 1 if problems else 0


def _replace(file: str, old: str, new: str) -> Callable[[Path], None]:
    """A planted change: ``old`` -> ``new`` in ``file``, exactly once."""

    def plant(root: Path) -> None:
        path = root / file
        text = path.read_text(encoding="utf-8")
        if text.count(old) != 1:
            raise ValueError(f"{file}: {old!r} is not there exactly once")
        path.write_text(text.replace(old, new), encoding="utf-8")

    return plant


def _unchanged(_: Path) -> None:
    """No file changed: the defect is in the exceptions given to collect."""


COMPOSE = "docker-compose.yml"

# planted defect -> (the change that plants it in a copy, the exceptions);
# each must be refused.
DEFECTS: dict[str, tuple[Callable[[Path], None], Mapping[str, str]]] = {
    "a key of env no compose file uses": (
        _replace(COMPOSE, "${VELPAY_PROFILE:?}", "fixed"),
        NOT_IN_COMPOSE,
    ),
    "a variable of compose no key of env": (
        _replace(COMPOSE, "${VELPAY_PROFILE:?}", "${VELPAY_PROFILES:?}"),
        NOT_IN_COMPOSE,
    ),
    "the exception of VELPAY_URL removed": (_unchanged, {}),
    "a second name among the exceptions": (
        _unchanged,
        {**NOT_IN_COMPOSE, "POSTGRES_PASSWORD": "planted"},
    ),
    "a second exception, a key no one else names": (
        _replace(
            PRIMER_YAML,
            "  VELPAY_PROFILE:            { source: param }",
            "  VELPAY_PROFILE:            { source: param }\n"
            "  PLANTED_KEY:               { source: minted }",
        ),
        {**NOT_IN_COMPOSE, "PLANTED_KEY": "planted"},
    ),
    "the exception given to compose after all": (
        _replace(
            COMPOSE,
            "      VELPAY_PROFILE: ${VELPAY_PROFILE:?}\n",
            "      VELPAY_PROFILE: ${VELPAY_PROFILE:?}\n      URL: ${VELPAY_URL:?}\n",
        ),
        NOT_IN_COMPOSE,
    ),
    "a key of env CI does not give": (
        _replace(STACK_FILE, '    "VELPAY_PROFILE": "ci",\n', ""),
        NOT_IN_COMPOSE,
    ),
    "CI giving a key env lacks": (
        _replace(
            STACK_FILE,
            '    "VELPAY_PROFILE": "ci",\n',
            '    "VELPAY_PROFILE": "ci",\n    "PLANTED_KEY": "x",\n',
        ),
        NOT_IN_COMPOSE,
    ),
    "a required setting no one sets": (
        _replace(
            SETTINGS_FILE,
            '    profile: str = Field(validation_alias="VELPAY_PROFILE")\n',
            '    profile: str = Field(validation_alias="VELPAY_PROFILE")\n'
            '    planted: str = Field(validation_alias="PLANTED_KEY")\n',
        ),
        NOT_IN_COMPOSE,
    ),
    "a setting with a default": (
        _replace(
            SETTINGS_FILE,
            'profile: str = Field(validation_alias="VELPAY_PROFILE")',
            'profile: str = Field(validation_alias="VELPAY_PROFILE", default="p")',
        ),
        NOT_IN_COMPOSE,
    ),
    "a variable of the app nothing reads": (
        _replace(
            COMPOSE,
            "      VELPAY_PROFILE: ${VELPAY_PROFILE:?}\n",
            "      VELPAY_PROFILE: ${VELPAY_PROFILE:?}\n"
            "      PLANTED: ${VELPAY_PROFILE:?}\n",
        ),
        NOT_IN_COMPOSE,
    ),
    "app.service naming no service": (
        _replace(PRIMER_YAML, "service: app,", "service: api,"),
        NOT_IN_COMPOSE,
    ),
    "test.services naming no service": (
        _replace(PRIMER_YAML, "target: test }", "target: test, services: [redis] }"),
        NOT_IN_COMPOSE,
    ),
    "VELPAY_PRODUCT_ORIGIN removed from requires": (
        _replace(
            PRIMER_YAML,
            "requires: [VELPAY_PUBLIC_URL, VELPAY_PRODUCT_ORIGIN]",
            "requires: [VELPAY_PUBLIC_URL]",
        ),
        NOT_IN_COMPOSE,
    ),
    "VELPAY_URL minted, not an address": (
        _replace(
            PRIMER_YAML,
            "VELPAY_URL:                { source: address }",
            "VELPAY_URL:                { source: minted }",
        ),
        NOT_IN_COMPOSE,
    ),
    "a seam from the product asked instead": (
        _replace(
            PRIMER_YAML,
            "VELPAY_PUBLIC_URL:         { source: seam, from: product }",
            "VELPAY_PUBLIC_URL:         { source: asked }",
        ),
        NOT_IN_COMPOSE,
    ),
    "a seam missing from provides": (
        _replace(
            PRIMER_YAML,
            "provides: [VELPAY_URL, VELPAY_INVOICE_KEY, VELPAY_API_KEY]",
            "provides: [VELPAY_URL, VELPAY_INVOICE_KEY]",
        ),
        NOT_IN_COMPOSE,
    ),
    "/health reporting other seams": (
        _replace(
            MAIN_FILE,
            'PROVIDES = ("VELPAY_URL", "VELPAY_INVOICE_KEY", "VELPAY_API_KEY")',
            'PROVIDES = ("VELPAY_URL", "VELPAY_API_KEY")',
        ),
        NOT_IN_COMPOSE,
    ),
    "a check run without its selftest": (
        _replace(WORKFLOW, "python ci/check_agent_words.py --selftest\n", ""),
        NOT_IN_COMPOSE,
    ),
    "a check run only as a selftest": (
        _replace(WORKFLOW, "run: python ci/check_adapter_imports.py\n", "run: true\n"),
        NOT_IN_COMPOSE,
    ),
}

COPIED = (
    PRIMER_YAML,
    COMPOSE,
    SETTINGS_FILE,
    MAIN_FILE,
    WORKFLOW,
    *(module for module, _ in READ_ELSEWHERE.values()),
)


def _copy(root: Path, copy: Path) -> None:
    for each in (*COPIED, *(f"ci/{p.name}" for p in (root / "ci").glob("check_*.py"))):
        (copy / each).parent.mkdir(parents=True, exist_ok=True)
        (copy / each).write_text((root / each).read_text(encoding="utf-8"))


def selftest(root: Path) -> int:
    """The tree must pass; each planted defect, in a copy, must not."""
    if collect(root):
        print("selftest: the tree itself does not pass", file=sys.stderr)
        return 1
    passed: list[str] = []
    for name, (plant, exceptions) in DEFECTS.items():
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)
            _copy(root, copy)
            before = {p: p.read_bytes() for p in copy.rglob("*") if p.is_file()}
            plant(copy)
            after = {p: p.read_bytes() for p in copy.rglob("*") if p.is_file()}
            if before == after and exceptions is NOT_IN_COMPOSE:
                print(f"selftest: defect {name!r} was not planted", file=sys.stderr)
                return 1
            found = collect(copy, exceptions)
        if found:
            print(f"selftest: {name!r} refused: {found[0]}")
        else:
            passed.append(name)
    for name in passed:
        print(f"selftest: planted defect {name!r} passed", file=sys.stderr)
    return 1 if passed else 0


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python ci/check_config.py")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args(argv)
    return selftest(ROOT) if args.selftest else check(ROOT)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
