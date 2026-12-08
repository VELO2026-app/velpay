"""One process (DM-258): the health of the connections lives in the memory of
the process, so the image says ``--workers 1`` itself -- left out, uvicorn
would take the number from ``WEB_CONCURRENCY``."""

import json
import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[1] / "Dockerfile"


def command() -> list[str]:
    """The exec form of the image's last ``CMD``, continuations joined."""
    joined = re.sub(r"\\\n\s*", " ", DOCKERFILE.read_text(encoding="utf-8"))
    found = [line for line in joined.splitlines() if line.startswith("CMD ")]
    assert found, "no CMD"
    parsed = json.loads(found[-1].removeprefix("CMD "))
    assert isinstance(parsed, list)
    return [str(each) for each in parsed]


def test_the_image_runs_one_worker() -> None:
    cmd = command()
    assert cmd[0] == "uvicorn"
    assert cmd.count("--workers") == 1
    assert cmd[cmd.index("--workers") + 1] == "1"
    assert not any(each.startswith("--workers=") for each in cmd)
    assert "--reload" not in cmd
