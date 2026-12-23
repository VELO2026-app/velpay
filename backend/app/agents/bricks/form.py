"""The form of an agent described by data: ``agents/<type>.yaml`` of the
configuration package and ``agents/<type>.samples.yaml`` beside it (DM-371).

Strict: an unknown field, a ``kind`` off its list, a value of another type is
refused; so is a name that points at nothing -- a parameter, a secret, a
field of a request or a column that is not declared. No default stands for
anything of money (par0 3).

A path to a field of the agent's JSON is the names from the root joined by a
dot: ``currency``, ``data.object.status``. A field that is not there, or that
is no string nor number, has no value.

A field money stands on -- the reference, the amount, the currency, a column
of the outcomes, a value the connection expects -- must be under the
signature of the reading: what is not signed is not the agent's word.
"""

import re
from collections.abc import Iterable, Mapping
from typing import Annotated, Final, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    model_validator,
)

from app.agents.interface import Result

Name = Annotated[str, StringConstraints(min_length=1, max_length=100)]
"""A name of the agent's or a text sent as it is."""
Word = Annotated[str, StringConstraints(pattern=r"^\S{1,100}$")]
Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9]{0,62}$")]
"""A name of a parameter, a secret or a column."""
Method = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")]
"""A method a channel names: the core's identifier."""
FieldPath = Annotated[
    str, StringConstraints(pattern=r"^[^.\s]+(\.[^.\s]+)*$", max_length=200)
]
Tag = Annotated[str, StringConstraints(pattern=r"^[a-z]{2,8}$")]
"""The primary subtag of BCP 47."""

HOST: Final = re.compile(
    r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?\Z"
)
"""A lower-case DNS name of two labels at least, the last not numeric."""
Host = Annotated[
    str,
    StringConstraints(
        max_length=253,
        pattern=r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+"
        r"[a-z]([a-z0-9-]{0,61}[a-z0-9])?$",
    ),
]
Url = Annotated[str, StringConstraints(max_length=500)]
_URL: Final = re.compile(r"https://(?P<host>[^/?#]+)(?P<rest>[/?#]\S*)?")


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _twice(names: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    return sorted({n for n in names if n in seen or seen.add(n)})  # type: ignore[func-returns-value]


# -- the signature (brick 1) and the amount (brick 3) --------------------------

HashName = Literal["md5"]


class Signature(_Closed):
    """How the agent and velpay sign: the texts of the fields, in the order
    each place names them, joined by ``separator``."""

    kind: Literal["hmac"]
    hash: HashName
    separator: Annotated[str, StringConstraints(min_length=1, max_length=5)]
    key: Key = Field(description="the secret of the connection that is the key")


class Amount(_Closed):
    """How the agent writes money."""

    kind: Literal["decimal", "minor"] = Field(
        description="decimal: a number of major units; minor: whole minor units"
    )
    currency: Literal["upper", "lower"] = Field(
        description="the case of the ISO 4217 code"
    )


# -- the sources of a field (brick 2) ------------------------------------------


class Const(_Closed):
    """A text or a whole number sent as it is."""

    kind: Literal["const"]
    value: Name | int


class Param(_Closed):
    """A parameter of the connection."""

    kind: Literal["param"]
    name: Key


class Reference(_Closed):
    """velpay's payment id, the order's reference at the agent; in a reply,
    the reference of the callback."""

    kind: Literal["reference"]


class Payment(_Closed):
    """A field of the payment asked for: ``amount`` in the agent's form,
    ``method`` and ``lang`` in the agent's codes."""

    kind: Literal["payment"]
    field: Literal[
        "amount",
        "currency",
        "method",
        "lang",
        "item_name",
        "callback_url",
        "lifetime_s",
    ]


class Moment(_Closed):
    """Now, in seconds of Unix time; one moment for a whole request."""

    kind: Literal["time"]


class Signed(_Closed):
    """The signature of the fields ``of`` this same request, in that order."""

    kind: Literal["signature"]
    of: list[Name] = Field(min_length=1)


Asked = Annotated[
    Const | Param | Reference | Moment | Signed, Field(discriminator="kind")
]
Created = Annotated[
    Const | Param | Reference | Payment | Moment | Signed, Field(discriminator="kind")
]


def _signs(fields: Mapping[str, object], where: str) -> None:
    """Every signature of a request is of fields of it, itself no signature,
    each named once."""
    for name, source in fields.items():
        if not isinstance(source, Signed):
            continue
        plain = {n for n, s in fields.items() if not isinstance(s, Signed)}
        strange = sorted(set(source.of) - plain)
        if strange:
            raise ValueError(f"{where}.{name} signs {strange}, no field of it")
        if _twice(source.of):
            raise ValueError(f"{where}.{name} signs twice: {_twice(source.of)}")


class Create(_Closed):
    """The creation of a payment: a POST whose answer, 200 and a JSON object,
    holds the address of the agent's page at ``page``."""

    url: Url
    kind: Literal["form", "json"]
    fields: dict[Name, Created] = Field(min_length=1)
    page: FieldPath

    @model_validator(mode="after")
    def _form(self) -> Self:
        _signs(self.fields, "fields")
        return self


# -- what is read of an answer -------------------------------------------------


class ReadSignature(_Closed):
    """The signature inside a body: at ``path``, of the texts ``of``."""

    kind: Literal["field"]
    path: FieldPath
    of: list[FieldPath] = Field(min_length=1)


class Expected(_Closed):
    """A field that must be the connection's parameter: another merchant's
    answer is not this connection's."""

    path: FieldPath
    param: Key


class Logged(_Closed):
    """The columns the log writes as the agent's status and code of reason."""

    status: Key
    reason: Key


class Reading(_Closed):
    """How a body of the agent is read, a callback's or an answer's."""

    signature: ReadSignature
    expects: list[Expected]
    reference: FieldPath
    amount: FieldPath
    currency: FieldPath
    columns: dict[Key, FieldPath] = Field(min_length=1)
    log: Logged

    @model_validator(mode="after")
    def _form(self) -> Self:
        twice = _twice(self.signature.of)
        if twice:
            raise ValueError(f"signature.of names twice: {twice}")
        money = {
            self.reference,
            self.amount,
            self.currency,
            *self.columns.values(),
            *(expected.path for expected in self.expects),
        }
        loose = sorted(money - set(self.signature.of))
        if loose:
            raise ValueError(f"money stands on {loose}, not under the signature")
        strange = sorted({self.log.status, self.log.reason} - set(self.columns))
        if strange:
            raise ValueError(f"log names {strange}, no column")
        return self


# -- "not found" (brick 5) -----------------------------------------------------


class NotFoundByField(_Closed):
    """The agent has no such order: the column ``column`` is ``number`` by its
    value (``1127``, ``"1127"``, ``1127.0``) and every column of ``when`` is
    exactly as written. The number with anything else in ``when`` is an answer
    not seen: the order is odd, never unknown and never an outcome."""

    kind: Literal["field"]
    column: Key
    number: int
    when: dict[Key, str] = Field(min_length=1)


class NotFoundByHttp(_Closed):
    """The agent has no such order: its answer has this HTTP status."""

    kind: Literal["http"]
    status: int = Field(ge=400, le=499)


NotFound = Annotated[NotFoundByField | NotFoundByHttp, Field(discriminator="kind")]


class Status(_Closed):
    """The question of an order: a POST, its answer read by ``read``."""

    url: Url
    kind: Literal["form", "json"]
    fields: dict[Name, Asked] = Field(min_length=1)
    read: Key = Field(description="a name of readings")
    not_found: NotFound

    @model_validator(mode="after")
    def _form(self) -> Self:
        _signs(self.fields, "fields")
        return self


# -- the callback and its reply (brick 4) --------------------------------------


class ReplyJson(_Closed):
    """200 and a JSON object of these fields."""

    kind: Literal["json"]
    fields: dict[Name, Asked] = Field(min_length=1)

    @model_validator(mode="after")
    def _form(self) -> Self:
        _signs(self.fields, "fields")
        return self


class ReplyEmpty(_Closed):
    """200 with no body."""

    kind: Literal["empty"]


Reply = Annotated[ReplyJson | ReplyEmpty, Field(discriminator="kind")]


class Callback(_Closed):
    read: Key = Field(description="a name of readings")
    reply: Reply


# -- the outcome (brick 6) -----------------------------------------------------

RowResult = Result | Literal["not_ours"]


class Row(_Closed):
    """The columns of ``when`` exactly as written, any other of any value ->
    ``then``; ``not_ours`` -- an event of no payment of velpay."""

    when: dict[Key, str] = Field(min_length=1)
    then: RowResult


class Outcomes(_Closed):
    """The one table of money of the agent: the first row that matches; no
    row -- the answer is not of the agent's form."""

    columns: list[Key] = Field(min_length=1)
    rows: list[Row] = Field(min_length=1)

    @model_validator(mode="after")
    def _form(self) -> Self:
        if _twice(self.columns):
            raise ValueError(f"a column twice: {_twice(self.columns)}")
        seen: list[dict[str, str]] = []
        for number, row in enumerate(self.rows):
            strange = sorted(set(row.when) - set(self.columns))
            if strange:
                raise ValueError(f"rows.{number} names {strange}, no column")
            for before, when in enumerate(seen):
                if when.items() <= row.when.items():
                    raise ValueError(
                        f"rows.{number} is never reached: rows.{before} takes it"
                    )
            seen.append(row.when)
        return self


# -- the agent -----------------------------------------------------------------


class Languages(_Closed):
    """The agent's code of the invoice's language, by the primary subtag."""

    default: Name
    tags: dict[Tag, Name]


ParamKind = Literal["text", "domain"]
AgentCall = Literal[
    "create_payment", "parse_callback", "callback_reply", "status", "probe"
]
PAGES: Final = "pages"
"""The parameter every connection of an agent has: how the page opens the
agent's page for each method."""


class AgentFile(_Closed):
    """``agents/<type>.yaml``: a type of an agent, its name the file's."""

    words: list[Word] = Field(
        min_length=1, description="the agent's name and terms: in no channel's id"
    )
    params: dict[Key, ParamKind] = Field(
        description="the parameters of a connection, beside pages"
    )
    secrets: list[Key] = Field(min_length=1)
    external_hosts: list[Host] = Field(
        min_length=1, description="the hosts of the agent's pages"
    )
    person_fields: list[Name] = Field(description="*** in the log's raw bodies")
    dropped_fields: list[Name] = Field(description="in no line of the log")
    timeouts: dict[AgentCall, Annotated[float, Field(gt=0)]] = Field(
        description="seconds of a call, lower than the core's"
    )
    methods: dict[Method, Name] = Field(min_length=1)
    languages: Languages
    amount: Amount
    signature: Signature
    create: Create
    readings: dict[Key, Reading] = Field(min_length=1)
    callback: Callback
    status: Status
    outcomes: Outcomes

    @model_validator(mode="after")
    def _names(self) -> Self:
        """Every name points at what is declared."""
        if PAGES in self.params:
            raise ValueError(f"params: {PAGES} is of every connection already")
        for name in ("words", "secrets", "external_hosts"):
            twice = _twice(getattr(self, name))
            if twice:
                raise ValueError(f"{name}: twice {twice}")
        both = sorted(set(self.person_fields) & set(self.dropped_fields))
        if both:
            raise ValueError(f"both in person_fields and in dropped_fields: {both}")
        if self.signature.key not in self.secrets:
            raise ValueError(f"signature.key: {self.signature.key!r} is no secret")
        for where, url in (("create", self.create.url), ("status", self.status.url)):
            match = _URL.fullmatch(url)
            if match is None or HOST.match(match["host"]) is None:
                raise ValueError(f"{where}.url is not https of a DNS name")
        fields = [*self.create.fields.values(), *self.status.fields.values()]
        if isinstance(self.callback.reply, ReplyJson):
            fields += self.callback.reply.fields.values()
        asked = {s.name for s in fields if isinstance(s, Param)}
        for reading in self.readings.values():
            asked |= {expected.param for expected in reading.expects}
            if set(reading.columns) != set(self.outcomes.columns):
                raise ValueError("a reading has not exactly the columns of outcomes")
        strange = sorted(asked - set(self.params))
        if strange:
            raise ValueError(f"{strange} is no parameter")
        for where, read in (
            ("callback", self.callback.read),
            ("status", self.status.read),
        ):
            if read not in self.readings:
                raise ValueError(f"{where}.read: {read!r} is no reading")
        missing = self.status.not_found
        if isinstance(missing, NotFoundByField):
            named = {missing.column, *missing.when}
            strange = sorted(named - set(self.outcomes.columns))
            if strange:
                raise ValueError(f"status.not_found names {strange}, no column")
        return self


# -- the samples ---------------------------------------------------------------

Verdict = Result | Literal["unknown", "order_odd", "not_ours", "form", "unconfirmed"]


class _Sample(_Closed):
    """One body of the agent and what it must come to."""

    source: Literal["recorded", "documented"] = Field(
        description="recorded: byte for byte from the agent; documented:"
        " put together by its documentation"
    )
    origin: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    order: Annotated[
        str, StringConstraints(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    ] = Field(description="the payment the body is of")
    body: str
    verdict: Verdict
    amount: int | None = Field(
        ge=0, description="minor units; null where the verdict is not of money"
    )
    currency: str | None


class CallbackSample(_Sample):
    call: Literal["callback"]


class StatusSample(_Sample):
    call: Literal["status"]
    http_status: int = Field(ge=100, le=599)


Sample = Annotated[CallbackSample | StatusSample, Field(discriminator="call")]


class SamplesFile(_Closed):
    """``agents/<type>.samples.yaml``: the money table checked on bodies of
    the agent (TZ 10.1). ``params`` and ``secrets`` are the agent's public
    test merchant's alone (par0 13)."""

    params: dict[Name, JsonValue]
    secrets: dict[Key, str]
    samples: list[Sample] = Field(min_length=1)
