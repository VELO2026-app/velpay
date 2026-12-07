"""``primer_report`` is a copy of the blank's module, byte for byte (par0 12).

The copy is pinned to ``primer-blank@754f8562c35495d97f3916d096034860adb9c346``
(also named beside the copy: backend/Dockerfile). A change of it is a letter
to Primer, not an edit here; this test turns an edit red.
"""

import hashlib
from pathlib import Path

from tests.conftest import BACKEND

BLANK_COMMIT = "754f8562c35495d97f3916d096034860adb9c346"

# sha256 of every file of backend/primer_report at BLANK_COMMIT, measured on
# the blank's tree (git ls-files backend/primer_report).
BLANK_FILES = {
    "__init__.py": "be06d8a9fd0ca3ac583e1b448b3ef89de9cb0b5136f254a180bfc1542b6e2d44",
    "health.py": "de0c64231cf55a6ab641e0d8973739abbb8e2d8a33e602707f7847ce7c33f1d1",
    "logs.py": "83efa9b1f169e94b995d6fdfc54e135537b0f6e19e86a6f8cabee13022334e51",
    "py.typed": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
}

COPY = BACKEND / "primer_report"


def _files(root: Path) -> set[str]:
    return {
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    }


def test_the_copy_has_exactly_the_files_of_the_blank() -> None:
    assert _files(COPY) == set(BLANK_FILES)


def test_every_file_of_the_copy_is_the_blank_s_byte_for_byte() -> None:
    measured = {
        name: hashlib.sha256((COPY / name).read_bytes()).hexdigest()
        for name in sorted(BLANK_FILES)
    }
    assert measured == BLANK_FILES


def test_the_commit_is_named_beside_the_copy() -> None:
    """par0 12: the blank's commit is named beside the copy -- the image's
    Dockerfile, where the copy is put into the image."""
    dockerfile = (BACKEND / "Dockerfile").read_text(encoding="utf-8")
    assert f"primer-blank@{BLANK_COMMIT[:7]}:backend/primer_report" in dockerfile
