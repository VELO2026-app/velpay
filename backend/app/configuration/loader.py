"""Read the configuration package, check it, and take the instance's profile.

One loader for the start and for the check of the package before a deploy
(``python -m app.validate velpay-config <dir>``): what the check passes, the
start reads the same way.

``read_set`` -- the form of the whole set, every profile, in a directory that
holds nothing else of the instance (the check runs in a throwaway container
with no network and no environment of the instance but the path):

* the directory exists and holds ``primer-package.yaml``, ``connections.yaml``
  and ``profiles/`` with at least one ``<label>.yaml``; ``agents/``, where a
  connection has an agent; ``*.md`` may lie in its root; an entry whose name
  starts with ``.`` is the repository's (the package is a git worktree on the
  box: ``.git``, ``.github``) and is not read; any other entry is refused;
* a YAML file is one mapping, without a key twice;
* each file has the form of its model (``app.configuration.models``);
* a type of an agent (DM-371) is ``agents/<type>.yaml`` in the form of the
  bricks (``app.agents.registry``), its timeouts lower than the core's; every
  body of ``agents/<type>.samples.yaml`` comes to the verdict it says, and
  every row of the type's table that says ``approved``, and every row of its
  refusals of an order (DM-392), is shown by one (TZ 10.1) -- at the
  start as in the check: one reading;
* a connection's type is one of these, and its ``params`` pass the type's
  schema;
* a channel names a connection of the set and a method of the connection's
  agent, and its ``id`` holds no word of any agent's dictionary.

``resolve`` -- the instance's part, at the start: the profile of
``VELPAY_PROFILE`` is in the set (or the start is refused), and the entries
of ``VELPAY_CONNECTION_SECRETS`` are judged connection by connection -- a
fault of one never refuses the start (TZ 10.4, DM-327; the state of what was
found is ``ActiveProfile.secrets``, ``app.connection_secrets``):

* an enabled connection a channel of the profile names, with an entry that
  is an object of strings passing its agent's schema of secrets, is offered:
  new payments go to it;
* such a connection with no entry is ``missing``, with an entry of another
  form ``malformed``: it gets no adapter -- its payments wait as any with no
  adapter (DM-285, ``stranded``), every other connection works;
* every other connection of the package whose entry is there and of the
  form -- switched off, or no longer named by the profile (TZ 10.10) -- gets
  an adapter too: it is finishing (DM-285), it takes no new payment, but the
  callbacks and the reconciliation of the payments started on it go on
  until they end. The first step of the reconciliation lets go of the
  adapter of one with no payment started (``ActiveProfile.let_go``,
  ``app.reconcile``); of a wrong form, it is ``malformed`` too;
* an entry of a connection not in the package is ``extra``: never read.

The channels of the profile are priced by ``VELPAY_CHANNEL_TARIFFS`` (DM-330,
``app.channel_tariffs``), channel by channel: a channel whose tariff is of
the form is in ``ActiveProfile.profile`` with its fee and limits; one with
no tariff on an enabled connection is ``missing``, one with a tariff of
another form ``malformed`` -- neither is offered, every other channel is; a
tariff of a channel the profile does not have is ``extra``, never read. The
connections the profile names are those of every channel of the package,
priced or not: a key of such a connection is never extra (DM-327).

Its fingerprint is the sha256 of the canonical JSON of the profile of the
start -- its channels with their tariffs -- with the connections it names and
the types of agents they are of (DM-371: a table of money changed is seen in
``/health``), the label with it: comments, the order of keys and the other
profiles do not change it; a tariff changed does.

Every problem found is reported at once; none carries a secret's value.
"""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel, ValidationError

from app.agents.boundary import TIMEOUTS
from app.agents.interface import Connection as AdapterConnection
from app.agents.interface import EmbeddedForm
from app.agents.registry import (
    AGENT_FILE,
    SAMPLES_FILE,
    Known,
    known_of,
    sample_problems,
    shown_rows,
)
from app.channel_tariffs import TariffsState, priced
from app.config import PROFILE_LABEL
from app.configuration.models import (
    IDENT_PATTERN,
    Channel,
    Connection,
    Connections,
    PackageManifest,
    PackageProfile,
    Profile,
)
from app.connection_secrets import SecretsState

MANIFEST = "primer-package.yaml"
CONNECTIONS = "connections.yaml"
PROFILES = "profiles"
PROFILE_SUFFIX = ".yaml"
AGENTS = "agents"
AGENT_SUFFIX = ".yaml"
SAMPLES_SUFFIX = ".samples.yaml"


class ConfigError(Exception):
    """The configuration cannot be taken: every problem, one per line."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class ConfigSet:
    """A checked package: the types of agents by name, connections by
    identifier, profiles by label."""

    agents: Mapping[str, Known]
    connections: Mapping[str, Connection]
    profiles: Mapping[str, PackageProfile]


@dataclass(frozen=True)
class ActiveProfile:
    """The instance's profile, taken at the start."""

    label: str
    profile: Profile
    """The profile of the start: the channels whose tariff is of the form,
    priced (DM-330)."""
    connections: Mapping[str, Connection]
    """Every connection a channel of the profile names, enabled or not."""
    adapters: dict[str, AdapterConnection]
    """What each connection's adapter gets: its own secrets only. An offered
    connection's, and a finishing one's (DM-285) until it is let go."""
    finishing: dict[str, Connection]
    """The connections of the package with an adapter that are not offered:
    switched off, or not named by the profile (TZ 10.10, DM-285). Their
    started payments are finished; no new one goes to them."""
    package: frozenset[str]
    """The identifiers of every connection of the package: what is not here
    is gone from it."""
    agents: Mapping[str, Known]
    """The types of agents of the package, by name (DM-371)."""
    fingerprint: str
    secrets: SecretsState
    """What was found in ``VELPAY_CONNECTION_SECRETS`` (DM-327)."""
    tariffs: TariffsState
    """What was found in ``VELPAY_CHANNEL_TARIFFS`` (DM-330)."""

    def connection(self, ident: str) -> Connection:
        """The settings of a connection of the profile or a finishing one."""
        found = self.connections.get(ident)
        return found if found is not None else self.finishing[ident]

    def forms(self) -> dict[str, EmbeddedForm]:
        """The form the page puts up itself, by the channels of the profile
        whose agent has one (DM-372)."""
        found = {
            channel.id: self.agents[
                self.connections[channel.connection].type
            ].agent.embedded
            for channel in self.profile.channels
        }
        return {ident: form for ident, form in found.items() if form is not None}

    def let_go(self, ident: str) -> None:
        """A finishing connection with no payment started (DM-327): its entry
        -- the key -- leaves the memory; a key of a connection the profile
        does not name is ``extra``, one the profile names (switched off) is
        kept in the passport for when it is switched on: no alarm."""
        del self.adapters[ident]
        del self.finishing[ident]
        self.secrets.let_go(ident, extra=ident not in self.connections)


def _twice(node: object) -> list[str]:
    """Every key written twice in one mapping of a composed YAML document."""
    found: list[str] = []
    if isinstance(node, yaml.MappingNode):
        seen: set[tuple[str, str]] = set()
        for key, value in node.value:
            if isinstance(key, yaml.ScalarNode):
                mark = (str(key.tag), str(key.value))
                if mark in seen:
                    found.append(str(key.value))
                seen.add(mark)
            found += _twice(value)
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            found += _twice(item)
    return found


def _load(path: Path, where: str, problems: list[str]) -> object:
    """The one document of a YAML file; a problem and ``None`` if it is not
    one mapping."""
    try:
        text = path.read_text(encoding="utf-8")
        twice = _twice(yaml.compose(text, Loader=yaml.SafeLoader))
        loaded: object = yaml.safe_load(text)
    except UnicodeDecodeError:
        problems.append(f"{where}: not UTF-8")
        return None
    except yaml.YAMLError as error:
        problems.append(f"{where}: not YAML: {_one_line(str(error))}")
        return None
    if twice:
        problems.append(f"{where}: a key twice in one mapping: {sorted(set(twice))}")
        return None
    if not isinstance(loaded, dict):
        problems.append(f"{where}: not a mapping")
        return None
    return loaded


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _errors(where: str, error: ValidationError, within: str = "") -> list[str]:
    """The problems of a model's refusal: the field (under ``within``) and the
    reason."""
    out = []
    for item in error.errors(include_input=False, include_url=False):
        at = ".".join([within, *(str(part) for part in item["loc"])]).strip(".")
        out.append(f"{where}: {at or '(the document)'}: {item['msg']}")
    return out


def _validated[M: BaseModel](
    model: type[M], data: object, where: str, problems: list[str]
) -> M | None:
    try:
        return model.model_validate(data)
    except ValidationError as error:
        problems.extend(_errors(where, error))
        return None


def _entries(directory: Path, problems: list[str]) -> None:
    """The root holds the package's files and nothing else of its own."""
    for entry in sorted(directory.iterdir()):
        name = entry.name
        if name.startswith("."):
            continue
        if name in (MANIFEST, CONNECTIONS) and entry.is_file():
            continue
        if name in (PROFILES, AGENTS) and entry.is_dir():
            continue
        if name.endswith(".md") and entry.is_file():
            continue
        problems.append(f"{name}: not a file of the package")


def _profiles(directory: Path, problems: list[str]) -> dict[str, PackageProfile]:
    folder = directory / PROFILES
    if not folder.is_dir():
        problems.append(f"{PROFILES}/: no such directory")
        return {}
    found: dict[str, PackageProfile] = {}
    files = sorted(folder.iterdir())
    if not files:
        problems.append(f"{PROFILES}/: no profile")
    for entry in files:
        where = f"{PROFILES}/{entry.name}"
        label = entry.name.removesuffix(PROFILE_SUFFIX)
        named = entry.name.endswith(PROFILE_SUFFIX) and PROFILE_LABEL.fullmatch(label)
        if not entry.is_file() or not named:
            problems.append(
                f"{where}: not a profile -- <label>{PROFILE_SUFFIX},"
                f" the label ^{PROFILE_LABEL.pattern}$"
            )
            continue
        data = _load(entry, where, problems)
        if data is None:
            continue
        profile = _validated(PackageProfile, data, where, problems)
        if profile is not None:
            found[label] = profile
    return found


def _agent_types(directory: Path, problems: list[str]) -> dict[str, Known]:
    """The types of agents of ``agents/``, each with its samples run."""
    folder = directory / AGENTS
    if not folder.is_dir():
        return {}
    named: dict[str, Path] = {}
    samples: dict[str, Path] = {}
    for entry in sorted(folder.iterdir()):
        kept, suffix = (
            (samples, SAMPLES_SUFFIX)
            if entry.name.endswith(SAMPLES_SUFFIX)
            else (named, AGENT_SUFFIX)
        )
        name = entry.name.removesuffix(suffix)
        if (
            not entry.is_file()
            or not entry.name.endswith(suffix)
            or re.fullmatch(IDENT_PATTERN, name) is None
        ):
            problems.append(
                f"{AGENTS}/{entry.name}: not a type of an agent --"
                f" <type>{AGENT_SUFFIX} or <type>{SAMPLES_SUFFIX}"
            )
            continue
        kept[name] = entry
    problems += [
        f"{AGENTS}/{path.name}: samples of no type"
        for name, path in samples.items()
        if name not in named
    ]
    found: dict[str, Known] = {}
    for name, path in named.items():
        known = _agent_type(name, path, samples.get(name), problems)
        if known is not None:
            found[name] = known
    return found


def _agent_type(
    name: str, path: Path, samples: Path | None, problems: list[str]
) -> Known | None:
    where = f"{AGENTS}/{path.name}"
    data = _load(path, where, problems)
    given = None if data is None else _validated(AGENT_FILE, data, where, problems)
    if given is None:
        return None
    known = known_of(name, given)
    problems += [
        f"{where}: timeouts.{call}: more than the core's {TIMEOUTS[call]:g} s"
        for call, limit in known.agent.timeouts.items()
        if limit > TIMEOUTS[call]
    ]
    if samples is None:
        if shown_rows(given):
            problems.append(f"{AGENTS}/{name}{SAMPLES_SUFFIX}: no such file")
        return known
    where = f"{AGENTS}/{samples.name}"
    data = _load(samples, where, problems)
    checked = None if data is None else _validated(SAMPLES_FILE, data, where, problems)
    if checked is not None:
        problems += [f"{where}: {p}" for p in sample_problems(known, given, checked)]
    return known


def _agent_problems(
    connections: Mapping[str, Connection], agents: Mapping[str, Known]
) -> list[str]:
    """Each connection's type is one of the package's, its params pass the
    type's schema."""
    problems: list[str] = []
    for ident, connection in sorted(connections.items()):
        where = f"{CONNECTIONS}: connections.{ident}"
        known = agents.get(connection.type)
        if known is None:
            problems.append(f"{where}.type: {connection.type!r} is no agent's type")
            continue
        try:
            known.agent.params.model_validate(connection.params)
        except ValidationError as error:
            problems.extend(_errors(CONNECTIONS, error, f"connections.{ident}.params"))
    return problems


def _channel_problems(
    label: str,
    profile: PackageProfile,
    connections: Mapping[str, Connection],
    agents: Mapping[str, Known],
) -> list[str]:
    """Each channel names a connection of the set, a method of its agent, and
    no word of an agent."""
    problems: list[str] = []
    words = {word: name for name, known in agents.items() for word in known.words}
    for number, channel in enumerate(profile.channels):
        where = f"{PROFILES}/{label}{PROFILE_SUFFIX}: channels.{number}"
        for word, name in sorted(words.items()):
            if word in channel.id.lower():
                problems.append(
                    f"{where}.id: {channel.id!r} holds {word!r} of the agent {name}"
                )
        connection = connections.get(channel.connection)
        if connection is None:
            problems.append(
                f"{where}.connection: {channel.connection!r} is no connection"
            )
            continue
        known = agents.get(connection.type)
        if known is not None and channel.method not in known.agent.methods:
            problems.append(
                f"{where}.method: {channel.method!r} is no method of"
                f" {connection.type!r}"
            )
    return problems


def read_set(directory: Path, agents: Mapping[str, Known]) -> ConfigSet:
    """The checked set of ``directory``; ``ConfigError`` with every problem.
    ``agents`` -- types given beside the package's, none on a server: the
    strict fake of the tests is one; a name in both is refused."""
    if not directory.is_dir():
        raise ConfigError([f"{directory}: no such directory"])
    problems: list[str] = []
    _entries(directory, problems)

    manifest = directory / MANIFEST
    if manifest.is_file():
        data = _load(manifest, MANIFEST, problems)
        if data is not None:
            _validated(PackageManifest, data, MANIFEST, problems)
    else:
        problems.append(f"{MANIFEST}: no such file")

    found = _agent_types(directory, problems)
    problems += [
        f"{AGENTS}/{name}{AGENT_SUFFIX}: a type given twice"
        for name in sorted(found.keys() & agents.keys())
    ]
    agents = {**agents, **found}

    connections: dict[str, Connection] = {}
    path = directory / CONNECTIONS
    if path.is_file():
        data = _load(path, CONNECTIONS, problems)
        if data is not None:
            checked = _validated(Connections, data, CONNECTIONS, problems)
            if checked is not None:
                connections = dict(checked.connections)
                problems += _agent_problems(connections, agents)
    else:
        problems.append(f"{CONNECTIONS}: no such file")

    profiles = _profiles(directory, problems)
    for label, profile in sorted(profiles.items()):
        problems += _channel_problems(label, profile, connections, agents)
    if problems:
        raise ConfigError(problems)
    return ConfigSet(agents=agents, connections=connections, profiles=profiles)


def fingerprint(
    label: str,
    profile: Profile,
    connections: Mapping[str, Connection],
    agents: Mapping[str, Known],
) -> str:
    """``sha256:<hex>`` of the canonical JSON of what the instance takes."""
    document = {
        "label": label,
        "profile": profile.model_dump(mode="json"),
        "connections": {
            ident: connection.model_dump(mode="json")
            for ident, connection in sorted(connections.items())
        },
        "agents": {
            name: dict(agents[name].data)
            for name in sorted({c.type for c in connections.values()})
        },
    }
    text = json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def of_form(entry: object, schema: type[BaseModel]) -> BaseModel | list[str]:
    """The entry as its agent's secrets, or its problems: an object of
    strings (TZ 10.4), then the agent's schema; a problem is the path of a
    field and its kind, never a value."""
    if not isinstance(entry, dict) or not all(
        isinstance(value, str) for value in entry.values()
    ):
        return ["(the entry): not an object of strings"]
    try:
        return schema.model_validate(entry)
    except ValidationError as error:
        return [
            f"{'.'.join(str(part) for part in item['loc']) or '(the entry)'}:"
            f" {item['type']}"
            for item in error.errors(include_input=False, include_url=False)
        ]


def resolve(
    config: ConfigSet,
    label: str,
    secrets: Mapping[str, object],
    agents: Mapping[str, Known],
    *,
    tariffs: Mapping[str, object],
    unreadable: bool = False,
    tariffs_unreadable: bool = False,
) -> ActiveProfile:
    """The profile of ``label`` with the connections it names; ``secrets`` is
    ``VELPAY_CONNECTION_SECRETS`` read (``app.connection_secrets.read``),
    ``agents`` -- the types of the set (``ConfigSet.agents``),
    ``unreadable`` -- it was not JSON of an object, and no entry came;
    ``tariffs`` is ``VELPAY_CHANNEL_TARIFFS`` read
    (``app.channel_tariffs.read``), ``tariffs_unreadable`` the same. A
    profile not in the set is ``ConfigError``; whatever the entries are, the
    start goes on, what was found in ``ActiveProfile.secrets`` and
    ``ActiveProfile.tariffs``."""
    package_profile = config.profiles.get(label)
    if package_profile is None:
        raise ConfigError([f"VELPAY_PROFILE: no profile {label!r} in the package"])
    named = {channel.connection for channel in package_profile.channels}
    connections = {ident: config.connections[ident] for ident in sorted(named)}
    state = SecretsState(unreadable=unreadable)
    adapters: dict[str, AdapterConnection] = {}
    finishing: dict[str, Connection] = {}
    for ident, connection in sorted(config.connections.items()):
        offered = ident in connections and connection.enabled
        if ident not in secrets:
            if offered:
                state.missing.add(ident)
            continue
        known = agents[connection.type]
        given = of_form(secrets[ident], known.agent.secrets)
        if isinstance(given, list):
            state.malformed[ident] = given
            continue
        adapters[ident] = AdapterConnection(
            id=ident,
            params=known.agent.params.model_validate(connection.params),
            secrets=given,
        )
        if not offered:
            finishing[ident] = connection
    state.extra.update(ident for ident in secrets if ident not in config.connections)
    found = TariffsState(unreadable=tariffs_unreadable)
    channels: list[Channel] = []
    for channel in package_profile.channels:
        if channel.id not in tariffs:
            if connections[channel.connection].enabled:
                found.missing.add(channel.id)
            continue
        tariff = priced(tariffs[channel.id], package_profile.currency)
        if isinstance(tariff, list):
            found.malformed[channel.id] = tariff
            continue
        fee, limits = tariff
        channels.append(Channel(**dict(channel), limits=limits, fee=fee))
    ids = {channel.id for channel in package_profile.channels}
    found.extra.update(ident for ident in tariffs if ident not in ids)
    profile = Profile(currency=package_profile.currency, channels=channels)
    return ActiveProfile(
        label=label,
        profile=profile,
        connections=connections,
        adapters=adapters,
        finishing=finishing,
        package=frozenset(config.connections),
        agents=agents,
        fingerprint=fingerprint(label, profile, connections, agents),
        secrets=state,
        tariffs=found,
    )


def load(
    directory: Path,
    label: str,
    secrets: Mapping[str, object],
    agents: Mapping[str, Known],
    *,
    tariffs: Mapping[str, object],
    unreadable: bool = False,
    tariffs_unreadable: bool = False,
) -> ActiveProfile:
    """The start's whole reading: the set's form, then the instance's part."""
    config = read_set(directory, agents)
    return resolve(
        config,
        label,
        secrets,
        config.agents,
        tariffs=tariffs,
        unreadable=unreadable,
        tariffs_unreadable=tariffs_unreadable,
    )
