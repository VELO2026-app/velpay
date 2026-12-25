"""The stack of velpay, up in CI on throwaway values (DM-254).

    python ci/check_stack.py prepare DIR   throwaway values, DIR/stack.env
    python ci/check_stack.py up DIR        build, migrate, every service healthy
    python ci/check_stack.py check DIR     the running stack answers as a service
    python ci/check_stack.py restart DIR   stop every service, up again, healthy
    python ci/check_stack.py logs DIR      the services' logs (a failed job)
    python ci/check_stack.py down DIR      down, volumes too
    python ci/check_stack.py --selftest    the reading of answers, offline

``prepare`` writes a value for every variable of the stack's compose file --
the environment of CI the keys of ``primer.yaml`` are checked against
(``STACK_KEYS``, read by ci/check_config.py, par0 14). The values are made at
run time for this job only and are never printed.

``check``, on the stack ``up`` made:

* ``app`` answers ``/ready`` with 200;
* ``/health`` is ``ok`` with ``db`` and ``schema`` ok, the service is
  ``velpay``, ``seams.provides`` are its three seams and
  ``requires_satisfied`` is true; ``details.config`` names the profile of
  ``VELPAY_PROFILE`` and a fingerprint ``sha256:<64 hex>`` -- the package the
  override mounts was read (DM-255); ``details.brand`` is the tests' Brand
  the override mounts -- its own skin, a logo, ``pt-br`` and ``uk`` (DM-261)
  -- and no problem: the set of the tests is of the form (DM-292);
* the page is in the image: ``/`` answers 200 with the page, and its files
  ``/page.css``, ``/logic.js``, ``/page.js`` answer 200;
* no throwaway secret of the stack -- the two keys, the connections' secrets,
  the database's password -- is in ``/health``, ``/ready`` or the app's log
  (par0 10, the secrets fence, on the live stack).

The one port the checks reach -- app on the runner's loopback -- comes from
``ci/stack-override.yml``.
"""

import argparse
import http.client
import json
import re
import secrets
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PROJECT = "velpay-ci"
FILES = ("docker-compose.yml", "ci/stack-override.yml")
APP = ("127.0.0.1", 18001)
WAIT_S = "300"

# Minted by the machine on a box: throwaway values of the same form here.
MINTED = ("POSTGRES_PASSWORD", "VELPAY_INVOICE_KEY", "VELPAY_API_KEY")
# The seams from the product, the profile's label, the tariffs of its channels
# (none: the profile ci has no channel, DM-330), the extra origins the page may
# be framed in (none, DM-404), the server's role: invented, of the form the
# machine renders.
PLACES = {
    "VELPAY_PUBLIC_URL": "https://pay.ci.test/",
    "VELPAY_PRODUCT_ORIGIN": "https://ci.test/",
    "VELPAY_PROFILE": "ci",
    "VELPAY_CHANNEL_TARIFFS": "{}",
    "VELPAY_FRAME_ANCESTORS": "[]",
    "VELPAY_SERVER_ROLE": "test",
}
# Asked in the passport: a JSON object by connection identifier.
ASKED = ("VELPAY_CONNECTION_SECRETS",)

STACK_KEYS = frozenset({*MINTED, *PLACES, *ASKED})
"""Every variable ``prepare`` writes: the environment of CI (par0 14)."""

PROVIDES = ["VELPAY_URL", "VELPAY_INVOICE_KEY", "VELPAY_API_KEY"]

FINGERPRINT = re.compile(r"sha256:[0-9a-f]{64}")


def throwaway() -> dict[str, str]:
    """A value for every key of ``STACK_KEYS``, made now."""
    values = {name: secrets.token_urlsafe(32) for name in MINTED}
    values.update(PLACES)
    connections = {"ci-conn": {"secret": secrets.token_urlsafe(32)}}
    values["VELPAY_CONNECTION_SECRETS"] = json.dumps(connections, separators=(",", ":"))
    return values


def env_file(values: dict[str, str]) -> str:
    """The env file compose reads: each value in single quotes, taken as it
    is (no interpolation, the JSON's quotes kept)."""
    for name, value in values.items():
        if "'" in value or "\n" in value:
            raise ValueError(f"{name}: a value with a quote or a line break")
    return "".join(f"{name}='{value}'\n" for name, value in values.items())


def read_env(folder: Path) -> dict[str, str]:
    lines = (folder / "stack.env").read_text("utf-8").splitlines()
    pairs = (line.partition("=")[::2] for line in lines if "=" in line)
    return {name: value.strip("'") for name, value in pairs}


# -- the stack -------------------------------------------------------------


def compose(folder: Path, *args: str) -> list[str]:
    files = [part for name in FILES for part in ("-f", str(ROOT / name))]
    return [
        "docker",
        "compose",
        "-p",
        PROJECT,
        *files,
        "--env-file",
        str(folder / "stack.env"),
        *args,
    ]


def run(command: list[str], capture: bool = False) -> str:
    """Run ``command`` from the repository; a non-zero exit raises."""
    # docker by its name on PATH, as the runner has it; arguments are ours
    done = subprocess.run(  # noqa: S603
        command, cwd=ROOT, check=False, capture_output=capture, text=True
    )
    if done.returncode != 0:
        raise SystemExit(f"{' '.join(command[:6])} ... exited {done.returncode}")
    return done.stdout if capture else ""


def prepare(folder: Path) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    env = folder / "stack.env"
    env.write_text(env_file(throwaway()), "utf-8")
    env.chmod(0o600)
    print(f"throwaway values for the stack in {folder}")
    return 0


# The build arguments the machine gives every build on a box (contract 3
# rule 19; pridem/steps/build.py, build_args): the app's Dockerfile refuses a
# build without them, and compose may not carry them.
BUILD_ARGS = ("PRIMER_RELEASE", "PRIMER_COMMIT")
CI_RELEASE = "ci"


def build_command(folder: Path, commit: str) -> list[str]:
    """``compose build app`` with the build arguments the machine gives."""
    values = {"PRIMER_RELEASE": CI_RELEASE, "PRIMER_COMMIT": commit}
    given = [
        part
        for name in BUILD_ARGS
        for part in ("--build-arg", f"{name}={values[name]}")
    ]
    return compose(folder, "build", *given, "app")


def up(folder: Path) -> int:
    commit = run(["git", "rev-parse", "HEAD"], capture=True).strip()
    run(build_command(folder, commit))
    run(compose(folder, "up", "-d", "--wait", "--wait-timeout", WAIT_S, "postgres"))
    run(
        compose(
            folder, "run", "--rm", "app", "python", "-m", "alembic", "upgrade", "head"
        )
    )
    run(compose(folder, "up", "-d", "--wait", "--wait-timeout", WAIT_S))
    return 0


def restart(folder: Path) -> int:
    run(compose(folder, "stop"))
    run(compose(folder, "up", "-d", "--wait", "--wait-timeout", WAIT_S))
    return 0


def logs(folder: Path) -> int:
    run(compose(folder, "logs", "--no-color", "--tail", "200"))
    return 0


def down(folder: Path) -> int:
    run(compose(folder, "down", "-v", "--remove-orphans"))
    return 0


# -- reading answers -------------------------------------------------------


# What /health says of the tests' Brand, mounted by the override
# (backend/tests/fixtures/payments).
BRAND = {"skin": True, "logo": True, "languages": ["pt-br", "uk"], "problems": 0}

# The page and its files, each answering 200 (DM-261).
PAGE = ("/", "/page.css", "/logic.js", "/page.js")


def health_problems(text: str) -> list[str]:
    """What is wrong with the body of ``/health`` of a healthy velpay."""
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        return ["/health: not JSON"]
    if not isinstance(body, dict):
        return ["/health: not an object"]
    problems: list[str] = []
    expected: dict[str, object] = {
        "service": "velpay",
        "status": "ok",
        "checks": {"db": "ok", "schema": "ok"},
        "seams": {"provides": PROVIDES, "requires_satisfied": True},
        "edition": "core",
        "modules": [],
    }
    for field, value in expected.items():
        if body.get(field) != value:
            problems.append(f"/health {field}: {body.get(field)!r}, not {value!r}")
    if not isinstance(body.get("alembic_head"), str) or not body["alembic_head"]:
        problems.append(f"/health alembic_head: {body.get('alembic_head')!r}")
    details = body.get("details")
    config = details.get("config") if isinstance(details, dict) else None
    brand = details.get("brand") if isinstance(details, dict) else None
    if brand != BRAND:
        problems.append(f"/health details.brand: {brand!r}, not {BRAND!r}")
    if not isinstance(config, dict):
        problems.append(f"/health details.config: {config!r}")
    else:
        if config.get("profile") != PLACES["VELPAY_PROFILE"]:
            problems.append(
                f"/health details.config.profile: {config.get('profile')!r}"
            )
        if not FINGERPRINT.fullmatch(str(config.get("fingerprint"))):
            problems.append(
                f"/health details.config.fingerprint: {config.get('fingerprint')!r}"
            )
    return problems


def leaks(texts: dict[str, str], values: dict[str, str]) -> list[str]:
    """Every secret of ``values`` found in one of ``texts``: the minted ones
    and each connection's secret, not only the JSON as a whole."""
    found: list[str] = []
    hidden = {name: values[name] for name in MINTED}
    connections = json.loads(values["VELPAY_CONNECTION_SECRETS"])
    for connection, inner in connections.items():
        for key, secret in inner.items():
            hidden[f"VELPAY_CONNECTION_SECRETS {connection}.{key}"] = str(secret)
    for where, text in texts.items():
        found += [f"{where} carries {name}" for name, v in hidden.items() if v in text]
    return found


# -- the checks ------------------------------------------------------------


def request(path: str) -> tuple[int, str]:
    connection = http.client.HTTPConnection(*APP, timeout=30)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8", "replace")
    finally:
        connection.close()


def check(folder: Path) -> int:
    problems: list[str] = []
    ready_status, ready = request("/ready")
    if ready_status != 200:
        problems.append(f"app /ready: HTTP {ready_status}")
    health_status, health = request("/health")
    if health_status != 200:
        problems.append(f"app /health: HTTP {health_status}")
    problems += health_problems(health)
    for path in PAGE:
        page_status, page = request(path)
        if page_status != 200:
            problems.append(f"app {path}: HTTP {page_status}")
        elif path == "/" and 'name="velpay-product-origin"' not in page:
            problems.append("app /: not the page")
    log = run(compose(folder, "logs", "--no-color", "app"), capture=True)
    if not log.strip():
        problems.append("app: no log line to look for secrets in")
    problems += leaks(
        {"/health": health, "/ready": ready, "the log": log}, read_env(folder)
    )
    for problem in problems:
        print(problem, file=sys.stderr)
    if not problems:
        print(
            "app: ready, healthy, its seams as declared, its Brand and page,"
            " no secret shown"
        )
    return 1 if problems else 0


# -- selftest --------------------------------------------------------------

GOOD = {
    "service": "velpay",
    "release": "ci",
    "commit": "0" * 40,
    "alembic_head": "0001",
    "uptime_s": 1,
    "status": "ok",
    "checks": {"db": "ok", "schema": "ok"},
    "seams": {"provides": PROVIDES, "requires_satisfied": True},
    "limits": {"max_upload_mb": 1},
    "edition": "core",
    "modules": [],
    "details": {
        "script_head": "0001",
        "config": {"profile": "ci", "fingerprint": "sha256:" + "0" * 64},
        "brand": BRAND,
    },
}


def selftest() -> int:
    """The reading of ``/health`` must take a healthy body and refuse each
    planted defect; the leak check must find each secret; the env file must
    keep the JSON as it is; the build of app must carry its arguments."""
    wrong: list[str] = []
    if health_problems(json.dumps(GOOD)):
        wrong.append(f"a healthy body: {health_problems(json.dumps(GOOD))}")
    refused = {
        "degraded": {**GOOD, "status": "degraded"},
        "db error": {**GOOD, "checks": {"db": "error", "schema": "error"}},
        "another service": {**GOOD, "service": "other"},
        "a seam missing": {
            **GOOD,
            "seams": {"provides": PROVIDES[:2], "requires_satisfied": True},
        },
        "requires unsatisfied": {
            **GOOD,
            "seams": {"provides": PROVIDES, "requires_satisfied": False},
        },
        "no head": {**GOOD, "alembic_head": None},
        "no details": {k: v for k, v in GOOD.items() if k != "details"},
        "another profile": {
            **GOOD,
            "details": {
                "config": {"profile": "p1", "fingerprint": "sha256:" + "0" * 64},
                "brand": BRAND,
            },
        },
        "no Brand taken": {
            **GOOD,
            "details": {
                **GOOD["details"],  # type: ignore[dict-item]
                "brand": {
                    "skin": False,
                    "logo": False,
                    "languages": [],
                    "problems": 0,
                },
            },
        },
        "a Brand with problems": {
            **GOOD,
            "details": {
                **GOOD["details"],  # type: ignore[dict-item]
                "brand": {**BRAND, "problems": 2},
            },
        },
        "a fingerprint of another form": {
            **GOOD,
            "details": {"config": {"profile": "ci", "fingerprint": "0" * 64}},
        },
    }
    for name, body in refused.items():
        if not health_problems(json.dumps(body)):
            wrong.append(f"/health with {name} passed")
    for text in ("not json", "[]"):
        if not health_problems(text):
            wrong.append(f"/health {text!r} passed")

    values = throwaway()
    if set(values) != STACK_KEYS:
        wrong.append("prepare writes another set of keys than STACK_KEYS")
    if leaks({"x": json.dumps(GOOD)}, values):
        wrong.append("a body without a secret leaks")
    secret = json.loads(values["VELPAY_CONNECTION_SECRETS"])["ci-conn"]["secret"]
    for name in (*MINTED, "connection"):
        planted = secret if name == "connection" else values[name]
        if not leaks({"x": f"... {planted} ..."}, values):
            wrong.append(f"{name} in a text not found")

    with_json = env_file(values)
    expected = f"VELPAY_CONNECTION_SECRETS='{values['VELPAY_CONNECTION_SECRETS']}'\n"
    if expected not in with_json:
        wrong.append("the env file changes the JSON of the secrets")
    try:
        env_file({"X": "a'b"})
        wrong.append("a value with a quote went into the env file")
    except ValueError:
        pass

    commit = "0" * 40
    built = build_command(Path("stack"), commit)
    for name, value in (("PRIMER_RELEASE", CI_RELEASE), ("PRIMER_COMMIT", commit)):
        argument = f"{name}={value}"
        if argument not in built or built[built.index(argument) - 1] != "--build-arg":
            wrong.append(f"the build of app without {name}")
    if built[-1] != "app" or "build" not in built:
        wrong.append("the build of something else than app")
    for name in wrong:
        print(f"selftest: {name} came out wrong", file=sys.stderr)
    if not wrong:
        print("selftest: /health, leaks, the env file and the build of app read right")
    return 1 if wrong else 0


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python ci/check_stack.py")
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument(
        "action",
        nargs="?",
        choices=["prepare", "up", "check", "restart", "logs", "down"],
    )
    parser.add_argument("folder", nargs="?", type=Path)
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    if args.action is None or args.folder is None:
        parser.error("an action and a folder")
    actions = {
        "prepare": prepare,
        "up": up,
        "check": check,
        "restart": restart,
        "logs": logs,
        "down": down,
    }
    return actions[args.action](args.folder)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
