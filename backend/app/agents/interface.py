"""What an adapter declares for the configuration, and what it is given.

The configuration has three layers (TZ 10.2): the type of an agent, a
connection, a profile. The first is code: an adapter declares its type in
``AGENT_TYPE`` of its package -- the schema of a connection's ``params``, the
schema of the connection's secrets and the codes of the agent's methods. The
other two are data of the configuration package (``app.configuration``).

An adapter's dictionary -- the agent's name and the terms of its API -- is the
``words.txt`` of its package, the file the guard of the agents' words reads
(par0 10); the registry reads the same file, so there is one list.

The calls of a payment (create, callback, status) and their timeouts are not
here yet: the card of the adapters' calls adds them.
"""

from dataclasses import dataclass

from pydantic import BaseModel


@dataclass(frozen=True)
class AgentType:
    """The type of an agent as an adapter declares it.

    ``name`` is the name of the adapter's package and the ``type`` a
    connection of the package names; ``params`` checks a connection's
    ``params`` and ``secrets`` its entry of ``VELPAY_CONNECTION_SECRETS``;
    ``methods`` are the codes a channel may name as its ``method``.
    """

    name: str
    params: type[BaseModel]
    secrets: type[BaseModel]
    methods: frozenset[str]


@dataclass(frozen=True)
class Connection:
    """One connection as its adapter gets it: its own identifier, parameters
    and secrets -- never the secrets of another connection, never the
    settings of the service (TZ 10.4)."""

    id: str
    params: BaseModel
    secrets: BaseModel

    def __repr__(self) -> str:
        """The secrets' model is the adapter's: its repr is not trusted to
        hide them, so the connection's repr never shows them."""
        return f"Connection(id={self.id!r}, params={self.params!r}, secrets=...)"
