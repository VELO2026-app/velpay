"""The action of the page at the boundary (DM-261): ``frame`` -- a third kind
-- and the host of an address. An ``external`` or a ``frame`` leads only to
an https address on a host of the agent's own ``external_hosts``, exactly
that host; ``embedded`` stays the widget's socket (DM-262).

The fake agent declares ``pay.`` and ``qr.fake-agent.example``
(tests/fakes.py); another agent ``pay.other-agent.example``.
"""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.agents.boundary import ConnectionFailedError, agent_address
from app.agents.interface import AgentType, PageAction
from app.agents.registry import Known
from tests.fakes import AGENTS, FAKE, script
from tests.test_boundary import REQUEST, Boundary, run

HOSTS = frozenset({"pay.fake-agent.example", "qr.fake-agent.example"})
OTHER = AgentType(
    name="otheragent",
    params=FAKE.params,
    secrets=FAKE.secrets,
    methods=FAKE.methods,
    external_hosts=frozenset({"pay.other-agent.example"}),
    factory=FAKE.factory,
    person_fields=frozenset(),
    dropped_fields=frozenset(),
)


@pytest.fixture
def boundary(tmp_path: Path) -> Iterator[Boundary]:
    made = Boundary(tmp_path / "set")
    yield made
    asyncio.run(made.client.aclose())


@pytest.mark.parametrize("kind", ["external", "frame"])
@pytest.mark.parametrize(
    "url",
    [
        "https://pay.fake-agent.example/pay/1",
        "https://qr.fake-agent.example",
        "https://pay.fake-agent.example?order=1",
        "https://pay.fake-agent.example#a",
    ],
)
def test_an_address_on_a_host_of_the_agent_comes_back(
    boundary: Boundary, kind: str, url: str
) -> None:
    action = PageAction(kind=kind, url=url)  # type: ignore[arg-type]
    script("c1").expect("create_payment", returns=action)
    assert run(boundary.connections.create_payment("c1", REQUEST)) == action


@pytest.mark.parametrize("kind", ["external", "frame"])
@pytest.mark.parametrize(
    "url",
    [
        "https://pay.other-agent.example/pay/1",  # another agent's host
        "https://evil.example/pay.fake-agent.example",  # the host in the path
        "https://pay.fake-agent.example.evil.example/",  # a suffix
        "https://fake-agent.example/",  # the parent
        "https://x.pay.fake-agent.example/",  # a child
        "https://PAY.fake-agent.example/",  # not as declared
        "https://pay.fake-agent.example./",  # a trailing dot
        "https://pay.fake-agent.example:443/",  # a port
        "https://user@pay.fake-agent.example/",  # credentials
        "https://evil.example\\@pay.fake-agent.example/",  # a backslash
        "https://evil.example\\.pay.fake-agent.example/",
        "https://pay.fake-agent.example /",  # a space
        "https://pay.fake-agent.exa\tmple/",  # a tab Python's split drops
        "https://pay.fake-agent.example/\n",  # a new line
        "https://[pay.fake-agent.example/",  # a broken bracket
        "http://pay.fake-agent.example/",  # not https
        "//pay.fake-agent.example/",  # no scheme
        "javascript:alert(1)//pay.fake-agent.example",
        "",
    ],
)
def test_an_address_off_the_agent_s_hosts_is_an_error(
    boundary: Boundary, kind: str, url: str
) -> None:
    """The page never gets it: it never frames nor asks the product to open
    a page the profile does not name."""
    script("c1").expect(
        "create_payment",
        returns=PageAction(kind=kind, url=url),  # type: ignore[arg-type]
    )
    with pytest.raises(ConnectionFailedError):
        run(boundary.connections.create_payment("c1", REQUEST))
    assert boundary.connections.details()["c1"] == {"state": "healthy", "failures": 1}


@pytest.mark.parametrize(
    "action",
    [
        PageAction(kind="frame", url="https://pay.fake-agent.example", params={"x": 1}),
        PageAction(kind="frame", url=None),
        PageAction(kind="frame", params={"x": 1}),
    ],
)
def test_a_frame_out_of_form_is_an_error(
    boundary: Boundary, action: PageAction
) -> None:
    script("c1").expect("create_payment", returns=action)
    with pytest.raises(ConnectionFailedError):
        run(boundary.connections.create_payment("c1", REQUEST))


def test_an_embedded_widget_is_still_the_socket(boundary: Boundary) -> None:
    """``embedded``: parameters and no address -- the host check is not its."""
    action = PageAction(kind="embedded", params={"widget": "w-1"})
    script("c1").expect("create_payment", returns=action)
    assert run(boundary.connections.create_payment("c1", REQUEST)) == action


def test_the_hosts_are_those_of_the_connection_s_own_agent(tmp_path: Path) -> None:
    """``c1`` of another agent: an address on the fake agent's host is not
    its own."""
    agents: dict[str, Known] = {
        **AGENTS,
        "fakeagent": Known(OTHER, AGENTS["fakeagent"].words),
    }
    made = Boundary(tmp_path / "set", agents)
    try:
        script("c1").expect(
            "create_payment",
            returns=PageAction(kind="frame", url="https://pay.fake-agent.example/"),
        )
        with pytest.raises(ConnectionFailedError):
            run(made.connections.create_payment("c1", REQUEST))
        assert made.connections.hosts() == {"pay.other-agent.example"}
    finally:
        asyncio.run(made.client.aclose())


def test_the_hosts_are_those_of_the_available_connections(boundary: Boundary) -> None:
    """``c2`` is disabled: not counted; ``c1`` unhealthy: nothing to frame."""
    assert boundary.connections.hosts() == HOSTS
    for _ in range(3):
        script("c1").expect("status", raises=RuntimeError("down"))
    for _ in range(3):
        with pytest.raises(ConnectionFailedError):
            run(boundary.connections.status("c1", REQUEST.payment_id))
    assert boundary.connections.details()["c1"] == {"state": "unhealthy", "failures": 3}
    assert boundary.connections.hosts() == frozenset()


def test_agent_address_is_the_netloc_exactly() -> None:
    assert agent_address("https://pay.fake-agent.example/a", HOSTS)
    assert not agent_address("https://pay.fake-agent.example:8443/a", HOSTS)
    assert not agent_address("https://pay.fake-agent.example/a", frozenset())
