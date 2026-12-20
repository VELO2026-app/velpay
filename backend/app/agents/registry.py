"""The registry: the one module that knows the adapters (TZ 10.14).

It finds them by walking the packages right under ``app.agents`` and names
none of them: an adapter is a package with ``AGENT_TYPE`` (an
``AgentType`` named as the package, its ``external_hosts`` DNS names, its
``person_fields`` and ``dropped_fields`` sets of names apart, DM-321) and a
``words.txt``. A package that is not of that form stops the start: an adapter
half declared is not a guess.

The first adapter came with DM-262; a connection of a type no adapter
declares is refused by the configuration.
"""

import importlib
import pkgutil
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from importlib.resources import files

from app import agents
from app.agents.interface import AgentType

DICTIONARY = "words.txt"

HOST = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?\Z"
)
"""A host of an agent's page: a lower-case DNS name of two labels at least,
the last not numeric; no scheme, port, path or wildcard."""


@dataclass(frozen=True)
class Known:
    """An adapter found: its type and its dictionary, lower case."""

    agent: AgentType
    words: frozenset[str]


def read_words(text: str) -> frozenset[str]:
    """The words of a dictionary: one per line, ``#`` starts a comment --
    the form the guard of the agents' words reads (ci/check_agent_words.py)."""
    words = set()
    for line in text.splitlines():
        word = line.split("#", 1)[0].strip()
        if word:
            words.add(word.lower())
    return frozenset(words)


def _names(found: object) -> bool:
    """A frozenset of names of fields: non-empty strings (DM-321)."""
    return isinstance(found, frozenset) and all(
        isinstance(name, str) and name != "" for name in found
    )


def find(paths: Iterable[str], package: str) -> dict[str, Known]:
    """Every adapter among the packages of ``paths`` (the ``__path__`` of
    ``package``), by its name."""
    found: dict[str, Known] = {}
    for info in pkgutil.iter_modules(list(paths)):
        if not info.ispkg:
            continue
        module = importlib.import_module(f"{package}.{info.name}")
        agent: object = getattr(module, "AGENT_TYPE", None)
        if not isinstance(agent, AgentType):
            raise RuntimeError(f"{package}.{info.name}: no AGENT_TYPE")
        if agent.name != info.name:
            raise RuntimeError(
                f"{package}.{info.name}: AGENT_TYPE is named {agent.name!r}"
            )
        hosts: object = agent.external_hosts
        if not isinstance(hosts, frozenset) or not all(
            isinstance(host, str) and HOST.match(host) for host in hosts
        ):
            raise RuntimeError(
                f"{package}.{info.name}: external_hosts are not DNS names"
            )
        if not _names(agent.person_fields) or not _names(agent.dropped_fields):
            raise RuntimeError(
                f"{package}.{info.name}: person_fields and dropped_fields"
                " are not sets of names"
            )
        if agent.person_fields & agent.dropped_fields:
            raise RuntimeError(
                f"{package}.{info.name}: a field both in person_fields"
                " and in dropped_fields"
            )
        dictionary = files(module) / DICTIONARY
        if not dictionary.is_file():
            raise RuntimeError(f"{package}.{info.name}: no {DICTIONARY}")
        words = read_words(dictionary.read_text(encoding="utf-8"))
        if not words:
            raise RuntimeError(f"{package}.{info.name}: {DICTIONARY} has no word")
        found[info.name] = Known(agent, words)
    return found


def discover() -> Mapping[str, Known]:
    """The adapters of this build."""
    return find(agents.__path__, agents.__name__)
