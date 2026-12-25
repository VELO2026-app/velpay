"""The configuration at the start and before a deploy (DM-255): a package of
a wrong form, a label it does not hold or a missing secret stops the start
and ``/ready`` is never green; the command of ``accepts.velpay-config`` reads
the package with nothing of the instance but its path; the types of agents are
the package's (DM-371)."""

import json
import logging
import os
import shlex
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import yaml

from app.agents.interface import AgentType
from app.configuration.loader import ConfigError, read_set
from app.main import create_app
from app.reconcile import Reconciler
from tests.agent_data import agent_document, write_agent
from tests.conftest import (
    BACKEND,
    CONFIG_SET,
    MARKER,
    TEST_ENV,
    client_for,
    make_settings,
    package_tariffs,
)
from tests.fakes import AGENTS, channel, connection, profile, write_set

ROOT = BACKEND.parent

# -- the start -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("changed", "problem"),
    [
        ({"VELPAY_CONFIG_DIR": "/nonexistent/velpay-config"}, "no such directory"),
        ({"VELPAY_PROFILE": "p9"}, "VELPAY_PROFILE: no profile 'p9'"),
    ],
)
def test_the_app_is_not_built_on_a_refused_configuration(
    changed: dict[str, str], problem: str, test_url: str
) -> None:
    """Pair: the tests' settings build it (every test of the app)."""
    settings = make_settings({**TEST_ENV, **changed})
    with pytest.raises(ConfigError) as caught:
        create_app(settings, test_url)
    assert any(problem in line for line in caught.value.problems)


def test_an_empty_directory_is_no_configuration(tmp_path: Path, test_url: str) -> None:
    """Twin EMPTY apart from the missing directory: no default set."""
    settings = make_settings({**TEST_ENV, "VELPAY_CONFIG_DIR": str(tmp_path)})
    with pytest.raises(ConfigError) as caught:
        create_app(settings, test_url)
    assert "connections.yaml: no such file" in caught.value.problems


def test_the_app_takes_the_agents_it_is_given(tmp_path: Path, test_url: str) -> None:
    """With an agent known, a profile with a channel builds the app; the same
    package with the build's agents (none) does not."""
    write_set(tmp_path, {"c1": connection()}, {"p1": profile(channel())})
    secrets = json.dumps({"c1": {"key": f"{MARKER}-c1"}})
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(tmp_path),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(tmp_path),
            "VELPAY_CONNECTION_SECRETS": secrets,
        }
    )
    assert create_app(settings, test_url, AGENTS) is not None
    with pytest.raises(ConfigError):
        create_app(settings, test_url)


def test_a_missing_secret_takes_down_its_connection_alone(
    tmp_path: Path,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Changed by DM-327 (was: a missing secret stops the build): a fault of
    one connection never takes the instance down (TZ 10.4) -- the app is
    built, ``c2`` with no key is ``no_secret``, ``c1`` works; the extra
    ``zz`` and the missing ``c2`` are lines ``error`` and
    ``details.secrets``; no value of a key anywhere.

    Changed by DM-403: the database is its own, clean, and ``/health`` is read
    after the first step of the reconciliation. On a database left by other
    tests that step asked the agent of their payments, and whether it came
    before the end of the test was a race.

    Changed by DM-409: ``zz``, no connection of the package, is counted."""
    stepped = threading.Event()
    step = Reconciler.step

    async def told(self: Reconciler, own: bool = True) -> None:
        await step(self, own)
        stepped.set()

    monkeypatch.setattr(Reconciler, "step", told)
    write_set(
        tmp_path,
        {"c1": connection(), "c2": connection()},
        {
            "p1": profile(
                channel(), channel(id="qr", kind="qr", connection="c2", method="m-qr")
            )
        },
    )
    secrets = json.dumps({"c1": {"key": f"{MARKER}-c1"}, "zz": {"k": f"{MARKER}-z"}})
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(tmp_path),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(tmp_path),
            "VELPAY_CONNECTION_SECRETS": secrets,
        }
    )
    with caplog.at_level(logging.INFO):
        for client in client_for(create_app(settings, migrated_db, AGENTS)):
            assert stepped.wait(10), "no step of the reconciliation"
            details = client.get("/health").json()["details"]
    assert details["secrets"] == {
        "unreadable": False,
        "extra": [],
        "unnamed": 1,
        "missing": ["c2"],
        "malformed": [],
    }
    assert details["connections"] == {
        "c1": {"state": "healthy", "failures": 0},
        "c2": {"state": "no_secret", "failures": 0},
    }
    events = [
        (r.levelname, getattr(r, "event", ""), r.ctx)  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", "").startswith("secrets.")
    ]
    assert events == [
        ("ERROR", "secrets.extra_unnamed", {"count": 1}),
        ("ERROR", "secrets.missing", {"connection": "c2"}),
    ]
    assert not [
        r for r in caplog.records if getattr(r, "event", "") == "config.refused"
    ]
    assert MARKER not in caplog.text
    assert MARKER not in json.dumps(details)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def _serve(
    env_changes: dict[str, str], database_url: str
) -> tuple[int | None, bool, str]:
    """Run the image's server command; (its exit code, whether /ready ever
    answered 200, its stdout)."""
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
    env.update(TEST_ENV, DATABASE_URL=database_url, **env_changes)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "--factory",
            "app.main:create_app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-config",
            "logging.json",
        ],
        cwd=BACKEND,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    ready = False
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                ready = httpx.get(
                    f"http://127.0.0.1:{port}/ready", timeout=1
                ).is_success
                if ready:
                    break
            except httpx.TransportError:
                time.sleep(0.1)
    finally:
        if proc.poll() is None:
            proc.terminate()
        out, _ = proc.communicate(timeout=20)
    return proc.returncode, ready, out


def test_the_server_does_not_start_on_a_refused_label(migrated_db: str) -> None:
    """``/ready`` is never green: the server exits, naming the problem in its
    JSON log, with no secret in it. Pair: the tests' label serves ``/ready``."""
    code, ready, out = _serve({"VELPAY_PROFILE": "p9"}, migrated_db)
    assert not ready
    assert code not in (None, 0)
    events = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    refused = [e for e in events if e.get("event") == "config.refused"]
    assert refused[0]["ctx"]["problems"] == [
        "VELPAY_PROFILE: no profile 'p9' in the package"
    ]
    assert MARKER not in out

    code, ready, _ = _serve({}, migrated_db)
    assert ready


# -- the command of accepts ------------------------------------------------------


def _accepts() -> dict[str, object]:
    primer = yaml.safe_load((ROOT / "primer.yaml").read_text(encoding="utf-8"))
    accepted: dict[str, object] = primer["accepts"]["velpay-config"]
    return accepted


def _run_validate(directory: Path) -> subprocess.CompletedProcess[str]:
    """The command of ``accepts.velpay-config``, ``<dir>`` replaced, as the
    machine runs it: nothing of the instance in the environment but the path
    under the variable of ``accepts``."""
    accepted = _accepts()
    command = shlex.split(str(accepted["validate"]).replace("<dir>", str(directory)))
    assert command[0] == "python"
    env = {"PATH": os.environ["PATH"], str(accepted["env"]): str(directory)}
    return subprocess.run(
        [sys.executable, *command[1:]],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def test_accepts_names_the_command_the_service_and_the_variable() -> None:
    assert _accepts() == {
        "validate": "python -m app.validate velpay-config <dir>",
        "env": "VELPAY_CONFIG_DIR",
        "services": ["app"],
    }


def test_the_command_passes_the_tests_package_with_no_environment() -> None:
    done = _run_validate(CONFIG_SET)
    assert done.returncode == 0, done.stderr
    assert done.stdout == (
        "velpay-config: 0 connections, 2 profiles (ci, p1): the form is right\n"
    )


def test_the_command_refuses_a_wrong_package_with_every_problem(
    tmp_path: Path,
) -> None:
    # Changed by DM-330: the second problem is a kind off the list -- the
    # limits are no field of the package's channel any more.
    write_set(tmp_path, profiles={"p1": profile(channel(kind="cash"))})
    (tmp_path / "stray").write_text("", encoding="utf-8")
    done = _run_validate(tmp_path)
    assert done.returncode == 1
    lines = done.stderr.splitlines()
    assert "velpay-config: stray: not a file of the package" in lines
    assert any("channels.0.kind" in line for line in lines)
    assert done.stdout == ""


def test_the_command_refuses_no_directory(tmp_path: Path) -> None:
    done = _run_validate(tmp_path / "none")
    assert done.returncode == 1
    assert done.stderr == f"velpay-config: {tmp_path / 'none'}: no such directory\n"


@pytest.mark.parametrize("base", [None, CONFIG_SET])
def test_the_selftest_of_the_command_refuses_each_defect(base: Path | None) -> None:
    argv = ["--selftest"] if base is None else ["--selftest", str(base)]
    done = subprocess.run(
        [sys.executable, "-m", "app.validate", *argv],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.count(" refused: ") >= 20


# -- the types of agents ---------------------------------------------------------


def test_this_build_has_no_agent_and_a_package_brings_its_own(tmp_path: Path) -> None:
    """Changed by DM-371 (was: the build has one adapter): no type of an agent
    is in velpay; one is the file of the package, named by it, its words
    read."""
    assert read_set(write_set(tmp_path / "none"), {}).agents == {}
    found = read_set(write_agent(write_set(tmp_path / "one")), {}).agents
    assert list(found) == ["zzpay"]
    assert isinstance(found["zzpay"].agent, AgentType)
    assert found["zzpay"].agent.name == "zzpay"
    assert found["zzpay"].words == frozenset({"zzpay", "zzterm"})


@pytest.mark.parametrize(
    ("field", "value", "problem"),
    [
        ("words", None, "words: Field required"),
        ("words", [], "words: List should have at least 1 item"),
        ("person_fields", None, "person_fields: Field required"),
        ("dropped_fields", None, "dropped_fields: Field required"),
        ("person_fields", [""], "person_fields.0: String should have at least 1"),
        ("dropped_fields", [1], "dropped_fields.0: Input should be a valid string"),
        ("person_fields", {"zzmail": 1}, "person_fields: Input should be a valid list"),
        ("person_fields", ["zztoken"], "both in person_fields and in dropped_fields"),
    ],
)
def test_the_words_and_the_lists_of_fields_are_declared(
    tmp_path: Path, field: str, value: object, problem: str
) -> None:
    """Changed by DM-371 (was: of an adapter's package): what the boundary
    takes out of a raw body (DM-321) and the agent's words are the data's --
    missing, or of another form, the package is refused."""
    document = agent_document()
    if value is None:
        del document[field]
    else:
        document[field] = value
    root = write_agent(write_set(tmp_path), document)
    with pytest.raises(ConfigError) as refused:
        read_set(root, {})
    (found,) = refused.value.problems
    assert problem in found


def test_empty_lists_of_fields_are_of_the_form(tmp_path: Path) -> None:
    """The pair: an agent with no field of a person says so, explicitly."""
    document = {**agent_document(), "person_fields": [], "dropped_fields": []}
    found = read_set(write_agent(write_set(tmp_path), document), {}).agents
    assert found["zzpay"].agent.person_fields == frozenset()
    assert found["zzpay"].agent.dropped_fields == frozenset()
