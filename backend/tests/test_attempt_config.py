"""A connection's ``attempt`` (DM-260, TZ 13.13): how long an attempt lives
at the agent -- required, whole, at least one second; no default. The
adapter gets the same number in ``PaymentRequest.lifetime_s``."""

from pathlib import Path

import pytest

from app.configuration.loader import ConfigError, read_set
from tests.fakes import AGENTS, connection, write_set


def problems(root: Path) -> list[str]:
    with pytest.raises(ConfigError) as refused:
        read_set(root, AGENTS)
    return refused.value.problems


@pytest.mark.parametrize(
    ("attempt", "field"),
    [
        (None, "attempt"),
        ({}, "attempt.lifetime_s"),
        ({"lifetime_s": 0}, "attempt.lifetime_s"),
        ({"lifetime_s": -1}, "attempt.lifetime_s"),
        ({"lifetime_s": "900"}, "attempt.lifetime_s"),
        ({"lifetime_s": 1.5}, "attempt.lifetime_s"),
        ({"lifetime_s": True}, "attempt.lifetime_s"),
        ({"lifetime_s": 900, "x": 1}, "attempt.x"),
    ],
)
def test_an_attempt_out_of_form_is_refused(
    tmp_path: Path, attempt: dict[str, object] | None, field: str
) -> None:
    bad = {key: value for key, value in connection().items() if key != "attempt"}
    if attempt is not None:
        bad["attempt"] = attempt
    write_set(tmp_path, {"c1": bad})
    found = [p for p in problems(tmp_path) if f"connections.c1.{field}" in p]
    assert len(found) == 1, problems(tmp_path)


@pytest.mark.parametrize("lifetime_s", [1, 900, 86_400])
def test_a_whole_lifetime_is_taken(tmp_path: Path, lifetime_s: int) -> None:
    write_set(tmp_path, {"c1": connection(lifetime_s=lifetime_s)})
    taken = read_set(tmp_path, AGENTS)
    assert taken.connections["c1"].attempt.lifetime_s == lifetime_s
