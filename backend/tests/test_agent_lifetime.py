"""How long an attempt to pay may live is bounded by the agent, in its file of
the package (DM-409): ``lifetime``, required, ``null`` for a bound the agent
does not name. A connection outside it is refused by the check of the package
and by the start, the same reading: the agent would refuse every order of it,
and nobody would know before a person pays.
"""

from pathlib import Path

import pytest

from app.configuration.loader import ConfigError, read_set
from app.validate import main
from tests.agent_data import agent_document, write_agent, zz_connection
from tests.fakes import write_set
from tests.test_agent_package import put

BOUNDS = {"min_s": 1860, "max_s": 86_400}


def package(root: Path, lifetime: object, seconds: int, enabled: bool = True) -> Path:
    attempt = {"lifetime_s": seconds, "per_minute": 60}
    write_set(root, {"c1": zz_connection(enabled=enabled, attempt=attempt)})
    return write_agent(root, put(agent_document(), "lifetime", lifetime))


def problems(root: Path) -> list[str]:
    try:
        read_set(root, {})
    except ConfigError as refused:
        return refused.problems
    return []


LESS = (
    "connections.yaml: connections.c1.attempt.lifetime_s: {} is less than the least"
    " of the agent 'zzpay', 1860"
)
MORE = (
    "connections.yaml: connections.c1.attempt.lifetime_s: {} is more than the most"
    " of the agent 'zzpay', 86400"
)


@pytest.mark.parametrize("enabled", [True, False], ids=["enabled", "disabled"])
@pytest.mark.parametrize(
    ("seconds", "found"),
    [
        (1859, [LESS.format(1859)]),
        (1860, []),
        (7200, []),
        (86_400, []),
        (86_401, [MORE.format(86_401)]),
    ],
    ids=["below", "at the least", "inside", "at the most", "above"],
)
def test_a_connection_lives_within_its_agent(
    tmp_path: Path, seconds: int, found: list[str], enabled: bool
) -> None:
    """A switched-off connection too: it is switched on by one word."""
    assert problems(package(tmp_path, BOUNDS, seconds, enabled)) == found


@pytest.mark.parametrize(
    ("bounds", "seconds", "found"),
    [
        ({"min_s": None, "max_s": None}, 20, 0),
        ({"min_s": None, "max_s": None}, 10_000_000, 0),
        ({"min_s": 1860, "max_s": None}, 10_000_000, 0),
        ({"min_s": 1860, "max_s": None}, 20, 1),
        ({"min_s": None, "max_s": 86_400}, 20, 0),
        ({"min_s": None, "max_s": 86_400}, 10_000_000, 1),
    ],
)
def test_a_bound_said_to_be_none_bounds_nothing(
    tmp_path: Path, bounds: dict[str, object], seconds: int, found: int
) -> None:
    assert len(problems(package(tmp_path, bounds, seconds))) == found


def test_the_least_of_the_core_stays(tmp_path: Path) -> None:
    """Under 20 seconds no agent's word helps: twice a call (DM-331)."""
    [found] = problems(package(tmp_path, {"min_s": None, "max_s": None}, 19))
    assert "attempt.lifetime_s: Input should be greater than or equal to 20" in found


@pytest.mark.parametrize(
    ("lifetime", "text"),
    [
        (..., "agents/zzpay.yaml: lifetime: Field required"),
        ({"min_s": 60}, "agents/zzpay.yaml: lifetime.max_s: Field required"),
        ({"max_s": 60}, "agents/zzpay.yaml: lifetime.min_s: Field required"),
        ({}, "agents/zzpay.yaml: lifetime.min_s: Field required"),
        (None, "agents/zzpay.yaml: lifetime: Input should be"),
        ({"min_s": 0, "max_s": None}, "lifetime.min_s: Input should be greater"),
        ({"min_s": "60", "max_s": None}, "lifetime.min_s: Input should be a valid int"),
        ({"min_s": 61, "max_s": 60}, "lifetime: Value error, max_s is less than min_s"),
    ],
)
def test_a_file_that_does_not_say_its_bounds_is_refused(
    tmp_path: Path, lifetime: object, text: str
) -> None:
    """Not said is not "none": the file of an agent older than the field does
    not start."""
    found = problems(package(tmp_path, lifetime, 900))
    assert any(text in problem for problem in found), found


def test_the_bounds_may_be_one(tmp_path: Path) -> None:
    assert problems(package(tmp_path, {"min_s": 900, "max_s": 900}, 900)) == []


def test_the_check_of_the_package_says_the_same(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["velpay-config", str(package(tmp_path / "a", BOUNDS, 1860))]) == 0
    assert main(["velpay-config", str(package(tmp_path / "b", BOUNDS, 60))]) == 1
    assert capsys.readouterr().err == f"velpay-config: {LESS.format(60)}\n"
