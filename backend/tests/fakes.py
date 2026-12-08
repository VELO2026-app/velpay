"""A type of agent for the tests only, and packages of configuration.

No adapter is in this build (the registry finds none), so every connection's
type is unknown to the code that runs on a box. The paths that go through an
adapter's declaration -- a connection's params, a channel's method, the words
of an agent, the secrets each adapter gets -- are tested with ``AGENTS``,
given to the loader and to ``create_app`` in place of the registry. It lives
here, never in ``app/`` nor in the runtime image (DM-255, the answer to the
gate, 10).
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

from app.agents.interface import AgentType
from app.agents.registry import Known


class FakeParams(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    account: str


class FakeSecrets(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    key: str


FAKE = AgentType(
    name="fakeagent",
    params=FakeParams,
    secrets=FakeSecrets,
    methods=frozenset({"m-card", "m-qr"}),
)
AGENTS = {"fakeagent": Known(FAKE, frozenset({"fakeagent", "fakeword"}))}

MANIFEST = 'schema: 1\ncontract: "1.0"\n'


def connection(enabled: bool = True, account: str = "acc-1") -> dict[str, object]:
    return {"type": "fakeagent", "enabled": enabled, "params": {"account": account}}


def channel(**changed: object) -> dict[str, object]:
    """A channel of a valid form on the connection ``c1``; ``changed``
    replaces fields, ``None`` leaves one out."""
    found: dict[str, object] = {
        "id": "card",
        "kind": "card",
        "direction": "topup",
        "connection": "c1",
        "method": "m-card",
        "limits": {"min": 100, "max": None},
        "fee": {"percent": "0", "fixed": 0, "payer": "person"},
    }
    found.update(changed)
    return {key: value for key, value in found.items() if value is not None}


def profile(*channels: dict[str, object], currency: str = "EUR") -> dict[str, object]:
    return {"currency": currency, "channels": list(channels)}


def write_set(
    root: Path,
    connections: dict[str, object] | None = None,
    profiles: dict[str, object] | None = None,
) -> Path:
    """A package in ``root``: the manifest, ``connections`` (none by default)
    and ``profiles`` by label (``p1`` with no channel by default)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "primer-package.yaml").write_text(MANIFEST, encoding="utf-8")
    (root / "connections.yaml").write_text(
        yaml.safe_dump({"connections": connections or {}}), encoding="utf-8"
    )
    (root / "profiles").mkdir(exist_ok=True)
    for label, document in (profiles or {"p1": profile()}).items():
        (root / "profiles" / f"{label}.yaml").write_text(
            yaml.safe_dump(document), encoding="utf-8"
        )
    return root
