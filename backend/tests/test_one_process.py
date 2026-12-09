"""One process (DM-258): the health of the connections lives in the memory of
the process, so the image says ``--workers 1`` itself -- left out, uvicorn
would take the number from ``WEB_CONCURRENCY``.

Changed by DM-277: no headers of a proxy, said as well -- ``--proxy-headers``
was uvicorn's default anyway, and taken from the trusted addresses of
``FORWARDED_ALLOW_IPS``; the CMD now says ``--no-proxy-headers``, and
uvicorn's own parser is asked what it makes of the CMD."""

import json
import re
from pathlib import Path

from uvicorn.main import main as uvicorn_main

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


def test_the_image_takes_no_headers_of_a_proxy() -> None:
    """The flag that says it is there, the flags that would turn it on or
    widen it are not."""
    cmd = command()
    assert cmd.count("--no-proxy-headers") == 1
    assert "--proxy-headers" not in cmd
    assert not any(each.startswith("--forwarded-allow-ips") for each in cmd)


def test_uvicorn_reads_the_cmd_as_no_headers_of_a_proxy() -> None:
    """Measured where it lives: uvicorn's own parser of the command line.
    The pair -- the same parser reads ``--workers 1`` of the same CMD."""
    params = uvicorn_main.make_context("uvicorn", command()[1:]).params
    assert params["proxy_headers"] is False
    assert params["workers"] == 1
