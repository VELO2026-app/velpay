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
c) every field of ``Settings`` is required (refusal by default, par0 3) --
   but a variable of ``OPTIONAL`` -- and its variable comes in the
   environment of the ``app`` service in compose, or is one the machine sets
   itself (``MACHINE_SETS``); every variable of the ``app`` service is read
   -- by ``Settings`` or by the module named in ``READ_ELSEWHERE``;
d) the seams have their agreed forms (contract for products 1.2, DM-254):
   ``provides`` and ``requires`` are exactly ``PROVIDES`` and ``REQUIRES``,
   each seam a key of ``env`` with its source, and ``PROVIDES`` of
   app/main.py -- what ``/health`` reports -- is ``provides``;
e) the ``app`` service and every ``test.services`` of a stack are services of
   its compose file;
f) the workflow runs every check of ci/ and its ``--selftest`` (par0 6.6),
   and the command of every ``accepts`` -- once on its own, once as
   ``<command> --selftest``;
g) every workflow checks out another repository only at a tag ``vX.Y.Z``
   (``ref``), never its moving ``main`` or its default branch;
h) tags are made one way only -- the release button (DM-266): no workflow
   but ``release.yml`` runs ``git tag``, ``git push``, ``gh release`` or a
   call of ``git/refs``, nor uses an action of releases or tags; in
   ``release.yml`` the tag is made by exactly one ``POST git/refs`` and the
   release by ``gh release create`` with ``--verify-tag`` only;
i) the probe of compose (``probes/test_compose.py``) gives exactly the
   variables of the compose file it runs: its ``STACK_ENV`` -- read as a
   literal (``ast``), never imported -- has every ``${VAR`` of
   ``docker-compose.yml`` and nothing else (DM-342: a key added everywhere
   but there was lost silently, until the probe of the image ran).

Exceptions to (a) and (c) are named in ``NOT_IN_COMPOSE`` with the reason,
and each is checked to be one: a key of ``env`` with ``source: address``
that neither compose nor ``Settings`` names. An exception that stopped being
one, or a second name added without that form, is a problem.

The variables of ``accepts`` are the second named exception, ``ACCEPTED``:
the path of the product's data the machine gives under ``accepts.<kind>.env``
by its own override (protocol 4.5) -- ``Settings`` reads it, compose does not
give it and ``env`` does not hold it (``S.accepts-env``). Each is checked to
be one: the ``env`` of an ``accepts`` of ``primer.yaml``, read by
``Settings``, in neither compose nor ``env``, and given in the stack job
(``ci/stack-override.yml``) as the machine gives it -- the path
``/primer/data/<kind>`` in the app's environment, mounted there. An
``accepts`` whose variable is not named, or a name with no ``accepts``, is a
problem.

A field of ``Settings`` with a default is the third named exception,
``OPTIONAL``, and only a variable of ``accepts`` can be one: the machine gives
that variable only when the instance's passport gives the package of its
slot (pridem/steps/services.py, ``data_items``). Each is checked to be one:
named with its reason, a field of ``Settings`` that is not required, a
variable of ``ACCEPTED``. A default on any other field is a problem, as it
always was.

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
OVERRIDE = "ci/stack-override.yml"
PROBE_FILE = "probes/test_compose.py"
PROBE_COMPOSE = "docker-compose.yml"
"""The probe of compose and the file it runs (``docker compose -f``)."""
WORKFLOW = ".github/workflows/ci.yml"
WORKFLOWS = ".github/workflows"
RELEASE = ".github/workflows/release.yml"
PACKAGE = ".github/workflows/package.yml"

# (h): what makes a tag or a release, outside the button.
TAGGING = {
    # ``git tag --list`` reads the tags; any other ``git tag`` makes one
    "git tag": re.compile(r"\bgit\s+tag\b(?!\s+(?:--list|-l)\b)"),
    "git push": re.compile(r"\bgit\s+push\b"),
    "gh release": re.compile(r"\bgh\s+release\b"),
    "a call of git/refs": re.compile(r"git/refs?\b"),
    "an action of releases or tags": re.compile(
        r"^\s*-?\s*uses:\s*\S*(release|tag)\S*", re.MULTILINE | re.IGNORECASE
    ),
}
MAKE_TAG = re.compile(r'gh api -X POST "repos/\$GITHUB_REPOSITORY/git/refs"')

# Keys of env no compose file and no Settings carry -> why.
NOT_IN_COMPOSE: Mapping[str, str] = {
    "VELPAY_URL": (
        "source: address -- the machine renders the app's internal address for"
        " the product's seam and reads it back from the env file of the stack;"
        " the app never needs its own address"
    ),
}

# Variables of accepts -> why (the second named exception).
ACCEPTED: Mapping[str, str] = {
    "VELPAY_CONFIG_DIR": (
        "accepts.velpay-config.env -- the machine mounts the product's package"
        " velpay-config in app and gives its path by its own override; a key of"
        " env with that name is refused (S.accepts-env), compose never names it"
    ),
    "VELPAY_PAYMENTS_DIR": (
        "accepts.texts.env -- the machine mounts payments/ of the product's"
        " package of the slot texts (the Brand of the page) in app and gives its"
        " path by its own override; a key of env with that name is refused"
        " (S.accepts-env), compose never names it"
    ),
}

# Variables of accepts Settings may go without -> why (the third named
# exception, (c)).
OPTIONAL: Mapping[str, str] = {
    "VELPAY_PAYMENTS_DIR": (
        "the slot texts is the product's Brand: a passport may give no package"
        " of it, and then the machine gives no variable; with no Brand the page"
        " shows its neutral look -- the owner's decision (TZ 8.3, contract for"
        " products 1.5), not a default of money"
    ),
}

# Where the machine puts the data of a kind in the service's container
# (pridem/steps/services.py, CONTAINER_DATA).
CONTAINER_DATA = "/primer/data"

# A checkout of another repository is pinned by its release tag (par0 3).
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")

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


def probe_keys(root: Path) -> list[str] | None:
    """The keys of ``STACK_ENV`` of the probe of compose, read as a literal
    (importing the probe would need docker); ``None`` when it is not a
    literal dict of strings."""
    tree = ast.parse((root / PROBE_FILE).read_text(encoding="utf-8"))
    for statement in tree.body:
        value: ast.expr | None
        if isinstance(statement, ast.Assign):
            targets, value = statement.targets, statement.value
        elif isinstance(statement, ast.AnnAssign):
            targets, value = [statement.target], statement.value
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == "STACK_ENV" for t in targets):
            continue
        if not isinstance(value, ast.Dict):
            return None
        keys = [
            key.value
            for key in value.keys
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        ]
        return keys if len(keys) == len(value.keys) else None
    return None


def probe_problems(root: Path) -> list[str]:
    """(i): ``STACK_ENV`` of the probe is exactly the variables of the
    compose file it runs."""
    where = f"{PROBE_FILE} STACK_ENV"
    keys = probe_keys(root)
    if keys is None:
        return [f"{where}: no literal dict of the variables to check"]
    if not keys:
        return [f"{where}: no variable to check"]
    compose = _load(root / PROBE_COMPOSE)
    variables = {m.group(1) for s in _strings(compose) for m in VARIABLE.finditer(s)}
    problems = [
        f"{where}: no {name}, a variable of {PROBE_COMPOSE}"
        for name in sorted(variables - set(keys))
    ]
    problems += [
        f"{where}: {name} is no variable of {PROBE_COMPOSE}"
        for name in sorted(set(keys) - variables)
    ]
    return problems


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


def accepts_of(primer: dict[str, object]) -> dict[str, tuple[str, str]]:
    """``accepts`` of primer.yaml: kind -> (its variable, its command)."""
    found: dict[str, tuple[str, str]] = {}
    for kind, raw in _mapping(primer.get("accepts", {}), "accepts").items():
        accepted = _mapping(raw, f"accepts.{kind}")
        found[kind] = (str(accepted.get("env", "")), str(accepted.get("validate", "")))
    return found


def _service(path: Path, name: str) -> dict[str, object]:
    services = _mapping(_load(path).get("services", {}), f"{path.name} services")
    return _mapping(services.get(name, {}), f"{path.name} services.{name}")


def accepted_problems(
    root: Path,
    primer: dict[str, object],
    env: dict[str, object],
    used: set[str],
    app_env: set[str],
    settings: set[str],
    accepted: Mapping[str, str],
) -> list[str]:
    """Each named variable of ``accepts`` is one; each ``accepts`` is named."""
    problems: list[str] = []
    kinds = {variable: kind for kind, (variable, _) in accepts_of(primer).items()}
    override = _service(root / OVERRIDE, "app")
    given = override.get("environment", {})
    given_env = given if isinstance(given, dict) else {}
    volumes = override.get("volumes", [])
    mounted = {
        str(item).split(":")[1]
        for item in (volumes if isinstance(volumes, list) else [])
        if str(item).count(":") >= 1
    }
    for variable in sorted(set(kinds) - set(accepted)):
        problems.append(f"accepts.{kinds[variable]}.env {variable} is not named")
    for variable, reason in accepted.items():
        if not reason:
            problems.append(f"the exception {variable} gives no reason")
        kind = kinds.get(variable)
        if kind is None:
            problems.append(f"the exception {variable} is the env of no accepts")
            continue
        if variable in env:
            problems.append(f"the exception {variable} is a key of env")
        if variable in used or variable in app_env:
            problems.append(f"the exception {variable} is given by compose")
        if variable not in settings:
            problems.append(f"the exception {variable} is read by no Settings")
        path = f"{CONTAINER_DATA}/{kind}"
        if given_env.get(variable) != path:
            problems.append(f"{OVERRIDE}: app does not get {variable}={path}")
        if path not in mounted:
            problems.append(f"{OVERRIDE}: app has nothing mounted at {path}")
    return problems


def workflows(root: Path) -> list[str]:
    """Every workflow of the repository, by its path."""
    return sorted(f"{WORKFLOWS}/{p.name}" for p in (root / WORKFLOWS).glob("*.yml"))


def checkout_problems(root: Path) -> list[str]:
    """(g): every checkout of another repository, in every workflow, names a
    tag."""
    found = workflows(root)
    if not found:
        return [f"{WORKFLOWS}: no workflow to check"]
    problems: list[str] = []
    for path in found:
        problems += _checkouts(root, path)
    return problems


def _checkouts(root: Path, path: str) -> list[str]:
    # YAML 1.1 reads the workflow's key `on` as true: only `jobs` is taken.
    workflow: object = yaml.safe_load((root / path).read_text(encoding="utf-8"))
    jobs = workflow.get("jobs", {}) if isinstance(workflow, dict) else {}
    problems: list[str] = []
    for job_name, raw in _mapping(jobs, "jobs").items():
        steps = _mapping(raw, f"jobs.{job_name}").get("steps", [])
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                continue
            if not str(step.get("uses", "")).startswith("actions/checkout@"):
                continue
            given = step.get("with", {})
            options = given if isinstance(given, dict) else {}
            repository = options.get("repository")
            if repository is None:
                continue
            ref = str(options.get("ref", ""))
            if not TAG.fullmatch(ref):
                problems.append(
                    f"{path}: jobs.{job_name} checks out {repository}"
                    f" at {ref or 'its default branch'!r}, not a tag vX.Y.Z"
                )
    return problems


def tagging_problems(root: Path) -> list[str]:
    """(h): the button makes every tag and release, and only one way."""
    problems: list[str] = []
    if not (root / RELEASE).is_file():
        return [f"{RELEASE}: no release button"]
    for path in workflows(root):
        if path == RELEASE:
            continue
        text = (root / path).read_text(encoding="utf-8")
        for what, pattern in TAGGING.items():
            if pattern.search(text):
                problems.append(f"{path}: {what} -- a tag is made by {RELEASE} alone")
    text = (root / RELEASE).read_text(encoding="utf-8")
    for what in ("git tag", "git push"):
        if TAGGING[what].search(text):
            problems.append(f"{RELEASE}: {what} -- the tag is made by POST git/refs")
    if TAGGING["an action of releases or tags"].search(text):
        problems.append(f"{RELEASE}: an action of releases or tags")
    made = len(MAKE_TAG.findall(text))
    if made != 1:
        problems.append(f"{RELEASE}: {made} POST git/refs, not one")
    creates = [line for line in text.splitlines() if "gh release create" in line]
    if not creates:
        problems.append(f"{RELEASE}: no gh release create")
    for line in creates:
        if "--verify-tag" not in line:
            problems.append(f"{RELEASE}: gh release create without --verify-tag")
    return problems


def accepts_run_problems(root: Path, primer: dict[str, object]) -> list[str]:
    """(f), the part of accepts: the workflow runs each command of
    ``accepts`` on a directory, and the same command with ``--selftest`` --
    the command whole, so two kinds of one program are two runs (DM-261);
    the run of the selftest is not taken for the run of the command."""
    text = (root / WORKFLOW).read_text(encoding="utf-8")
    problems: list[str] = []
    for kind, (_, command) in accepts_of(primer).items():
        head = command.replace("<dir>", "").strip()
        if not head:
            problems.append(f"accepts.{kind}: no validate")
            continue
        if not re.search(re.escape(head) + r" (?!--selftest\b)\S", text):
            problems.append(f"{WORKFLOW}: {head!r} is not run")
        if f"{head} --selftest" not in text:
            problems.append(f"{WORKFLOW}: {head} --selftest is not run")
    return problems


def optional_problems(
    fields: Sequence[tuple[str, bool]],
    accepted: Mapping[str, str],
    optional: Mapping[str, str],
) -> list[str]:
    """Each named optional variable is one: a variable of accepts that
    ``Settings`` reads and does not require."""
    problems: list[str] = []
    required = dict(fields)
    for name, reason in optional.items():
        if not reason:
            problems.append(f"the optional {name} gives no reason")
        if name not in accepted:
            problems.append(f"the optional {name} is no variable of accepts")
        if name not in required:
            problems.append(f"the optional {name} is read by no Settings")
        elif required[name]:
            problems.append(f"the optional {name} is required after all")
    return problems


def collect(
    root: Path,
    exceptions: Mapping[str, str] = NOT_IN_COMPOSE,
    accepted: Mapping[str, str] = ACCEPTED,
    optional: Mapping[str, str] = OPTIONAL,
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
        if not required and name not in optional:
            problems.append(f"Settings.{name} has a default: every field is required")
        if name not in app_env and name not in MACHINE_SETS and name not in accepted:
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
    problems += accepted_problems(root, primer, env, used, app_env, settings, accepted)
    problems += optional_problems(fields, accepted, optional)

    # (d)
    problems += seam_problems(primer, env)
    shown = main_provides(root)
    if shown != list(PROVIDES):
        problems.append(f"{MAIN_FILE} PROVIDES is {shown!r}, not {list(PROVIDES)!r}")

    # (f)
    problems += workflow_problems(root)
    problems += accepts_run_problems(root, primer)

    # (g)
    problems += checkout_problems(root)

    # (i)
    problems += probe_problems(root)

    # (h)
    problems += tagging_problems(root)
    return problems


def check(root: Path) -> int:
    """Print every problem; 1 if there is any."""
    problems = collect(root)
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print(
            "primer.yaml, compose, the environment of CI, the probe of compose"
            " and Settings agree;"
            f" exceptions: {', '.join(NOT_IN_COMPOSE)};"
            f" variables of accepts: {', '.join(ACCEPTED)};"
            f" optional: {', '.join(OPTIONAL)}"
        )
    return 1 if problems else 0


PIN = re.compile(r"^( *)ref: v[0-9]+\.[0-9]+\.[0-9]+\n", re.MULTILINE)
"""The pin of another repository at a tag vX.Y.Z, a line of its own."""


def _repin(file: str, new: str | None) -> Callable[[Path], None]:
    """A planted change of the one pin of ``file`` (``ref: vX.Y.Z``): to
    ``ref: <new>``, or the line taken out with ``None``. The pin is read from
    the file, never written here (DM-320): moving it to the next release of
    the package does not break the selftest; not exactly one pin is an error
    of the selftest itself."""

    def plant(root: Path) -> None:
        path = root / file
        text = path.read_text(encoding="utf-8")
        found = list(PIN.finditer(text))
        if len(found) != 1:
            raise ValueError(f"{file}: not exactly one pin ref: vX.Y.Z")
        pin = found[0]
        line = "" if new is None else f"{pin.group(1)}ref: {new}\n"
        path.write_text(
            text[: pin.start()] + line + text[pin.end() :], encoding="utf-8"
        )

    return plant


def _replace(file: str, old: str, new: str) -> Callable[[Path], None]:
    """A planted change: ``old`` -> ``new`` in ``file``, exactly once."""

    def plant(root: Path) -> None:
        path = root / file
        text = path.read_text(encoding="utf-8")
        if text.count(old) != 1:
            raise ValueError(f"{file}: {old!r} is not there exactly once")
        path.write_text(text.replace(old, new), encoding="utf-8")

    return plant


def _remove_file(file: str) -> Callable[[Path], None]:
    def plant(root: Path) -> None:
        (root / file).unlink()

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

# planted defect of the variables of accepts, the checkouts and the runs of
# accepts -> (the change, the accepted variables, a text the problem holds).
NEW_DEFECTS: dict[str, tuple[Callable[[Path], None], Mapping[str, str], str]] = {
    "the probe of compose without a variable of compose": (
        _replace(PROBE_FILE, '    "VELPAY_CHANNEL_TARIFFS": "{}",\n', ""),
        ACCEPTED,
        "probes/test_compose.py STACK_ENV: no VELPAY_CHANNEL_TARIFFS,"
        " a variable of docker-compose.yml",
    ),
    "the probe of compose with a key compose does not use": (
        _replace(
            PROBE_FILE,
            '    "VELPAY_SERVER_ROLE": "test",\n',
            '    "VELPAY_SERVER_ROLE": "test",\n    "PLANTED_KEY": "x",\n',
        ),
        ACCEPTED,
        "probes/test_compose.py STACK_ENV: PLANTED_KEY is no variable of"
        " docker-compose.yml",
    ),
    "the probe of compose with no STACK_ENV": (
        _replace(PROBE_FILE, "STACK_ENV = {", "STACK_ENVIRONMENT = {"),
        ACCEPTED,
        "probes/test_compose.py STACK_ENV: no literal dict",
    ),
    "Settings reading another variable than accepts gives": (
        _replace(
            SETTINGS_FILE,
            'validation_alias="VELPAY_CONFIG_DIR"',
            'validation_alias="VELPAY_CONFIG_PATH"',
        ),
        ACCEPTED,
        "the exception VELPAY_CONFIG_DIR is read by no Settings",
    ),
    "accepts giving another variable": (
        _replace(PRIMER_YAML, "env: VELPAY_CONFIG_DIR", "env: VELPAY_CONFIG"),
        ACCEPTED,
        "the exception VELPAY_CONFIG_DIR is the env of no accepts",
    ),
    "the variable of accepts a key of env": (
        _replace(
            PRIMER_YAML,
            "  VELPAY_PROFILE:            { source: param }",
            "  VELPAY_PROFILE:            { source: param }\n"
            "  VELPAY_CONFIG_DIR:         { source: param }",
        ),
        ACCEPTED,
        "the exception VELPAY_CONFIG_DIR is a key of env",
    ),
    "the variable of accepts given by compose": (
        _replace(
            COMPOSE,
            "      VELPAY_PROFILE: ${VELPAY_PROFILE:?}\n",
            "      VELPAY_PROFILE: ${VELPAY_PROFILE:?}\n"
            "      VELPAY_CONFIG_DIR: /primer/data/velpay-config\n",
        ),
        ACCEPTED,
        "the exception VELPAY_CONFIG_DIR is given by compose",
    ),
    "the stack job without the package mounted": (
        _replace(
            OVERRIDE,
            "      - ./backend/tests/fixtures/config:/primer/data/velpay-config:ro\n",
            "",
        ),
        ACCEPTED,
        "app has nothing mounted at /primer/data/velpay-config",
    ),
    "the stack job giving another path": (
        _replace(
            OVERRIDE,
            "VELPAY_CONFIG_DIR: /primer/data/velpay-config",
            "VELPAY_CONFIG_DIR: /config",
        ),
        ACCEPTED,
        "app does not get VELPAY_CONFIG_DIR=/primer/data/velpay-config",
    ),
    "the variable of accepts not named": (
        _unchanged,
        {},
        "accepts.velpay-config.env VELPAY_CONFIG_DIR is not named",
    ),
    "a name with no accepts": (
        _unchanged,
        {**ACCEPTED, "POSTGRES_PASSWORD": "planted"},
        "the exception POSTGRES_PASSWORD is the env of no accepts",
    ),
    "another repository checked out at main": (
        _repin(PACKAGE, "main"),
        ACCEPTED,
        "package.yml: jobs.package checks out",
    ),
    "another repository checked out at its default branch": (
        _repin(PACKAGE, None),
        ACCEPTED,
        "at 'its default branch', not a tag vX.Y.Z",
    ),
    "another repository checked out at main by ci.yml": (
        _replace(
            WORKFLOW,
            "      - name: Install from the lock\n        working-directory: backend\n",
            "      - uses: actions/checkout@v7\n"
            "        with:\n"
            "          repository: o/velpay-config\n"
            "          ref: main\n"
            "      - name: Install from the lock\n        working-directory: backend\n",
        ),
        ACCEPTED,
        "ci.yml: jobs.accepts checks out o/velpay-config at 'main'",
    ),
    "git tag in another workflow": (
        _replace(
            PACKAGE, "python -m app.validate --selftest", "git tag v9.9.9; python"
        ),
        ACCEPTED,
        "package.yml: git tag",
    ),
    "git push in another workflow": (
        _replace(
            PACKAGE, "python -m app.validate --selftest", "git push --tags; python"
        ),
        ACCEPTED,
        "package.yml: git push",
    ),
    "gh release in another workflow": (
        _replace(
            ".github/workflows/tag.yml",
            "python .github/release.py tag-check",
            'gh release create "$TAG"; python .github/release.py tag-check',
        ),
        ACCEPTED,
        "tag.yml: gh release",
    ),
    "a call of git/refs in another workflow": (
        _replace(
            ".github/workflows/tag.yml",
            "python .github/release.py tag-check",
            'gh api -X POST "repos/$GITHUB_REPOSITORY/git/refs"; '
            "python .github/release.py tag-check",
        ),
        ACCEPTED,
        "tag.yml: a call of git/refs",
    ),
    "an action of releases in another workflow": (
        _replace(
            PACKAGE,
            "      - uses: actions/setup-python@",
            "      - uses: softprops/action-gh-release@v2\n"
            "      - uses: actions/setup-python@",
        ),
        ACCEPTED,
        "package.yml: an action of releases or tags",
    ),
    "git tag in the button": (
        _replace(
            RELEASE, 'gh api -X POST "repos', 'git tag "$TAG"; gh api -X POST "repos'
        ),
        ACCEPTED,
        "release.yml: git tag",
    ),
    "a release without --verify-tag": (
        _replace(
            RELEASE, 'gh release create "$TAG" --verify-tag', 'gh release create "$TAG"'
        ),
        ACCEPTED,
        "gh release create without --verify-tag",
    ),
    "the tag made twice": (
        _replace(
            RELEASE,
            '          echo "TAG_MADE=1" >> "$GITHUB_ENV"\n',
            '          echo "TAG_MADE=1" >> "$GITHUB_ENV"\n'
            '          gh api -X POST "repos/$GITHUB_REPOSITORY/git/refs" -f x=y\n',
        ),
        ACCEPTED,
        "2 POST git/refs, not one",
    ),
    "the tag not made by POST git/refs": (
        _replace(
            RELEASE,
            'gh api -X POST "repos/$GITHUB_REPOSITORY/git/refs"',
            'gh api -X PATCH "repos/$GITHUB_REPOSITORY/git/refs"',
        ),
        ACCEPTED,
        "0 POST git/refs, not one",
    ),
    "no release button": (
        _remove_file(RELEASE),
        ACCEPTED,
        "no release button",
    ),
    "the command of accepts not run": (
        _replace(
            WORKFLOW,
            "          python -m app.validate velpay-config tests/fixtures/config\n",
            "",
        ),
        ACCEPTED,
        "'python -m app.validate velpay-config' is not run",
    ),
    "the command of accepts run without its selftest": (
        _replace(
            WORKFLOW,
            "          python -m app.validate velpay-config --selftest"
            " tests/fixtures/config\n",
            "",
        ),
        ACCEPTED,
        "python -m app.validate velpay-config --selftest is not run",
    ),
    "the command of accepts.texts not run": (
        _replace(
            WORKFLOW,
            "          python -m app.validate payments tests/fixtures/payments\n",
            "",
        ),
        ACCEPTED,
        "'python -m app.validate payments' is not run",
    ),
    "the command of accepts.texts run without its selftest": (
        _replace(
            WORKFLOW,
            "          python -m app.validate payments --selftest"
            " tests/fixtures/payments\n",
            "",
        ),
        ACCEPTED,
        "python -m app.validate payments --selftest is not run",
    ),
    "the stack job without the Brand mounted": (
        _replace(
            OVERRIDE,
            "      - ./backend/tests/fixtures/payments:/primer/data/texts:ro\n",
            "",
        ),
        ACCEPTED,
        "app has nothing mounted at /primer/data/texts",
    ),
    "the variable of accepts.texts not named": (
        _unchanged,
        {"VELPAY_CONFIG_DIR": ACCEPTED["VELPAY_CONFIG_DIR"]},
        "accepts.texts.env VELPAY_PAYMENTS_DIR is not named",
    ),
}

# planted defect of the optional variables -> (the change, the optional
# variables, a text the problem holds).
OPTIONAL_DEFECTS: dict[str, tuple[Callable[[Path], None], Mapping[str, str], str]] = {
    "the optional variable not named": (
        _unchanged,
        {},
        "Settings.VELPAY_PAYMENTS_DIR has a default: every field is required",
    ),
    "the optional variable required after all": (
        _replace(
            SETTINGS_FILE,
            'default=None, validation_alias="VELPAY_PAYMENTS_DIR"',
            'validation_alias="VELPAY_PAYMENTS_DIR"',
        ),
        OPTIONAL,
        "the optional VELPAY_PAYMENTS_DIR is required after all",
    ),
    "an optional variable not of accepts": (
        _replace(
            SETTINGS_FILE,
            'profile: str = Field(validation_alias="VELPAY_PROFILE")',
            'profile: str = Field(validation_alias="VELPAY_PROFILE", default="p")',
        ),
        {**OPTIONAL, "VELPAY_PROFILE": "planted"},
        "the optional VELPAY_PROFILE is no variable of accepts",
    ),
    "an optional variable read by no Settings": (
        _unchanged,
        {**OPTIONAL, "PLANTED_DIR": "planted"},
        "the optional PLANTED_DIR is read by no Settings",
    ),
    "an optional variable with no reason": (
        _unchanged,
        {"VELPAY_PAYMENTS_DIR": ""},
        "the optional VELPAY_PAYMENTS_DIR gives no reason",
    ),
}

COPIED = (
    PRIMER_YAML,
    COMPOSE,
    PROBE_FILE,
    SETTINGS_FILE,
    MAIN_FILE,
    OVERRIDE,
    *(module for module, _ in READ_ELSEWHERE.values()),
)


def _copy(root: Path, copy: Path) -> None:
    for each in (
        *COPIED,
        *workflows(root),
        *(f"ci/{p.name}" for p in (root / "ci").glob("check_*.py")),
    ):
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
    for name, (plant, accepted, expected) in NEW_DEFECTS.items():
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)
            _copy(root, copy)
            plant(copy)
            found = collect(copy, NOT_IN_COMPOSE, accepted)
        hit = [problem for problem in found if expected in problem]
        if hit:
            print(f"selftest: {name!r} refused: {hit[0]}")
        else:
            passed.append(f"{name} (not refused with {expected!r}: {found})")
    for name, (plant, optional, expected) in OPTIONAL_DEFECTS.items():
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)
            _copy(root, copy)
            plant(copy)
            found = collect(copy, NOT_IN_COMPOSE, ACCEPTED, optional)
        hit = [problem for problem in found if expected in problem]
        if hit:
            print(f"selftest: {name!r} refused: {hit[0]}")
        else:
            passed.append(f"{name} (not refused with {expected!r}: {found})")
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
