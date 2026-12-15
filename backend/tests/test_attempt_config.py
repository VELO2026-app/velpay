"""A connection's ``attempt`` (DM-260, TZ 13.13): how long an attempt lives
at the agent -- required, whole, at least one second; no default. The
adapter gets the same number in ``PaymentRequest.lifetime_s``.

Changed by DM-315: ``attempt.per_minute`` -- the new orders at the agent the
connection takes in any 60 seconds -- required too, whole, at least one; no
default (TZ 3.6)."""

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


@pytest.mark.parametrize(
    "per_minute",
    [None, 0, -1, "60", 1.5, True],
    ids=["missing", "zero", "negative", "a string", "a fraction", "a boolean"],
)
def test_orders_a_minute_out_of_form_are_refused(
    tmp_path: Path, per_minute: object
) -> None:
    bad = dict(connection())
    attempt: dict[str, object] = {"lifetime_s": 900}
    if per_minute is not None:
        attempt["per_minute"] = per_minute
    bad["attempt"] = attempt
    write_set(tmp_path, {"c1": bad})
    found = [p for p in problems(tmp_path) if "connections.c1.attempt.per_minute" in p]
    assert len(found) == 1, problems(tmp_path)


@pytest.mark.parametrize("per_minute", [1, 60, 10_000])
def test_whole_orders_a_minute_are_taken(tmp_path: Path, per_minute: int) -> None:
    write_set(tmp_path, {"c1": connection(per_minute=per_minute)})
    taken = read_set(tmp_path, AGENTS)
    assert taken.connections["c1"].attempt.per_minute == per_minute
