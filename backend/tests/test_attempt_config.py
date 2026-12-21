"""A connection's ``attempt`` (DM-260, TZ 13.13): how long an attempt lives
at the agent -- required, whole, at least one second; no default. The
adapter gets the same number in ``PaymentRequest.lifetime_s``.

Changed by DM-315: ``attempt.per_minute`` -- the new orders at the agent the
connection takes in any 60 seconds -- required too, whole, at least one; no
default (TZ 3.6).

Changed by DM-331: the lifetime is at least ``MIN_LIFETIME_S`` (20 s), twice
the core's timeout of ``create_payment`` -- shorter, an action written after
a whole call would end before it was written: an error of the page and an
order at the agent nobody pays. In the models, so in the schema of the
package, ``app.validate`` and the start alike."""

from pathlib import Path

import pytest

from app.agents.boundary import TIMEOUTS
from app.configuration.loader import ConfigError, read_set
from app.configuration.models import MIN_LIFETIME_S, Connections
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
        ({"lifetime_s": 1}, "attempt.lifetime_s"),
        ({"lifetime_s": 10}, "attempt.lifetime_s"),
        ({"lifetime_s": 19}, "attempt.lifetime_s"),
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


@pytest.mark.parametrize("lifetime_s", [20, 900, 86_400])
def test_a_whole_lifetime_is_taken(tmp_path: Path, lifetime_s: int) -> None:
    """Changed by DM-331: the least taken is 20, no longer 1."""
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


def test_the_least_lifetime_is_twice_the_timeout_of_a_call() -> None:
    """The number in the models is bound to the core's timeout: raise the
    timeout without the bound and this is red."""
    assert MIN_LIFETIME_S == 2 * TIMEOUTS["create_payment"] == 20


def test_the_schema_of_the_package_says_the_least_lifetime() -> None:
    """The schema of ``connections.yaml`` the package is checked by."""
    schema = Connections.model_json_schema()
    assert schema["$defs"]["Attempt"]["properties"]["lifetime_s"]["minimum"] == 20
