"""The release button and the alarm of tags (DM-266): ``.github/release.py``
-- the same file in velpay and velpay-config -- and the form of
``release.yml``, ``tag.yml``, ``package.yml`` and ``ci.yml``.

The judgements are called as the workflows call them (the command line, with
the answers of GitHub and git in files); the expected words are written out.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / ".github" / "release.py"
WORKFLOWS = ROOT / ".github" / "workflows"
A = "a" * 40
B = "b" * 40


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("release_tool", TOOL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release = _load()


def run(*args: str) -> tuple[int, str, str]:
    done = subprocess.run(
        [sys.executable, str(TOOL), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout.strip(), done.stderr.strip()


# -- the closed list ----------------------------------------------------------------


def test_the_manual_releases_are_exactly_the_two_v0_1_0() -> None:
    """Closed (TZ 12.1, DM-255): a tag added here is a defect of this test."""
    assert release.KNOWN_MANUAL == {
        "velpay": {"v0.1.0": "8c7d68c5fcb37829f615895108064708da266c26"},
        "velpay-config": {"v0.1.0": "e4f1baf925cedef255d7d0c7c43e6856e08bc0da"},
    }


def test_the_selftest_passes() -> None:
    code, out, err = run("--selftest")
    assert code == 0, err
    assert out.count("selftest:") >= 30


# -- choose ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "tags", "said"),
    [
        ("0.2.0", "v0.1.0\n", "v0.2.0"),
        ("0.10.0", "v0.9.0\nv0.1.0\n", "v0.10.0"),
        ("1.0.0", "", "v1.0.0"),
        ("0.2.0", "v0.1.0\nnot-a-version\nv0.1.0-rc\n", "v0.2.0"),
    ],
)
def test_choose_names_the_tag(
    tmp_path: Path, version: str, tags: str, said: str
) -> None:
    (tmp_path / "tags").write_text(tags)
    assert run("choose", version, str(tmp_path / "tags")) == (0, said, "")


@pytest.mark.parametrize(
    ("version", "tags", "said"),
    [
        ("0.2", "v0.1.0", "the version '0.2' is not X.Y.Z"),
        ("v0.2.0", "v0.1.0", "the version 'v0.2.0' is not X.Y.Z"),
        ("0.2.0 ", "v0.1.0", "the version '0.2.0 ' is not X.Y.Z"),
        ("0.1.0", "v0.1.0", "v0.1.0 exists: this version is released"),
        ("0.0.9", "v0.1.0", "v0.0.9 is not after v0.1.0"),
        ("0.9.0", "v0.10.0", "v0.9.0 is not after v0.10.0"),
        ("0.3.0", "v0.4.0\nv0.2.0", "v0.3.0 is not after v0.4.0"),
    ],
)
def test_choose_refuses(tmp_path: Path, version: str, tags: str, said: str) -> None:
    (tmp_path / "tags").write_text(tags)
    assert run("choose", version, str(tmp_path / "tags")) == (1, "", said)


# -- ci-green -------------------------------------------------------------------------


def _runs(tmp_path: Path, *runs: tuple[str, str | None, int]) -> str:
    path = tmp_path / "runs.json"
    path.write_text(
        json.dumps(
            {
                "workflow_runs": [
                    {
                        "status": status,
                        "conclusion": conclusion,
                        "run_number": number,
                        "html_url": f"u{number}",
                    }
                    for status, conclusion, number in runs
                ]
            }
        )
    )
    return str(path)


def test_the_newest_green_run_is_green(tmp_path: Path) -> None:
    path = _runs(tmp_path, ("completed", "failure", 1), ("completed", "success", 2))
    assert run("ci-green", path) == (0, "ci.yml on this commit is green: u2", "")


@pytest.mark.parametrize(
    ("runs", "said"),
    [
        ((), "ci.yml has not run on this commit"),
        (
            (("in_progress", None, 2),),
            "ci.yml on this commit is still in_progress: wait (u2)",
        ),
        ((("completed", "failure", 2),), "ci.yml on this commit is failure: u2"),
        (
            (("completed", "success", 1), ("queued", None, 2)),
            "ci.yml on this commit is still queued: wait (u2)",
        ),
        (
            (("completed", "success", 1), ("completed", "cancelled", 2)),
            "ci.yml on this commit is cancelled: u2",
        ),
    ],
)
def test_a_commit_not_green_is_refused(
    tmp_path: Path, runs: tuple[tuple[str, str | None, int], ...], said: str
) -> None:
    assert run("ci-green", _runs(tmp_path, *runs)) == (1, "", said)


# -- notes and tag-state ------------------------------------------------------------


def test_the_body_of_the_release() -> None:
    assert run("notes", "owner/velpay", "v0.2.0", A) == (0, f"velpay v0.2.0 at {A}", "")


@pytest.mark.parametrize(
    ("remote", "state"),
    [
        ("", "new"),
        (f"{A}\trefs/tags/v0.2.0\n", "same"),
        (f"{B}\trefs/tags/v0.2.0\n{A}\trefs/tags/v0.2.0^{{}}\n", "same"),
        (f"{B}\trefs/tags/v0.2.0\n", "moved"),
    ],
)
def test_the_state_of_the_tag(tmp_path: Path, remote: str, state: str) -> None:
    (tmp_path / "remote").write_text(remote)
    assert run("tag-state", "v0.2.0", A, str(tmp_path / "remote")) == (0, state, "")


# -- tag-check ----------------------------------------------------------------------


def _check(
    tmp_path: Path, repository: str, tag: str, sha: str, found: object
) -> tuple[int, str, str]:
    (tmp_path / "remote").write_text(f"{sha}\trefs/tags/{tag}\n")
    release_file = "-"
    if found is not None:
        (tmp_path / "release.json").write_text(json.dumps(found))
        release_file = str(tmp_path / "release.json")
    return run("tag-check", repository, tag, str(tmp_path / "remote"), release_file)


BUTTON = {"author": {"login": "github-actions[bot]"}, "body": f"velpay v0.2.0 at {A}"}


def test_the_button_s_tag_passes(tmp_path: Path) -> None:
    code, out, _ = _check(tmp_path, "o/velpay", "v0.2.0", A, BUTTON)
    assert (code, out) == (0, f"v0.2.0: the button's release, at {A}")


@pytest.mark.parametrize(
    ("tag", "sha", "found", "said"),
    [
        (
            "v0.2.0",
            A,
            None,
            "tag-not-released: v0.2.0 -- a release is made by the button",
        ),
        (
            "v0.2.0",
            A,
            {"author": {"login": "a-person"}, "body": f"velpay v0.2.0 at {A}"},
            "tag-not-by-button: the release of v0.2.0 is by 'a-person'",
        ),
        ("v0.2.0", B, BUTTON, f"tag-moved: v0.2.0 is {B}, its release is {A}"),
        (
            "v0.2.0",
            A,
            {"author": {"login": "github-actions[bot]"}, "body": ""},
            "tag-moved: the release of v0.2.0 names no commit",
        ),
        (
            "v0.1.1",
            A,
            None,
            "tag-not-released: v0.1.1 -- a release is made by the button",
        ),
    ],
)
def test_a_tag_not_of_the_button_is_red(
    tmp_path: Path, tag: str, sha: str, found: object, said: str
) -> None:
    assert _check(tmp_path, "o/velpay", tag, sha, found) == (1, "", said)


@pytest.mark.parametrize(
    ("repository", "sha"),
    [
        ("o/velpay", "8c7d68c5fcb37829f615895108064708da266c26"),
        ("o/velpay-config", "e4f1baf925cedef255d7d0c7c43e6856e08bc0da"),
    ],
)
def test_the_manual_v0_1_0_passes_at_its_commit(
    tmp_path: Path, repository: str, sha: str
) -> None:
    """Even with a release by a person: the closed exception of DM-255."""
    person = {"author": {"login": "a-person"}, "body": ""}
    code, out, _ = _check(tmp_path, repository, "v0.1.0", sha, person)
    assert code == 0
    assert out == f"v0.1.0: a release made by hand before the button (DM-255), at {sha}"


@pytest.mark.parametrize("repository", ["o/velpay", "o/velpay-config"])
def test_the_manual_v0_1_0_moved_is_red(tmp_path: Path, repository: str) -> None:
    code, _, err = _check(tmp_path, repository, "v0.1.0", A, None)
    assert code == 1
    assert err.startswith(f"tag-moved: v0.1.0 is {A}, its release is ")


def test_a_wrong_call_is_2() -> None:
    assert run("nope")[0] == 2


# -- the workflows ------------------------------------------------------------------


def _workflow(name: str) -> dict[object, object]:
    loaded: object = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _jobs(name: str) -> dict[str, dict[str, object]]:
    jobs = _workflow(name)["jobs"]
    assert isinstance(jobs, dict)
    return jobs


def _steps(job: dict[str, object]) -> list[dict[str, object]]:
    steps = job["steps"]
    assert isinstance(steps, list)
    return steps


def test_the_button_runs_by_hand_alone_with_a_version() -> None:
    triggers = _workflow("release.yml")[True]  # YAML 1.1 reads `on` as true
    assert triggers == {
        "workflow_dispatch": {
            "inputs": {
                "version": {
                    "description": "the version to release, X.Y.Z",
                    "required": True,
                    "type": "string",
                }
            }
        }
    }


def test_only_the_job_that_writes_may_write_in_the_environment_release() -> None:
    assert _workflow("release.yml")["permissions"] == {"contents": "read"}
    jobs = _jobs("release.yml")
    assert jobs["choose"]["permissions"] == {"contents": "read", "actions": "read"}
    assert jobs["release"]["permissions"] == {"contents": "write"}
    assert jobs["release"]["environment"] == "release"
    assert "environment" not in jobs["choose"]


@pytest.mark.parametrize("name", ["release.yml", "tag.yml", "package.yml"])
def test_no_checkout_keeps_the_token(name: str) -> None:
    for job in _jobs(name).values():
        for step in _steps(job):
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                given = step.get("with")
                assert isinstance(given, dict)
                assert given.get("persist-credentials") is False


def test_the_alarm_runs_on_pushed_tags_v() -> None:
    assert _workflow("tag.yml")[True] == {"push": {"tags": ["v*"]}}
    assert _jobs("tag.yml")["tag"]["permissions"] == {"contents": "read"}


def test_the_gate_of_the_button_checks_out_no_other_repository() -> None:
    """ci.yml -- what the button reads -- depends on no tag of velpay-config;
    the published package is package.yml's, an alarm (DM-266)."""
    for job in _jobs("ci.yml").values():
        for step in _steps(job):
            given = step.get("with")
            assert not (isinstance(given, dict) and "repository" in given)
    others = [
        step
        for job in _jobs("package.yml").values()
        for step in _steps(job)
        if isinstance(step.get("with"), dict) and "repository" in step["with"]  # type: ignore[operator]
    ]
    assert len(others) == 1


def test_the_selftest_of_the_tool_runs_in_ci() -> None:
    text = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "python .github/release.py --selftest" in text
    assert "../.github" in text


def test_the_button_refuses_a_run_off_main_or_not_by_hand() -> None:
    """The first lines of choose, before any call (read as text: the shell of
    a workflow runs on GitHub alone)."""
    steps = _steps(_jobs("release.yml")["choose"])
    shell = next(str(s["run"]) for s in steps if s.get("id") == "choose")
    lines = shell.splitlines()
    assert lines[0] == 'if [ "$GITHUB_EVENT_NAME" != workflow_dispatch ]; then'
    assert lines[4] == 'if [ "$GITHUB_REF" != "refs/heads/main" ]; then'
    assert lines.index("  exit 1") < shell.splitlines().index(
        'git tag --list "v*" > "$RUNNER_TEMP/tags"'
    )
