"""The judgements of the release button and of the alarm of tags (DM-266).

The same file, byte for byte, in velpay and in velpay-config: both are
released by the button alone (TZ 12.1). The workflows ask GitHub and git --
``gh api``, ``git ls-remote`` -- into files; this module only reads those
files and answers, so every judgement is tested without a network.

    python .github/release.py choose <version> <tags-file>
        the tag vX.Y.Z of a version X.Y.Z: of its form, not a tag yet, after
        the last tag vX.Y.Z of the repository (the tags one per line); and
        every pyproject.toml git tracks carries the version 0.0.0 -- the
        release is the tag, nothing else names one (DM-270)
    python .github/release.py ci-green <runs.json>
        the newest run (by run_number) of ci.yml on the commit -- the answer
        of GET actions/workflows/ci.yml/runs?head_sha=<sha>&event=push --
        finished success; a run going on, failed or none is a refusal
    python .github/release.py notes <repository> <tag> <sha>
        the body of the release: "<name> <tag> at <sha>", the line the alarm
        reads back
    python .github/release.py tag-state <tag> <sha> <ls-remote-file>
        new / same / moved: what the remote says of refs/tags/<tag> against
        the release's commit -- the button deletes a tag of a failed release
        only when it is still the one it made (same)
    python .github/release.py tag-check <repository> <tag> <ls-remote> <release|->
        the alarm of a pushed tag (tag.yml): a tag of the button has a
        release by github-actions[bot] whose body names the tag's commit;
        no release -- tag-not-released; a release by a person --
        tag-not-by-button; another commit -- tag-moved. The manual releases
        made before the button (KNOWN_MANUAL) pass at their commit only.
    python .github/release.py --selftest
        every planted case answers as it must

The version of a package is never a release's: velpay is no published
package, its release is the tag and /health has it from PRIMER_RELEASE. So a
``[project]`` of a ``pyproject.toml`` carries ``version = "0.0.0"`` and no
other, and ``choose`` refuses a repository where one does not -- the class
"a version that disagrees with the tag" closed by having none to disagree
(DM-270). The files are the ones ``git ls-files`` names; a repository with
none (velpay-config) has nothing to refuse.

A tag made by the button with the job's token starts no workflow (GitHub:
events made with GITHUB_TOKEN create no workflow run but workflow_dispatch
and repository_dispatch): tag.yml sees only tags made otherwise.
"""

import json
import re
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Final

VERSION: Final = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
TAG: Final = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
SHA: Final = re.compile(r"[0-9a-f]{40}")
BOT: Final = "github-actions[bot]"
UNRELEASED: Final = "0.0.0"
"""The one version a ``pyproject.toml`` carries: no release's (DM-270)."""

KNOWN_MANUAL: Final[Mapping[str, Mapping[str, str]]] = {
    "velpay": {"v0.1.0": "8c7d68c5fcb37829f615895108064708da266c26"},
    "velpay-config": {"v0.1.0": "e4f1baf925cedef255d7d0c7c43e6856e08bc0da"},
}
"""The releases made by hand before the button, by repository: the tag and
its commit. The owner allowed them before the button existed (DM-255); the
list is closed -- no tag is ever added (TZ 12.1). A listed tag passes the
alarm at its commit only: moved, it is tag-moved like any other."""


class RefusalError(Exception):
    """A judgement that says no, with its reason."""


def _parts(tag: str) -> tuple[int, int, int]:
    major, minor, patch = tag.removeprefix("v").split(".")
    return int(major), int(minor), int(patch)


def choose(version: str, tags: list[str]) -> str:
    """The tag of ``version``; ``RefusalError`` before anything is made."""
    if not VERSION.fullmatch(version):
        raise RefusalError(f"the version {version!r} is not X.Y.Z")
    tag = f"v{version}"
    if tag in tags:
        raise RefusalError(f"{tag} exists: this version is released")
    released = [each for each in tags if TAG.fullmatch(each)]
    if released:
        last = max(released, key=_parts)
        if _parts(tag) <= _parts(last):
            raise RefusalError(f"{tag} is not after {last}")
    return tag


def package_versions(found: Mapping[str, str]) -> None:
    """Every ``pyproject.toml`` (its path -> its text) with a ``[project]``
    carries the version ``UNRELEASED``; ``RefusalError`` names each that
    does not -- another version, a dynamic one, none, or not TOML."""
    wrong: list[str] = []
    for path, text in sorted(found.items()):
        try:
            project = tomllib.loads(text).get("project")
        except tomllib.TOMLDecodeError as error:
            wrong.append(f"{path} is not TOML ({error})")
            continue
        if project is None:
            continue
        version = project.get("version") if isinstance(project, dict) else None
        if version != UNRELEASED:
            wrong.append(f"{path} carries the version {version!r}, not {UNRELEASED}")
    if wrong:
        raise RefusalError(
            "the release is the tag, a package names no version: " + "; ".join(wrong)
        )


def tracked_pyprojects() -> dict[str, str]:
    """Every ``pyproject.toml`` git tracks in the repository here, by path."""
    git = shutil.which("git")
    if git is None:
        raise RefusalError("no git to name the files of the repository")
    listed = subprocess.run(  # noqa: S603 -- git found by which, fixed arguments
        [git, "ls-files", "-z", "--", ":(glob)**/pyproject.toml"],
        capture_output=True,
        check=True,
        text=True,
    ).stdout
    names = [name for name in listed.split("\0") if name]
    return {name: Path(name).read_text(encoding="utf-8") for name in names}


def ci_green(answer: object) -> str:
    """What to say of a green newest run; ``RefusalError`` otherwise."""
    runs = answer.get("workflow_runs") if isinstance(answer, dict) else None
    found = (
        [run for run in runs if isinstance(run, dict)] if isinstance(runs, list) else []
    )
    if not found:
        raise RefusalError("ci.yml has not run on this commit")
    last = max(found, key=lambda run: int(run.get("run_number", 0)))
    url = last.get("html_url", "")
    if last.get("status") != "completed":
        raise RefusalError(
            f"ci.yml on this commit is still {last.get('status')}: wait ({url})"
        )
    if last.get("conclusion") != "success":
        raise RefusalError(f"ci.yml on this commit is {last.get('conclusion')}: {url}")
    return f"ci.yml on this commit is green: {url}"


def notes(repository: str, tag: str, sha: str) -> str:
    """The body of the button's release."""
    name = repository.rsplit("/", 1)[-1]
    if not TAG.fullmatch(tag) or not SHA.fullmatch(sha):
        raise RefusalError(f"no release of {tag!r} at {sha!r}")
    return f"{name} {tag} at {sha}"


def tag_commit(remote: str, tag: str) -> str | None:
    """The commit ``refs/tags/<tag>`` names in the lines of ``git ls-remote``
    -- peeled when the tag is annotated; ``None`` -- no such tag."""
    found: dict[str, str] = {}
    for line in remote.splitlines():
        sha, sep, name = line.partition("\t")
        if sep:
            found[name.strip()] = sha.strip()
    ref = f"refs/tags/{tag}"
    return found.get(f"{ref}^{{}}") or found.get(ref)


def tag_state(tag: str, sha: str, remote: str) -> str:
    """``new``, ``same`` or ``moved``."""
    found = tag_commit(remote, tag)
    if found is None:
        return "new"
    return "same" if found == sha else "moved"


def tag_check(repository: str, tag: str, remote: str, release: object) -> str:
    """What to say of a pushed tag that is a release's; ``RefusalError`` otherwise."""
    name = repository.rsplit("/", 1)[-1]
    found = tag_commit(remote, tag)
    if found is None:
        raise RefusalError(f"{tag} is not on the remote")
    manual = KNOWN_MANUAL.get(name, {}).get(tag)
    if manual is not None:
        if found != manual:
            raise RefusalError(f"tag-moved: {tag} is {found}, its release is {manual}")
        return f"{tag}: a release made by hand before the button (DM-255), at {found}"
    if not isinstance(release, dict):
        raise RefusalError(
            f"tag-not-released: {tag} -- a release is made by the button"
        )
    author = release.get("author")
    login = author.get("login") if isinstance(author, dict) else None
    if login != BOT:
        raise RefusalError(f"tag-not-by-button: the release of {tag} is by {login!r}")
    body = release.get("body")
    match = re.search(
        rf"^{re.escape(name)} {re.escape(tag)} at ([0-9a-f]{{40}})$",
        body if isinstance(body, str) else "",
        re.MULTILINE,
    )
    if match is None:
        raise RefusalError(f"tag-moved: the release of {tag} names no commit")
    if match.group(1) != found:
        raise RefusalError(
            f"tag-moved: {tag} is {found}, its release is {match.group(1)}"
        )
    return f"{tag}: the button's release, at {found}"


def _read_json(path: str) -> object:
    if path == "-":
        return None
    loaded: object = json.loads(Path(path).read_text(encoding="utf-8"))
    return loaded


# -- the selftest ---------------------------------------------------------------------

_A = "a" * 40
_B = "b" * 40
_V1 = KNOWN_MANUAL["velpay"]["v0.1.0"]


def _run(status: str, conclusion: str | None, number: int) -> dict[str, object]:
    return {"status": status, "conclusion": conclusion, "run_number": number}


def _release(login: str, body: str) -> dict[str, object]:
    return {"author": {"login": login}, "body": body}


def _remote(tag: str, sha: str, peeled: str | None = None) -> str:
    lines = [f"{sha}\trefs/tags/{tag}"]
    if peeled is not None:
        lines.append(f"{peeled}\trefs/tags/{tag}^{{}}")
    return "\n".join(lines)


_CHOOSE: Final[list[tuple[str, str, list[str], str | None]]] = [
    ("a version after the last", "0.2.0", ["v0.1.0"], "v0.2.0"),
    ("the first version", "0.1.0", [], "v0.1.0"),
    ("after by number, not by text", "0.10.0", ["v0.9.0"], "v0.10.0"),
    ("a version not of the form", "0.2", ["v0.1.0"], None),
    ("a version with a prefix", "v0.2.0", ["v0.1.0"], None),
    ("a version with a suffix", "0.2.0-rc1", ["v0.1.0"], None),
    ("a tag that exists", "0.1.0", ["v0.1.0"], None),
    ("a version not after the last", "0.0.9", ["v0.1.0"], None),
    ("before by number, not by text", "0.9.0", ["v0.10.0"], None),
    (
        "the last is the greatest, not the latest listed",
        "0.3.0",
        ["v0.4.0", "v0.2.0"],
        None,
    ),
]

_PROJECT = '[project]\nname = "p"\nversion = "{}"\n'
_VERSIONS: Final[list[tuple[str, dict[str, str], bool]]] = [
    ("the version 0.0.0", {"backend/pyproject.toml": _PROJECT.format("0.0.0")}, True),
    ("no pyproject.toml", {}, True),
    ("a pyproject.toml of tools alone", {"pyproject.toml": "[tool.x]\na = 1\n"}, True),
    ("a version of a release", {"pyproject.toml": _PROJECT.format("0.3.0")}, False),
    (
        "one of two not 0.0.0",
        {
            "a/pyproject.toml": _PROJECT.format("0.0.0"),
            "b/pyproject.toml": _PROJECT.format("1.0.0"),
        },
        False,
    ),
    (
        "a dynamic version",
        {"pyproject.toml": '[project]\nname = "p"\ndynamic = ["version"]\n'},
        False,
    ),
    ("no version", {"pyproject.toml": '[project]\nname = "p"\n'}, False),
    ("not TOML", {"pyproject.toml": "[project\n"}, False),
]

_CI: Final[list[tuple[str, object, bool]]] = [
    (
        "the newest run green",
        {"workflow_runs": [_run("completed", "success", 3)]},
        True,
    ),
    (
        "green after a red rerun of an older",
        {
            "workflow_runs": [
                _run("completed", "failure", 2),
                _run("completed", "success", 3),
            ]
        },
        True,
    ),
    ("no run", {"workflow_runs": []}, False),
    ("no answer", {}, False),
    ("a run going on", {"workflow_runs": [_run("in_progress", None, 3)]}, False),
    ("a run failed", {"workflow_runs": [_run("completed", "failure", 3)]}, False),
    ("a run cancelled", {"workflow_runs": [_run("completed", "cancelled", 3)]}, False),
    (
        "an older green, the newest red",
        {
            "workflow_runs": [
                _run("completed", "success", 2),
                _run("completed", "failure", 3),
            ]
        },
        False,
    ),
    (
        "an older green, the newest going on",
        {"workflow_runs": [_run("completed", "success", 2), _run("queued", None, 3)]},
        False,
    ),
]

_STATE: Final[list[tuple[str, str, str]]] = [
    ("no tag", "", "new"),
    ("the tag at its commit", _remote("v1.0.0", _A), "same"),
    ("an annotated tag peeled to its commit", _remote("v1.0.0", _B, _A), "same"),
    ("the tag at another commit", _remote("v1.0.0", _B), "moved"),
    ("another tag only", _remote("v1.0.1", _A), "new"),
]

_BUTTON = _release(BOT, f"velpay v0.2.0 at {_A}")
_CHECK: Final[list[tuple[str, str, str, str, object, bool]]] = [
    (
        "the button's release at its commit",
        "o/velpay",
        "v0.2.0",
        _remote("v0.2.0", _A),
        _BUTTON,
        True,
    ),
    ("no release", "o/velpay", "v0.2.0", _remote("v0.2.0", _A), None, False),
    (
        "a release by a person",
        "o/velpay",
        "v0.2.0",
        _remote("v0.2.0", _A),
        _release("someone", f"velpay v0.2.0 at {_A}"),
        False,
    ),
    ("the tag moved", "o/velpay", "v0.2.0", _remote("v0.2.0", _B), _BUTTON, False),
    (
        "a body naming no commit",
        "o/velpay",
        "v0.2.0",
        _remote("v0.2.0", _A),
        _release(BOT, "velpay v0.2.0"),
        False,
    ),
    (
        "a body of another repository",
        "o/velpay-config",
        "v0.2.0",
        _remote("v0.2.0", _A),
        _BUTTON,
        False,
    ),
    (
        "the manual v0.1.0 at its commit",
        "o/velpay",
        "v0.1.0",
        _remote("v0.1.0", _V1),
        None,
        True,
    ),
    (
        "the manual v0.1.0 moved",
        "o/velpay",
        "v0.1.0",
        _remote("v0.1.0", _A),
        None,
        False,
    ),
    (
        "the manual v0.1.0 of the other repository's commit",
        "o/velpay-config",
        "v0.1.0",
        _remote("v0.1.0", _V1),
        None,
        False,
    ),
    (
        "a manual tag not listed",
        "o/velpay",
        "v0.1.1",
        _remote("v0.1.1", _A),
        None,
        False,
    ),
    ("a tag not on the remote", "o/velpay", "v0.2.0", "", _BUTTON, False),
]


def _answers(judge: object) -> tuple[bool, str]:
    try:
        said = judge() if callable(judge) else ""
    except RefusalError as refusal:
        return False, str(refusal)
    return True, str(said)


def selftest() -> int:
    wrong: list[str] = []
    for name, version, tags, expected in _CHOOSE:
        ok, said = _answers(lambda v=version, t=tags: choose(v, t))
        if (said if ok else None) != expected:
            wrong.append(f"choose: {name}: {said}")
        print(f"selftest: choose: {name!r} -> {said}")
    for name, found, passes in _VERSIONS:
        ok, said = _answers(lambda f=found: package_versions(f))
        if ok != passes:
            wrong.append(f"choose: versions: {name}: {said}")
        print(f"selftest: choose: versions: {name!r} -> {said if not ok else 'passes'}")
    for name, answer, green in _CI:
        ok, said = _answers(lambda a=answer: ci_green(a))
        if ok != green:
            wrong.append(f"ci-green: {name}: {said}")
        print(f"selftest: ci-green: {name!r} -> {said}")
    for name, remote, state in _STATE:
        said = tag_state("v1.0.0", _A, remote)
        if said != state:
            wrong.append(f"tag-state: {name}: {said}")
        print(f"selftest: tag-state: {name!r} -> {said}")
    for name, repository, tag, remote, release, passes in _CHECK:
        ok, said = _answers(
            lambda r=repository, t=tag, m=remote, x=release: tag_check(r, t, m, x)
        )
        if ok != passes:
            wrong.append(f"tag-check: {name}: {said}")
        print(f"selftest: tag-check: {name!r} -> {said}")
    if notes("o/velpay", "v0.2.0", _A) != f"velpay v0.2.0 at {_A}":
        wrong.append("notes: the body of the button")
    for line in wrong:
        print(f"selftest: planted case came out wrong -- {line}", file=sys.stderr)
    return 1 if wrong else 0


def main(argv: list[str]) -> int:
    if argv == ["--selftest"]:
        return selftest()
    try:
        match argv:
            case ["choose", version, tags]:
                package_versions(tracked_pyprojects())
                print(choose(version, Path(tags).read_text(encoding="utf-8").split()))
            case ["ci-green", runs]:
                print(ci_green(_read_json(runs)))
            case ["notes", repository, tag, sha]:
                print(notes(repository, tag, sha))
            case ["tag-state", tag, sha, remote]:
                print(tag_state(tag, sha, Path(remote).read_text(encoding="utf-8")))
            case ["tag-check", repository, tag, remote, release]:
                text = Path(remote).read_text(encoding="utf-8")
                print(tag_check(repository, tag, text, _read_json(release)))
            case _:
                print(__doc__, file=sys.stderr)
                return 2
    except RefusalError as refusal:
        print(refusal, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
