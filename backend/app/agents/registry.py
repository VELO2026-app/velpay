"""The registry: the one module that knows the bricks and the packages of
``app.agents`` (TZ 10.14).

A type of an agent is data (DM-371, TZ 10.1): a file ``agents/<type>.yaml``
of the configuration package, in the form of the bricks
(``app.agents.bricks.form``, exported as ``AGENT_FILE``). ``known_of`` makes
of it what the core reads -- an ``AgentType`` whose adapter is the bricks set
by the data, and the agent's words. No type is in this build: with no
package there is no agent. ``sample_problems`` runs the bodies recorded
beside the type through that adapter, with no network: a table of money that
takes a body for something else is refused (TZ 10.1), and so is a refusal of an
order with no body that shows it (DM-392).

A package right under ``app.agents`` may declare ``STAND`` (a ``Stand``,
DM-368): the measurement of an agent's embedded form on a test server.
``find_stand`` finds it by walking the packages and names none: it has its
``words.txt``, and there is one at most, for one page. It is no type of an
agent -- no connection and no channel can be of it; a type of the package may
have its name (DM-372): the entry of its keys is ``stand-<name>``, never a
connection's.
"""

import importlib
import pkgutil
import re
import uuid
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import partial
from importlib.resources import files
from types import ModuleType
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError, create_model
from pydantic import Field as ModelField
from pydantic.functional_validators import AfterValidator

from app import agents
from app.agents.bricks.adapter import Agent, Reader, now
from app.agents.bricks.form import (
    DIRECTIVES,
    HOST,
    PAGES,
    SOURCE,
    AgentFile,
    CallbackSample,
    CreateSample,
    HeaderSignature,
    SamplesFile,
    StatusSample,
)
from app.agents.bricks.money import FormError
from app.agents.interface import (
    AgentType,
    CallbackRefused,
    Connection,
    EmbeddedForm,
    Lifetime,
    NotOurs,
    OrderOdd,
    OrderRefusedError,
    Stand,
    Unknown,
    Verified,
)

DICTIONARY = "words.txt"


@dataclass(frozen=True)
class Known:
    """A type of an agent: what the core reads of it, its dictionary, lower
    case, and its data as the package gives it -- a part of the fingerprint of
    the configuration."""

    agent: AgentType
    words: frozenset[str]
    data: Mapping[str, JsonValue] = field(default_factory=dict)


def read_words(text: str) -> frozenset[str]:
    """The words of a dictionary: one per line, ``#`` starts a comment --
    the form the guard of the agents' words reads (ci/check_agent_words.py)."""
    words = set()
    for line in text.splitlines():
        word = line.split("#", 1)[0].strip()
        if word:
            words.add(word.lower())
    return frozenset(words)


def _words(module: ModuleType, where: str) -> frozenset[str]:
    """The dictionary of a package of a ``Stand``."""
    dictionary = files(module) / DICTIONARY
    if not dictionary.is_file():
        raise RuntimeError(f"{where}: no {DICTIONARY}")
    words = read_words(dictionary.read_text(encoding="utf-8"))
    if not words:
        raise RuntimeError(f"{where}: {DICTIONARY} has no word")
    return words


def _packages(paths: Iterable[str], package: str) -> Iterator[tuple[str, ModuleType]]:
    """Every package of ``paths``."""
    for info in pkgutil.iter_modules(list(paths)):
        if info.ispkg:
            yield info.name, importlib.import_module(f"{package}.{info.name}")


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


def discover_stand() -> Stand | None:
    """The measurement this build carries, if any (DM-368)."""
    return find_stand(agents.__path__, agents.__name__)


# -- a type of an agent given by data (DM-371) -----------------------------------

AGENT_FILE: Final[type[BaseModel]] = AgentFile
"""The form of ``agents/<type>.yaml``."""
SAMPLES_FILE: Final[type[BaseModel]] = SamplesFile
"""The form of ``agents/<type>.samples.yaml``."""

DOMAIN = re.compile(r"([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")


def _domain(value: str) -> str:
    """A lower-case DNS name: no scheme, port or path."""
    if len(value) > 253 or DOMAIN.fullmatch(value) is None:
        raise ValueError("not a lower-case domain name")
    return value


Text = Annotated[str, ModelField(min_length=1, max_length=255)]
Secret = Annotated[str, ModelField(min_length=1)]
KINDS: Final = {"text": Text, "domain": Annotated[str, AfterValidator(_domain)]}
Page = Literal["frame", "external"]
EmbeddedPage = Literal["embedded"]


class _Given(BaseModel):
    """What a connection gives its agent: each field under the agent's name."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class _Hidden(_Given):
    """The secrets of a connection: no text of it shows a value."""

    def __repr__(self) -> str:
        names = [f.alias for f in type(self).model_fields.values()]
        return f"Secrets({', '.join(f'{name}=...' for name in names)})"

    __str__ = __repr__


def _model(
    title: str, base: type[_Given], fields: Mapping[str, object]
) -> type[BaseModel]:
    """A closed model of ``fields``, by the agent's names (aliases: a name of
    the agent's is never a name of the model's own)."""
    made: dict[str, object] = {
        f"field_{name}": (kind, ModelField(alias=name)) for name, kind in fields.items()
    }
    return create_model(title, __base__=base, **made)  # type: ignore[call-overload,no-any-return]


def _pages(methods: frozenset[str], *, embedded: bool) -> object:
    """``pages`` names exactly the agent's methods: no default, none more; an
    agent with an embedded form has no other way to it (DM-372)."""

    def every(pages: dict[str, str]) -> dict[str, str]:
        missing = sorted(methods - set(pages))
        extra = sorted(set(pages) - methods)
        if missing or extra:
            raise ValueError(
                f"pages names exactly the methods {sorted(methods)}:"
                f" missing {missing}, extra {extra}"
            )
        return pages

    kind = dict[str, EmbeddedPage] if embedded else dict[str, Page]
    return Annotated[kind, AfterValidator(every)]


def known_of(name: str, given: BaseModel) -> Known:
    """The type ``name`` of a checked file (``AGENT_FILE``)."""
    if not isinstance(given, AgentFile):
        raise TypeError("not the file of an agent")
    methods = frozenset(given.methods)
    params: dict[str, object] = {n: KINDS[kind] for n, kind in given.params.items()}
    form = given.embedded
    params[PAGES] = _pages(methods, embedded=form is not None)
    secrets: dict[str, object] = dict.fromkeys(given.secrets, Secret)
    return Known(
        agent=AgentType(
            name=name,
            params=_model("Params", _Given, params),
            secrets=_model("Secrets", _Hidden, secrets),
            methods=methods,
            external_hosts=frozenset(given.external_hosts),
            factory=partial(Agent, given),
            person_fields=frozenset(given.person_fields),
            dropped_fields=frozenset(given.dropped_fields),
            timeouts={call: limit for call, limit in given.timeouts.items()},
            lifetime=Lifetime(min_s=given.lifetime.min_s, max_s=given.lifetime.max_s),
            repeats_creation=given.create.repeat is not None,
            embedded=None
            if form is None
            else EmbeddedForm(
                script=form.script,
                start=form.start,
                create=form.create,
                option=form.option,
                sources={name: tuple(some) for name, some in form.sources.items()},
            ),
        ),
        words=frozenset(word.lower() for word in given.words),
        # What the file says and no more: a field the form gained since leaves
        # the fingerprint of a type that does not name it as it was (DM-372).
        data=given.model_dump(mode="json", exclude_unset=True),
    )


def approved_rows(given: BaseModel) -> frozenset[int]:
    """The rows of the outcomes that say money was paid."""
    if not isinstance(given, AgentFile):
        raise TypeError("not the file of an agent")
    rows = given.outcomes.rows
    return frozenset(n for n, row in enumerate(rows) if row.then == "approved")


def shown_rows(given: BaseModel) -> bool:
    """Whether the file has a row a sample must show: of money paid, or of a
    refusal of an order."""
    return bool(approved_rows(given)) or (
        isinstance(given, AgentFile) and bool(given.create.refused)
    )


def _created(reader: Reader, sample: CreateSample) -> str:
    """The verdict of an answer to a creation."""
    try:
        reader.read_created(sample.http_status, sample.body.encode("utf-8"))
    except OrderRefusedError:
        return "refused"
    except FormError:
        return "not_in_form"
    return "page"


def _came_to(
    reader: Reader, sample: CallbackSample | StatusSample
) -> tuple[str, int | None, str | None, bool]:
    """The verdict of a sample, its money, and whether it is of its order."""
    body, order = sample.body.encode("utf-8"), uuid.UUID(sample.order)
    try:
        answer = (
            reader.read_callback(
                body, sample.headers, now() if sample.at is None else sample.at
            )
            if isinstance(sample, CallbackSample)
            else reader.read_status(sample.http_status, body, order)
        )
    except FormError:
        return "form", None, None, True
    match answer:
        case Verified():
            mine = answer.payment_id == order
            return answer.result, answer.amount, answer.currency, mine
        case Unknown():
            return "unknown", None, None, True
        case OrderOdd():
            return "order_odd", None, None, True
        case NotOurs():
            return "not_ours", None, None, True
        case CallbackRefused():
            return answer.reason, None, None, True


def sample_problems(known: Known, given: BaseModel, samples: BaseModel) -> list[str]:
    """What of the samples does not come to what they say, and every row of
    the outcomes that says ``approved`` with no sample in it: a payment the
    table takes is shown by a body of the agent (TZ 10.1); and every row
    of ``create.refused`` with none (DM-392). A problem names no value of a
    secret."""
    if not isinstance(given, AgentFile) or not isinstance(samples, SamplesFile):
        raise TypeError("not the files of an agent")
    try:
        connection = Connection(
            id="samples",
            params=known.agent.params.model_validate(samples.params),
            secrets=known.agent.secrets.model_validate(samples.secrets),
        )
    except ValidationError as error:
        return [
            f"{'.'.join(map(str, item['loc']))}: {item['type']}"
            for item in error.errors(include_input=False, include_url=False)
        ]
    reader = Reader(given, connection)
    problems: list[str] = []
    shown: set[int | None] = set()
    refusals: set[int | None] = set()
    whole = isinstance(given.readings[given.callback.read].signature, HeaderSignature)
    for number, sample in enumerate(samples.samples):
        if isinstance(sample, CreateSample):
            said = _created(reader, sample)
            if said != sample.verdict:
                problems.append(f"samples.{number}: {said}, expected {sample.verdict}")
            elif said == "refused":
                body = sample.body.encode("utf-8")
                refusals.add(reader.refused_row(sample.http_status, body))
            continue
        if isinstance(sample, CallbackSample) and (
            (sample.at is not None) != whole or bool(sample.headers) != whole
        ):
            problems.append(
                f"samples.{number}: headers and at are of a body signed in a header"
            )
            continue
        verdict, amount, currency, mine = _came_to(reader, sample)
        expected = (sample.verdict, sample.amount, sample.currency, True)
        if (verdict, amount, currency, mine) != expected:
            problems.append(
                f"samples.{number}: {verdict} {amount} {currency}"
                f"{'' if mine else ' of another order'}, expected"
                f" {sample.verdict} {sample.amount} {sample.currency}"
            )
        elif verdict == "approved":
            shown.add(reader.row(sample.call, sample.body.encode("utf-8")))
    problems += [
        f"no sample of outcomes.rows.{row}, which says approved"
        for row in sorted(approved_rows(given) - shown)
    ]
    problems += [
        f"no sample of create.refused.{row}"
        for row in range(len(given.create.refused))
        if row not in refusals
    ]
    return problems
