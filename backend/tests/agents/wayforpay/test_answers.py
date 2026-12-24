"""WayForPay changes its API (DM-384): the alarm of the agent's form raised by
its answers as its data reads them, and what nobody confirms raising none.

The world is that of ``test_health_rule``: the adapter of the data behind the
boundary, the agent a transport of the core's client."""

import asyncio
import json
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest

from app.agents.boundary import ConnectionFailedError
from app.agents.interface import CallbackRefused, OrderOdd
from tests.agents.wayforpay.test_adapter import (
    ACCOUNT,
    _dumps,
    callback,
    found,
    raw,
    signed_by_hand,
)
from tests.agents.wayforpay.test_health_rule import World, build, signed_not_found
from tests.agents.wayforpay.test_health_rule import fixed_now as fixed_now

HEALTHY = {"state": "healthy", "failures": 0}
Body = Callable[[str], dict[str, object]]


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made, client = build(tmp_path)
    yield made
    asyncio.run(client.aclose())


def new_status(order: str) -> dict[str, object]:
    """A status velpay's data has not, signed as ever."""
    return found(orderReference=order, transactionStatus="Settled")


def new_signature(order: str) -> dict[str, object]:
    """The agent signs one field more, ``fee``: velpay's line does not hold."""
    body = {**found(orderReference=order), "fee": "0"}
    fields = ("orderReference", "amount", "currency", "authCode", "cardPan")
    parts = [ACCOUNT, *(str(body[name]) for name in fields)]
    parts += [str(body["transactionStatus"]), str(body["reasonCode"]), "0"]
    return {**body, "merchantSignature": signed_by_hand(*parts)}


def new_name(order: str) -> dict[str, object]:
    """``transactionStatus`` is ``status`` now."""
    body = found(orderReference=order)
    status = body.pop("transactionStatus")
    return {**body, "status": status}


def answers(body: Body) -> Callable[[httpx.Request], httpx.Response]:
    def answer(request: httpx.Request) -> httpx.Response:
        order = json.loads(request.content)["orderReference"]
        return httpx.Response(200, content=_dumps(body(order)).encode())

    return answer


def ask(world: World, order: uuid.UUID) -> object:
    return asyncio.run(world.connections.status("c1", order))


@pytest.mark.parametrize("body", [new_status, new_signature, new_name])
def test_an_api_changed_raises_the_alarm_by_the_third_order(
    world: World, body: Body
) -> None:
    """Every order odd; the ``probe`` between them in form, as the agent's
    "not found" is: it hides nothing. The agent as before: cleared."""
    orders = [uuid.uuid4() for _ in range(3)]
    for number, order in enumerate(orders, start=1):
        world.agent.check = answers(body)
        assert ask(world, order) == OrderOdd(payment_id=order)
        world.agent.check = signed_not_found
        assert asyncio.run(world.connections.odd_is_the_order("c1")) is True
        assert world.connections.out_of_form() == (["c1"] if number == 3 else [])
    assert world.health() == HEALTHY
    world.agent.check = answers(lambda order: found(orderReference=order))
    for order in orders:
        ask(world, order)
    assert world.connections.out_of_form() == []


def test_the_address_of_the_api_gone_raises_the_alarm(world: World) -> None:
    world.agent.check = lambda _: httpx.Response(404, content=b"<html>")
    for _ in range(3):
        with pytest.raises(ConnectionFailedError):
            ask(world, uuid.uuid4())
    assert world.connections.out_of_form() == ["c1"]
    assert world.health() == HEALTHY


def test_callbacks_of_another_key_raise_none_signed_ones_do(world: World) -> None:
    """The same change of status in a callback: signed by nobody -- nothing;
    signed by the agent -- three orders raise it."""

    def parse(body: dict[str, object]) -> object:
        return asyncio.run(world.connections.parse_callback("c1", raw(body)))

    for _ in range(100):
        body = callback(orderReference=str(uuid.uuid4()), transactionStatus="Settled")
        forged = {**body, "merchantSignature": "0" * 32}
        assert parse(forged) == CallbackRefused(reason="unconfirmed")
    assert world.connections.out_of_form() == []
    for _ in range(3):
        order = uuid.uuid4()
        body = callback(orderReference=str(order), transactionStatus="Settled")
        assert parse(body) == CallbackRefused(reason="form", payment_id=order)
    assert world.connections.out_of_form() == ["c1"]
    assert world.health() == HEALTHY
