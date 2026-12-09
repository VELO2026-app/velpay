"""The version of the package is never a release's (DM-270).

velpay is no published package: its release is the button's tag, and
/health has it from PRIMER_RELEASE. ``backend/pyproject.toml`` carries
``version = "0.0.0"``, and the button's ``choose`` (.github/release.py)
refuses a repository where any ``pyproject.toml`` git tracks carries
another -- so no version can disagree with the tag. Here: the repository's
own file, and ``choose`` run whole in a throwaway git repository.
"""

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / ".github" / "release.py"
PROJECT = '[project]\nname = "p"\nversion = "{}"\n'


def test_the_package_of_velpay_carries_0_0_0() -> None:
    found = tomllib.loads((ROOT / "backend" / "pyproject.toml").read_text())
    assert found["project"]["version"] == "0.0.0"


def git(where: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=where,
        check=True,
        capture_output=True,
    )


def choose(where: Path, files: dict[str, str]) -> subprocess.CompletedProcess[str]:
    git(where, "init", "-q")
    for name, text in files.items():
        (where / name).parent.mkdir(parents=True, exist_ok=True)
        (where / name).write_text(text)
    git(where, "add", "-A")
    (where / "tags").write_text("v0.1.0\nv0.3.0\n")
    return subprocess.run(
        [sys.executable, str(TOOL), "choose", "0.4.0", "tags"],
        cwd=where,
        capture_output=True,
        text=True,
    )


def test_choose_takes_0_0_0(tmp_path: Path) -> None:
    done = choose(tmp_path, {"backend/pyproject.toml": PROJECT.format("0.0.0")})
    assert (done.returncode, done.stdout) == (0, "v0.4.0\n")


def test_choose_takes_a_repository_with_no_pyproject(tmp_path: Path) -> None:
    """velpay-config: nothing to refuse."""
    done = choose(tmp_path, {"primer-package.yaml": 'schema: 1\ncontract: "1.0"\n'})
    assert (done.returncode, done.stdout) == (0, "v0.4.0\n")


@pytest.mark.parametrize("version", ["0.1.0", "0.4.0"])
def test_choose_refuses_a_version_of_a_release(tmp_path: Path, version: str) -> None:
    """Even the version being released: the tag alone names it."""
    done = choose(tmp_path, {"backend/pyproject.toml": PROJECT.format(version)})
    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr == (
        "the release is the tag, a package names no version:"
        f" backend/pyproject.toml carries the version '{version}', not 0.0.0\n"
    )


def test_choose_reads_only_what_git_tracks(tmp_path: Path) -> None:
    """A file git does not track (a virtual environment, say) is not the
    repository's."""
    done = choose(tmp_path, {"pyproject.toml": PROJECT.format("0.0.0")})
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "pyproject.toml").write_text(PROJECT.format("9.9.9"))
    again = subprocess.run(
        [sys.executable, str(TOOL), "choose", "0.4.0", "tags"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert done.returncode == again.returncode == 0
