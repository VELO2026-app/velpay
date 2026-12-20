"""The configuration at the start and before a deploy (DM-255): a package of
a wrong form, a label it does not hold or a missing secret stops the start
and ``/ready`` is never green; the command of ``accepts.velpay-config`` reads
the package with nothing of the instance but its path; the registry finds the
adapters by walking its package and names none."""

import json
import logging
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
import yaml

from app.agents.interface import AgentType
from app.agents.registry import discover, find
from app.configuration.loader import ConfigError
from app.main import create_app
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
    tmp_path: Path, test_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Changed by DM-327 (was: a missing secret stops the build): a fault of
    one connection never takes the instance down (TZ 10.4) -- the app is
    built, ``c2`` with no key is ``no_secret``, ``c1`` works; the extra
    ``zz`` and the missing ``c2`` are lines ``error`` and
    ``details.secrets``; no value of a key anywhere."""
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
        for client in client_for(create_app(settings, test_url, AGENTS)):
            details = client.get("/health").json()["details"]
    assert details["secrets"] == {
        "unreadable": False,
        "extra": ["zz"],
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
        ("ERROR", "secrets.extra", {"connection": "zz"}),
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


# -- the registry ----------------------------------------------------------------


def test_this_build_has_one_adapter() -> None:
    """Changed by DM-262: the build had no adapter; it has the first one
    now, of the registry's form -- named as its package, its words read."""
    found = discover()
    assert len(found) == 1
    ((name, known),) = found.items()
    assert known.agent.name == name
    assert known.words


TEMPLATE = """
from pydantic import BaseModel
from app.agents.interface import AgentType

class P(BaseModel):
    pass

AGENT_TYPE = AgentType(
    name={name!r}, params=P, secrets=P, methods=frozenset({{"m"}}),
    external_hosts={hosts}, factory=lambda connection, client: None,
    person_fields={person}, dropped_fields={dropped},
)
"""


HOSTS = 'frozenset({"pay.zz-agent.example"})'
PERSON = 'frozenset({"zzmail"})'
DROPPED = 'frozenset({"zztoken"})'
ADAPTER = TEMPLATE.replace("{person}", PERSON.replace("{", "{{").replace("}", "}}"))
ADAPTER = ADAPTER.replace("{dropped}", DROPPED.replace("{", "{{").replace("}", "}}"))
"""An adapter of the form: its lists of fields declared (DM-321)."""


def _package(root: Path, package: str, name: str, body: str, words: str | None) -> None:
    folder = root / package / name
    folder.mkdir(parents=True)
    (root / package / "__init__.py").write_text("", encoding="utf-8")
    (folder / "__init__.py").write_text(body, encoding="utf-8")
    if words is not None:
        (folder / "words.txt").write_text(words, encoding="utf-8")


def test_the_registry_finds_an_adapter_by_walking_its_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pair of ``test_this_build_has_no_adapter``: a package of the form is
    found, with its words, by no name written in the registry."""
    monkeypatch.syspath_prepend(str(tmp_path))
    _package(
        tmp_path,
        "zzfound",
        "zzone",
        ADAPTER.format(hosts=HOSTS, name="zzone"),
        "ZzOne  # the name\nzzterm\n",
    )
    (tmp_path / "zzfound" / "plain.py").write_text("", encoding="utf-8")
    found = find([str(tmp_path / "zzfound")], "zzfound")
    assert list(found) == ["zzone"]
    assert isinstance(found["zzone"].agent, AgentType)
    assert found["zzone"].words == frozenset({"zzone", "zzterm"})


@pytest.mark.parametrize(
    ("body", "words", "problem"),
    [
        ("", "w\n", "no AGENT_TYPE"),
        (
            ADAPTER.format(hosts=HOSTS, name="other"),
            "w\n",
            "AGENT_TYPE is named 'other'",
        ),
        (ADAPTER.format(hosts=HOSTS, name="{n}"), None, "no words.txt"),
        (
            ADAPTER.format(hosts=HOSTS, name="{n}"),
            "# none\n\n",
            "words.txt has no word",
        ),
    ],
)
def test_a_package_half_declared_stops_the_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    words: str | None,
    problem: str,
) -> None:
    package = "zzbad_" + re.sub(r"\W", "", problem).lower()
    monkeypatch.syspath_prepend(str(tmp_path))
    _package(tmp_path, package, "zztwo", body.replace("{n}", "zztwo"), words)
    with pytest.raises(RuntimeError, match=problem):
        find([str(tmp_path / package)], package)


@pytest.mark.parametrize(
    ("person", "dropped", "problem"),
    [
        ('{"zzmail"}', DROPPED, "are not sets of names"),
        (PERSON, '["zztoken"]', "are not sets of names"),
        ('frozenset({""})', DROPPED, "are not sets of names"),
        (PERSON, "frozenset({1})", "are not sets of names"),
        (
            'frozenset({"zzmail", "zztoken"})',
            DROPPED,
            "both in person_fields and in dropped_fields",
        ),
    ],
)
def test_the_lists_of_fields_are_sets_of_names_apart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    person: str,
    dropped: str,
    problem: str,
) -> None:
    """DM-321: what the boundary takes out of a raw body is declared by the
    adapter as two frozensets of non-empty names with no name in both -- a
    list of another form stops the start, never a guess."""
    package = "zzfields_" + re.sub(r"\W", "", person + dropped)
    monkeypatch.syspath_prepend(str(tmp_path))
    body = TEMPLATE.format(hosts=HOSTS, name="zzthree", person=person, dropped=dropped)
    _package(tmp_path, package, "zzthree", body, "w\n")
    with pytest.raises(RuntimeError, match=problem):
        find([str(tmp_path / package)], package)


def test_empty_lists_of_fields_are_of_the_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pair: an agent with no field of a person says so, explicitly."""
    monkeypatch.syspath_prepend(str(tmp_path))
    body = TEMPLATE.format(
        hosts=HOSTS, name="zzfour", person="frozenset()", dropped="frozenset()"
    )
    _package(tmp_path, "zzempty", "zzfour", body, "w\n")
    found = find([str(tmp_path / "zzempty")], "zzempty")
    assert found["zzfour"].agent.person_fields == frozenset()
    assert found["zzfour"].agent.dropped_fields == frozenset()
