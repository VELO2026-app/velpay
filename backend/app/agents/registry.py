"""The registry: the one module that knows the adapters (TZ 10.14).

It finds them by walking the packages right under ``app.agents`` and names
none of them: an adapter is a package with ``AGENT_TYPE`` (an
``AgentType`` named as the package, its ``external_hosts`` DNS names, its
``person_fields`` and ``dropped_fields`` sets of names apart, DM-321) and a
``words.txt``. A package that is not of that form stops the start: an adapter
half declared is not a guess.

A package may declare ``STAND`` instead (a ``Stand``, DM-368): the
measurement of an agent's embedded form on a test server. It is not among
the adapters ``find`` gives -- the configuration knows no type of its name,
so no connection and no channel can be of it -- and ``find_stand`` gives it
apart: one at most, for one page. ``AGENT_TYPE`` and ``STAND`` together, or
neither, stop the start.

The first adapter came with DM-262; a connection of a type no adapter
declares is refused by the configuration.
"""

import importlib
import pkgutil
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from importlib.resources import files
from types import ModuleType

from app import agents
from app.agents.interface import AgentType, Stand

DICTIONARY = "words.txt"

HOST = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?\Z"
)
"""A host of an agent's page: a lower-case DNS name of two labels at least,
the last not numeric; no scheme, port, path or wildcard."""


SOURCE = re.compile(r"https://(?:\*\.)?(?P<host>[a-z0-9.-]+)")
"""A source of a policy a ``Stand`` declares: https, a host or every name
under it; no path, no port, never ``*`` alone."""

DIRECTIVES = frozenset({"script-src", "frame-src", "connect-src", "img-src"})
"""The directives a ``Stand`` declares sources of -- each of them."""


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


def _words(module: ModuleType, where: str) -> frozenset[str]:
    """The dictionary of a package, of an adapter or of a ``Stand`` alike."""
    dictionary = files(module) / DICTIONARY
    if not dictionary.is_file():
        raise RuntimeError(f"{where}: no {DICTIONARY}")
    words = read_words(dictionary.read_text(encoding="utf-8"))
    if not words:
        raise RuntimeError(f"{where}: {DICTIONARY} has no word")
    return words


def _packages(paths: Iterable[str], package: str) -> Iterator[tuple[str, ModuleType]]:
    """Every package of ``paths``, declaring one thing: an adapter or a
    ``Stand``."""
    for info in pkgutil.iter_modules(list(paths)):
        if not info.ispkg:
            continue
        module = importlib.import_module(f"{package}.{info.name}")
        where = f"{package}.{info.name}"
        stand: object = getattr(module, "STAND", None)
        if stand is not None and hasattr(module, "AGENT_TYPE"):
            raise RuntimeError(f"{where}: both AGENT_TYPE and STAND")
        yield info.name, module


def find(paths: Iterable[str], package: str) -> dict[str, Known]:
    """Every adapter among the packages of ``paths`` (the ``__path__`` of
    ``package``), by its name; a package of a ``Stand`` is not one."""
    found: dict[str, Known] = {}
    for name, module in _packages(paths, package):
        if getattr(module, "STAND", None) is not None:
            continue
        agent: object = getattr(module, "AGENT_TYPE", None)
        if not isinstance(agent, AgentType):
            raise RuntimeError(f"{package}.{name}: no AGENT_TYPE")
        if agent.name != name:
            raise RuntimeError(f"{package}.{name}: AGENT_TYPE is named {agent.name!r}")
        hosts: object = agent.external_hosts
        if not isinstance(hosts, frozenset) or not all(
            isinstance(host, str) and HOST.match(host) for host in hosts
        ):
            raise RuntimeError(f"{package}.{name}: external_hosts are not DNS names")
        if not _names(agent.person_fields) or not _names(agent.dropped_fields):
            raise RuntimeError(
                f"{package}.{name}: person_fields and dropped_fields"
                " are not sets of names"
            )
        if agent.person_fields & agent.dropped_fields:
            raise RuntimeError(
                f"{package}.{name}: a field both in person_fields and in dropped_fields"
            )
        if type(agent.repeats_creation) is not bool:
            raise RuntimeError(f"{package}.{name}: repeats_creation is not a bool")
        found[name] = Known(agent, _words(module, f"{package}.{name}"))
    return found


def _source(source: str) -> bool:
    match = SOURCE.fullmatch(source)
    return match is not None and HOST.match(match["host"]) is not None


def find_stand(paths: Iterable[str], package: str) -> Stand | None:
    """The one ``Stand`` among the packages of ``paths``, or ``None``."""
    found: list[Stand] = []
    for name, module in _packages(paths, package):
        stand: object = getattr(module, "STAND", None)
        if stand is None:
            continue
        if not isinstance(stand, Stand) or stand.name != name:
            raise RuntimeError(f"{package}.{name}: STAND is not a Stand of its name")
        if set(stand.sources) != DIRECTIVES or not all(
            _source(source) for given in stand.sources.values() for source in given
        ):
            raise RuntimeError(f"{package}.{name}: the sources of STAND are not https")
        _words(module, f"{package}.{name}")
        found.append(stand)
    if len(found) > 1:
        raise RuntimeError(f"{package}: more than one STAND")
    return found[0] if found else None


def discover() -> Mapping[str, Known]:
    """The adapters of this build."""
    return find(agents.__path__, agents.__name__)


def discover_stand() -> Stand | None:
    """The measurement this build carries, if any (DM-368)."""
    return find_stand(agents.__path__, agents.__name__)
