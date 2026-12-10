"""A callback with no signature that holds never takes the connection down
(DM-278) -- the real adapter behind the real boundary.

Before, the adapter checked the form of the body before the signature, and
a refusal of the form is the connection's error: anyone who knew the
address could send ``{}`` three times and stop the merchant's payments; a
body nested too deep escaped the adapter as ``RecursionError`` into the
boundary's trap -- an error too. Now: nothing confirmed by the signature is
``unconfirmed``, whatever the body and however many times; a body the
signature confirms and whose form is not the agent's is ``form`` -- the
agent changed its format -- and only that counts.
"""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from app.agents.boundary import Connections
from app.agents.interface import CallbackRefused, RawRequest, Verified
from app.agents.registry import discover
from app.configuration.loader import read_set, resolve
from tests.agents.wayforpay.test_adapter import KEY, callback, params, raw
from tests.fakes import write_set

FAILURES = 3
"""The connection's ``health.failures``: errors in a row before it is down."""
TIMES = FAILURES + 2
"""Each body is sent this many times: past the number that would take the
connection down, were it counted."""


@pytest.fixture
def connections(tmp_path: Path) -> Iterator[Connections]:
    known = discover()
    root = write_set(
        tmp_path / "set",
        {
            "c1": {
                "type": "wayforpay",
                "enabled": True,
                "params": params(),
                "health": {"failures": FAILURES, "retry_s": 60},
                "attempt": {"lifetime_s": 900},
            }
        },
        {
            "p1": {
                "currency": "UAH",
                "channels": [
                    {
                        "id": "card",
                        "kind": "card",
                        "direction": "topup",
                        "connection": "c1",
                        "method": "card",
                        "limits": {"min": 100, "max": None},
                        "fee": {"percent": "0", "fixed": 0, "payer": "person"},
                    }
                ],
            }
        },
    )
    secrets = {"c1": {"merchantSecretKey": KEY}}
    active = resolve(read_set(root, known), "p1", secrets, known)
    client = httpx.AsyncClient()
    yield Connections(active.connections, active.adapters, known, client)
    asyncio.run(client.aclose())


def parse(connections: Connections, request: RawRequest) -> object:
    return asyncio.run(connections.parse_callback("c1", request))


def body_of(document: dict[str, object]) -> bytes:
    return raw(document).body


def unsigned(**changed: object) -> bytes:
    """A callback of the agent's form, with no ``merchantSignature``."""
    document = callback(**changed)
    del document["merchantSignature"]
    return body_of(document)


GARBAGE = {
    "x": b"x",
    "empty": b"",
    "{}": b"{}",
    "[]": b"[]",
    "nested 200000": b"[" * 200_000,
    "nested objects": b'{"a":' * 200_000,
    "a number": b"1",
    "fields, no signature": unsigned(),
    "fields, a signature of zeros": body_of(callback(merchantSignature="0" * 32)),
    "fields, a signature of another key": body_of(
        {**callback(), "merchantSignature": "f" * 32}
    ),
    "a signed field of another type": body_of(
        {**callback(), "authCode": {"nested": True}}
    ),
    "the signature not a string": body_of({**callback(), "merchantSignature": 7}),
}


@pytest.mark.parametrize("body", list(GARBAGE.values()), ids=list(GARBAGE))
def test_garbage_any_number_of_times_leaves_the_connection_healthy(
    connections: Connections, body: bytes
) -> None:
    request = RawRequest(headers={"content-type": "application/json"}, body=body)
    for _ in range(TIMES):
        assert parse(connections, request) == CallbackRefused(reason="unconfirmed")
    assert connections.available() == frozenset({"c1"})
    assert connections.details()["c1"] == {"state": "healthy", "failures": 0}


def test_a_signed_callback_of_another_form_is_counted(
    connections: Connections,
) -> None:
    """The agent changed its format: the signature holds, the status is none
    of the agent's -- counted, and ``FAILURES`` of them take it down."""
    request = raw(callback(transactionStatus="SomethingNew"))
    for _ in range(FAILURES):
        assert parse(connections, request) == CallbackRefused(reason="form")
    assert connections.available() == frozenset()


def test_a_signed_callback_of_the_form_is_verified(connections: Connections) -> None:
    """The pair of both: the same adapter, the same boundary, a callback of
    the agent -- verified, the connection healthy."""
    verdict = parse(connections, raw(callback()))
    assert isinstance(verdict, Verified)
    assert verdict.amount == 50_750
    assert connections.details()["c1"] == {"state": "healthy", "failures": 0}


def test_garbage_does_not_undo_a_counted_error(connections: Connections) -> None:
    """``unconfirmed`` neither counts nor resets: a request of no one says
    nothing of the agent, either way."""
    assert parse(connections, raw(callback(transactionStatus="x"))) == (
        CallbackRefused(reason="form")
    )
    assert connections.details()["c1"] == {"state": "healthy", "failures": 1}
    request = RawRequest(headers={}, body=b"{}")
    assert parse(connections, request) == CallbackRefused(reason="unconfirmed")
    assert connections.details()["c1"] == {"state": "healthy", "failures": 1}
