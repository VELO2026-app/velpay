"""The strict fake of the agent itself (par0 6.7, DM-258): it keeps every
violation, even one raised inside the boundary's trap, and names what was
planned and not called. Its scripts here are made apart from ``SCRIPTS``, so
the teardown of the fixture sees none of them."""

import asyncio

import pytest

from tests.fakes import ANY, Script


def take(fake: Script, call: str, given: object) -> object:
    return asyncio.run(fake.take(call, given))


def test_a_planned_call_does_what_was_planned() -> None:
    fake = Script("c1").expect("status", given=1, returns="r").expect("probe")
    assert take(fake, "status", 1) == "r"
    assert take(fake, "probe", None) is None
    assert fake.problems() == []


def test_any_input_is_taken_by_any() -> None:
    fake = Script("c1").expect("status", given=ANY, returns="r")
    assert take(fake, "status", object()) == "r"
    assert fake.problems() == []


def test_an_unplanned_call_is_kept_even_when_swallowed() -> None:
    """Inside the boundary the AssertionError is trapped; the fake keeps it."""
    fake = Script("c1")
    with pytest.raises(AssertionError):
        take(fake, "probe", None)
    assert fake.problems() == ["c1: unplanned probe(None)"]


def test_another_call_than_planned_is_kept() -> None:
    fake = Script("c1").expect("status", given=1)
    with pytest.raises(AssertionError):
        take(fake, "probe", None)
    assert fake.problems() == ["c1: probe(None), planned status(1)"]


def test_another_input_than_planned_is_kept() -> None:
    fake = Script("c1").expect("status", given=1)
    with pytest.raises(AssertionError):
        take(fake, "status", 2)
    assert fake.problems() == ["c1: status(2), planned status(1)"]


def test_a_call_planned_and_not_made_is_a_problem() -> None:
    fake = Script("c1").expect("status").expect("probe")
    take(fake, "status", None)
    assert fake.problems() == ["c1: not called: probe"]


def test_a_planned_exception_is_raised() -> None:
    fake = Script("c1").expect("status", raises=RuntimeError("x"))
    with pytest.raises(RuntimeError):
        take(fake, "status", None)
    assert fake.problems() == []
