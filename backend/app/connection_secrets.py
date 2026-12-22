"""The secrets of the connections, read once at the start (DM-327; TZ 10.4).

``VELPAY_CONNECTION_SECRETS`` is one asked secret of the instance's passport:
a JSON object, a key per connection, its value an object of strings. A key
is needed only by a connection the profile names and by a connection with
payments started on it (DM-285); every other key is not taken into memory,
and said explicitly and loudly -- a line ``error`` at every start and
``details.secrets`` of ``/health`` while the key is in the passport (the
owner, 2026-12-20). One entry is taken out before the profile reads them, on
a test server alone: ``stand-<agent>``, the keys of the measurement page
(``app.stand_page``, DM-368). A fault of one connection never takes the instance
down: the start goes on with every other connection.

``read`` takes the text of the variable -- empty when the variable is not
given at all (``app.config``) -- and gives the entries of the connections,
or none and ``unreadable``: a text that is not JSON of an object. Which
entries are taken, missing, of a wrong form or extra is ``app.configuration.
loader.resolve``'s, which writes it into a ``SecretsState``; the payments
started on a connection the profile does not name are counted by the first
step of the reconciliation, which lets go the keys of those with none
(``app.reconcile``). The state lives in the memory of the process and is
built again at every start from the passport: while an extra key is there,
every start finds it.

No value of a secret is in any line, any field of ``/health``, any text of
an error: a connection is named by its identifier, a wrong form by the path
of the field and the kind of the problem.
"""

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field

from pydantic import JsonValue

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Read:
    """The variable as read: the entries by connection, or ``unreadable``."""

    entries: Mapping[str, object]
    unreadable: bool


def read(text: str) -> Read:
    """The entries of ``text``; none and ``unreadable`` for a text that is
    not JSON of an object -- empty, a list, a string, not JSON at all. An
    entry of any form is kept for ``resolve`` to judge."""
    try:
        found: object = json.loads(text)
    except (ValueError, RecursionError):  # not JSON, or nested too deep
        return Read(entries={}, unreadable=True)
    if not isinstance(found, dict):
        return Read(entries={}, unreadable=True)
    return Read(entries=found, unreadable=False)


@dataclass
class SecretsState:
    """What was found in the secrets of the connections, for ``/health`` and
    the log: ``unreadable`` -- the variable is not JSON of an object;
    ``extra`` -- keys of connections the profile does not name, with no
    payment started on them; ``missing`` -- enabled connections of the
    profile with no key; ``malformed`` -- connections whose key is not of
    their agent's form, each with its problems (the path of a field and the
    kind, never a value)."""

    unreadable: bool = False
    extra: set[str] = field(default_factory=set)
    missing: set[str] = field(default_factory=set)
    malformed: dict[str, list[str]] = field(default_factory=dict)

    def details(self) -> dict[str, JsonValue]:
        """``details.secrets`` of ``/health``: names alone."""
        return {
            "unreadable": self.unreadable,
            "extra": [*sorted(self.extra)],
            "missing": [*sorted(self.missing)],
            "malformed": [*sorted(self.malformed)],
        }

    def log(self) -> None:
        """The lines of the start, each an ``error``: one for a variable not
        readable, one per connection extra, missing or of a wrong form."""
        if self.unreadable:
            logger.error(
                "the secrets of the connections are not readable",
                extra={"event": "secrets.unreadable", "ctx": {}},
            )
        for ident in sorted(self.extra):
            _extra(ident)
        for ident in sorted(self.missing):
            logger.error(
                "%s: no key for an enabled connection of the profile",
                ident,
                extra={"event": "secrets.missing", "ctx": {"connection": ident}},
            )
        for ident, problems in sorted(self.malformed.items()):
            logger.error(
                "%s: the key is not of its agent's form",
                ident,
                extra={
                    "event": "secrets.malformed",
                    "ctx": {"connection": ident, "problems": [*problems]},
                },
            )

    def let_go(self, ident: str, *, extra: bool) -> None:
        """The key of a connection with no payment started, let go by the
        reconciliation (DM-327): ``extra`` -- the profile does not name it,
        a line ``error`` now; a connection the profile names, switched off,
        keeps its key in the passport for when it is switched on again --
        no alarm (TZ 10.10)."""
        if not extra or ident in self.extra:
            return
        self.extra.add(ident)
        _extra(ident)


def _extra(ident: str) -> None:
    logger.error(
        "%s: a key of a connection the profile does not name",
        ident,
        extra={"event": "secrets.extra", "ctx": {"connection": ident}},
    )
