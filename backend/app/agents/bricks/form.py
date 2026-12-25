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
signature of the reading: what is not signed is not the agent's word. Three
kinds of it (DM-372): a list of fields signed inside the body, the whole body
signed in a header, and the word of the agent's own server to a question that
carried velpay's key -- of an answer alone, never of a callback, which anyone
may send.

A secret goes out in one place, a header (``Bearer``), and only to a host of
``key_hosts``; the one the page is given (``Embedded.key``) is never the one
a request or a signature is made with.
"""

import re
from collections.abc import Iterable, Mapping
from typing import Annotated, Final, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
    ValidationInfo,
    field_validator,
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
HeaderName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9-]{0,62}$")]
Mark = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]{1,20}$")]
"""The name of an entry of a header: ``name=value``."""
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9]{0,62}$")]
"""A name of the agent's script: read on an object, never evaluated."""
OrderId = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,254}$")
]
SOURCE: Final = re.compile(r"https://(?P<any>\*\.)?(?P<host>[a-z0-9.-]+)")
"""A source of a policy: https, a host or every name under it; no path, no
port, never ``*`` alone."""
DIRECTIVES: Final = frozenset({"script-src", "frame-src", "connect-src", "img-src"})
"""The directives an embedded form has sources of -- each of them."""
Directive = Literal["script-src", "frame-src", "connect-src", "img-src"]
_URL: Final = re.compile(r"https://(?P<host>[^/?#]+)(?P<rest>[/?#]\S*)?")


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _twice(names: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    return sorted({n for n in names if n in seen or seen.add(n)})  # type: ignore[func-returns-value]


# -- the signature (brick 1) and the amount (brick 3) --------------------------

HashName = Literal["md5", "sha256"]


class Signature(_Closed):
    """How the agent and velpay sign: the texts of the fields, in the order
    each place names them, joined by ``separator``; of a body signed in a
    header (``HeaderSignature``) -- its moment and the body."""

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
    ``method`` and ``lang`` in the agent's codes; ``expires_at`` -- the end of
    the attempt, ``lifetime_s`` from its own moment, in seconds of Unix time:
    the same in a creation repeated (DM-370)."""

    kind: Literal["payment"]
    field: Literal[
        "amount",
        "currency",
        "method",
        "lang",
        "item_name",
        "callback_url",
        "lifetime_s",
        "expires_at",
    ]


class Moment(_Closed):
    """Now, in seconds of Unix time; one moment for a whole request."""

    kind: Literal["time"]


class Signed(_Closed):
    """The signature of the fields ``of`` this same request, in that order."""

    kind: Literal["signature"]
    of: list[Name] = Field(min_length=1)


class Bearer(_Closed):
    """A secret of the connection as ``Bearer <secret>``: of a header alone,
    sent to a host of ``key_hosts`` alone."""

    kind: Literal["bearer"]
    key: Key


Header = Annotated[Const | Param | Reference | Bearer, Field(discriminator="kind")]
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


OUR_KEY: Final = frozenset({401, 403, 429})
"""The statuses that say nothing of an order: velpay's key, or its pace."""


class Refusal(_Closed):
    """The agent's word that it does not take this one order (DM-392): the
    HTTP status ``http`` and, in a JSON object, every text of ``when`` at its
    path exactly as written -- a number by the text it came in, a truth of
    JSON as ``true`` or ``false``. Only what depends on the payment itself
    belongs here -- its sum, its currency, its number: a refusal every order
    would get is the agent's form changed, or velpay's own mistake."""

    http: int
    when: dict[FieldPath, Name] = Field(min_length=1)

    @field_validator("http")
    @classmethod
    def _status(cls, given: int) -> int:
        if given in OUR_KEY or not (given == 200 or 400 <= given <= 499):
            raise ValueError(f"{given} is no status of a refusal of an order")
        return given


class KeyUsed(_Closed):
    """The agent's word that the key of the creation was used with another
    request: the text ``value`` at ``path`` of its refusal."""

    path: FieldPath
    value: Name


class Repeat(_Closed):
    """A creation asked again with the same key (DM-370). The HTTP status
    ``refused`` -- no order was made -- unless its body says the key was used:
    an order may be there. ``odd`` -- the statuses that say neither."""

    refused: int = Field(ge=400, le=499)
    used: KeyUsed
    odd: list[Annotated[int, Field(ge=400, le=499)]]

    @model_validator(mode="after")
    def _form(self) -> Self:
        if self.refused in self.odd or _twice(map(str, self.odd)):
            raise ValueError("repeat names a status twice")
        strange = sorted(OUR_KEY & {self.refused, *self.odd})
        if strange:
            raise ValueError(f"repeat takes {strange} for a word of the order")
        return self


class Create(_Closed):
    """The creation of a payment: a POST whose answer, 200 and a JSON object,
    holds the address of the agent's page at ``page`` -- or, with none, what
    the embedded form is opened with (``Embedded.session``). ``order`` -- the
    agent's own id of the order, where it knows its orders by it alone; then
    ``repeat`` too, and the key of the creation in a header.

    ``refused`` -- how the agent refuses one order (DM-392), the first row
    that matches; it is read only of an answer with nothing that opens the
    form. No row -- the answer is not of the agent's form, and the boundary
    watches it. Always given: an agent known to refuse no order says so by an
    empty list."""

    url: Url
    kind: Literal["form", "json"]
    headers: dict[HeaderName, Header] = Field(default_factory=dict)
    fields: dict[Name, Created] = Field(min_length=1)
    page: FieldPath | None = None
    order: FieldPath | None = None
    repeat: Repeat | None = None
    refused: list[Refusal]

    @model_validator(mode="after")
    def _form(self) -> Self:
        _signs(self.fields, "fields")
        for number, row in enumerate(self.refused):
            for before, other in enumerate(self.refused[:number]):
                if other.http == row.http and other.when.items() <= row.when.items():
                    raise ValueError(
                        f"refused.{number} is never reached: refused.{before} takes it"
                    )
        if (self.order is None) != (self.repeat is None):
            raise ValueError("order and repeat are given together")
        if self.repeat is not None:
            if not any(isinstance(h, Reference) for h in self.headers.values()):
                raise ValueError("a creation repeated has its key in a header")
            if any(isinstance(f, Moment) for f in self.fields.values()):
                raise ValueError("a creation repeated sends no moment of its own")
        return self


# -- what is read of an answer -------------------------------------------------


class ReadSignature(_Closed):
    """The signature inside a body: at ``path``, of the texts ``of``."""

    kind: Literal["field"]
    path: FieldPath
    of: list[FieldPath] = Field(min_length=1)


class HeaderSignature(_Closed):
    """The whole body signed in a header of entries ``name=value`` joined by
    commas: one ``time``, seconds of Unix time, and any number of ``value``,
    one of which is the signature of that moment and the body
    (``Signature``). A moment ``tolerance_s`` away from now, either way, is
    refused: a body recorded is not sent again. The entries of other names
    are not read."""

    kind: Literal["header"]
    header: HeaderName
    time: Mark
    value: Mark
    tolerance_s: int = Field(ge=1, le=3600)

    @model_validator(mode="after")
    def _form(self) -> Self:
        if self.time == self.value:
            raise ValueError("time and value are one entry")
        return self


class AnswerTrusted(_Closed):
    """An answer the agent does not sign: the word of its server, known by
    TLS, to a question that carried velpay's key."""

    kind: Literal["tls"]


HowSigned = Annotated[
    ReadSignature | HeaderSignature | AnswerTrusted, Field(discriminator="kind")
]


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
    """How a body of the agent is read, a callback's or an answer's;
    ``order`` -- the agent's own id of the order it speaks of. ``columns`` --
    of those of the outcomes, the ones this body has: a truth of JSON is the
    text ``true`` or ``false``."""

    signature: HowSigned
    expects: list[Expected]
    reference: FieldPath
    amount: FieldPath
    currency: FieldPath
    order: FieldPath | None = None
    columns: dict[Key, FieldPath] = Field(min_length=1)
    log: Logged

    @model_validator(mode="after")
    def _form(self) -> Self:
        if isinstance(self.signature, ReadSignature):
            twice = _twice(self.signature.of)
            if twice:
                raise ValueError(f"signature.of names twice: {twice}")
            money = {
                self.reference,
                self.amount,
                self.currency,
                *([] if self.order is None else [self.order]),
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
    """The agent has no such order: its answer has this HTTP status. Of an
    order asked by the agent's own id it is no such thing (``ByOrder``)."""

    kind: Literal["http"]
    status: int = Field(ge=400, le=499)


NotFound = Annotated[NotFoundByField | NotFoundByHttp, Field(discriminator="kind")]


class ByOrder(_Closed):
    """The question by the agent's own id of the order (DM-372): the last
    part of the address. velpay asks by an id the agent itself gave, so "not
    found" is the word of another account or mode, never "there is no such
    order": the order is odd and the payment is not closed by it (TZ 10.9).
    ``probe`` -- an id no order has: there "not found" is the agent in
    form."""

    probe: OrderId


class Status(_Closed):
    """The question of an order, its answer read by ``read``: a POST of a
    form or of JSON, or a GET with ``fields`` in the query."""

    url: Url
    kind: Literal["form", "json", "get"]
    headers: dict[HeaderName, Header] = Field(default_factory=dict)
    fields: dict[Name, Asked] = Field(min_length=1)
    by_order: ByOrder | None = None
    read: Key = Field(description="a name of readings")
    not_found: NotFound

    @model_validator(mode="after")
    def _form(self) -> Self:
        _signs(self.fields, "fields")
        if self.by_order is not None:
            if not self.url.endswith("/") or "?" in self.url or "#" in self.url:
                raise ValueError("the address of a question by_order ends with /")
            if not isinstance(self.not_found, NotFoundByHttp):
                raise ValueError("by_order: not_found is by the HTTP status")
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


# -- the embedded form (brick 7) ------------------------------------------------


def of_source(source: str, host: str) -> bool:
    """Whether a source of a policy takes the scripts of ``host``."""
    match = SOURCE.fullmatch(source)
    if match is None:
        return False
    return host.endswith(f".{match['host']}") if match["any"] else host == match["host"]


def _sources(given: dict[str, list[str]]) -> dict[str, list[str]]:
    if set(given) != DIRECTIVES:
        raise ValueError(f"the sources are of {sorted(DIRECTIVES)}, each")
    for source in (one for some in given.values() for one in some):
        match = SOURCE.fullmatch(source)
        if match is None or HOST.match(match["host"]) is None:
            raise ValueError(f"{source!r} is no source: https of a host")
    return given


class Embedded(_Closed):
    """The agent's form the page itself puts up (DM-372), by its script:
    ``window[start](<key>)[create]({[option]: async () => <session>})`` gives
    the form and its ``mount(selector)`` shows it. Names alone: what is done
    with them is velpay's (``app/page_static/embedded.js``).

    ``key`` -- the secret of the connection made for the browser, the only
    one the page is given; ``session`` -- where the answer to the creation
    holds what opens this one form; ``sources`` -- the hosts of the policy of
    the document the form is in."""

    script: Url
    start: Identifier
    create: Identifier
    option: Identifier
    key: Key
    session: FieldPath
    sources: Annotated[dict[Directive, list[str]], AfterValidator(_sources)]

    @model_validator(mode="after")
    def _form(self) -> Self:
        match = _URL.fullmatch(self.script)
        if match is None or not any(
            of_source(source, match["host"]) for source in self.sources["script-src"]
        ):
            raise ValueError("script is on no host of script-src")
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


class Lifetime(_Closed):
    """How long the agent lets an attempt to pay live, from its creation
    (DM-409): a connection's ``attempt.lifetime_s`` is within it. ``null`` --
    the agent names no bound of that side: said, never left out."""

    min_s: int | None = Field(ge=1, description="null: the agent names no least")
    max_s: int | None = Field(ge=1, description="null: the agent names no most")

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.min_s is None or self.max_s is None:
            return self
        if self.max_s < self.min_s:
            raise ValueError("max_s is less than min_s")
        return self


class AgentFile(_Closed):
    """``agents/<type>.yaml``: a type of an agent, its name the file's."""

    words: list[Word] = Field(
        min_length=1, description="the agent's name and terms: in no channel's id"
    )
    params: dict[Key, ParamKind] = Field(
        description="the parameters of a connection, beside pages"
    )
    secrets: list[Key] = Field(min_length=1)
    embedded: Embedded | None = None
    external_hosts: list[Host] = Field(
        description="the hosts of the agent's pages: none of an embedded form"
    )
    key_hosts: list[Host] = Field(
        default_factory=list,
        description="the only hosts a request with a secret in a header goes to",
    )
    person_fields: list[Name] = Field(description="*** in the log's raw bodies")
    dropped_fields: list[Name] = Field(description="in no line of the log")
    timeouts: dict[AgentCall, Annotated[float, Field(gt=0)]] = Field(
        description="seconds of a call, lower than the core's"
    )
    lifetime: Lifetime
    methods: dict[Method, Name] = Field(min_length=1)
    languages: Languages
    amount: Amount
    signature: Signature
    create: Create
    readings: dict[Key, Reading] = Field(min_length=1)
    callback: Callback
    status: Status
    outcomes: Outcomes

    @field_validator("external_hosts")
    @classmethod
    def _hosts(cls, given: list[str], info: ValidationInfo[None]) -> list[str]:
        """None -- of an embedded form alone, and always of it: an agent's
        page could be nowhere, or a host be told to the product for nothing."""
        if "embedded" in info.data and bool(given) == bool(info.data["embedded"]):
            raise ValueError("the hosts of a page: none with embedded, some without")
        return given

    @model_validator(mode="after")
    def _names(self) -> Self:
        """Every name points at what is declared."""
        if PAGES in self.params:
            raise ValueError(f"params: {PAGES} is of every connection already")
        for name in ("words", "secrets", "external_hosts", "key_hosts"):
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
        fields: list[object] = [
            *self.create.fields.values(),
            *self.create.headers.values(),
            *self.status.fields.values(),
            *self.status.headers.values(),
        ]
        if isinstance(self.callback.reply, ReplyJson):
            fields += self.callback.reply.fields.values()
        asked = {s.name for s in fields if isinstance(s, Param)}
        for reading in self.readings.values():
            asked |= {expected.param for expected in reading.expects}
        strange = sorted(asked - set(self.params))
        if strange:
            raise ValueError(f"{strange} is no parameter")
        for where, read in (
            ("callback", self.callback.read),
            ("status", self.status.read),
        ):
            if read not in self.readings:
                raise ValueError(f"{where}.read: {read!r} is no reading")
        self._columns()
        missing = self.status.not_found
        if isinstance(missing, NotFoundByField):
            named = {missing.column, *missing.when}
            strange = sorted(named - set(self.readings[self.status.read].columns))
            if strange:
                raise ValueError(f"status.not_found names {strange}, no column")
        self._keys()
        self._page()
        return self

    def _columns(self) -> None:
        """The columns of the bodies velpay reads are those of the outcomes,
        and every row is one a body of them can fall in."""
        read = [
            set(self.readings[name].columns)
            for name in (self.callback.read, self.status.read)
        ]
        every = set().union(*read)
        strange = sorted(every - set(self.outcomes.columns))
        if strange:
            raise ValueError(f"a reading has {strange}, no column of outcomes")
        loose = sorted(set(self.outcomes.columns) - every)
        if loose:
            raise ValueError(f"outcomes.columns: {loose} is in no reading")
        for number, row in enumerate(self.outcomes.rows):
            if not any(set(row.when) <= columns for columns in read):
                raise ValueError(f"rows.{number} is of no reading's columns")

    def _keys(self) -> None:
        """Where a secret goes, and what is taken for the agent's word."""
        keys: set[str] = set()
        for where, request in (("create", self.create), ("status", self.status)):
            carried = {h.key for h in request.headers.values() if isinstance(h, Bearer)}
            names = [name.lower() for name in request.headers]
            if _twice(names):
                raise ValueError(f"{where}.headers: twice {_twice(names)}")
            keys |= carried
            match = _URL.fullmatch(request.url)
            if carried and match is not None and match["host"] not in self.key_hosts:
                raise ValueError(f"{where}.url is on no host of key_hosts")
        if self.key_hosts and not keys:
            raise ValueError("key_hosts: no request carries a secret")
        strange = sorted(keys - set(self.secrets))
        if strange:
            raise ValueError(f"{strange} is no secret")
        if isinstance(self.readings[self.callback.read].signature, AnswerTrusted):
            raise ValueError("a callback is never read by tls: anyone may send it")
        asked = self.readings[self.status.read].signature
        if isinstance(asked, HeaderSignature):
            raise ValueError("an answer is not read by a header")
        if isinstance(asked, AnswerTrusted) and not any(
            isinstance(header, Bearer) for header in self.status.headers.values()
        ):
            raise ValueError("an answer read by tls is to a question with a key")
        if (self.create.order is None) != (self.status.by_order is None):
            raise ValueError("create.order and status.by_order are given together")
        if self.embedded is not None:
            if self.embedded.key not in self.secrets:
                raise ValueError(f"embedded.key: {self.embedded.key!r} is no secret")
            if self.embedded.key in {*keys, self.signature.key}:
                raise ValueError("embedded.key is a secret velpay asks or signs with")

    def _page(self) -> None:
        """One way to the agent's form: its page, or embedded."""
        if (self.create.page is None) == (self.embedded is None):
            raise ValueError("the form of the agent is create.page or embedded")


# -- the samples ---------------------------------------------------------------

Verdict = Result | Literal["unknown", "order_odd", "not_ours", "form", "unconfirmed"]


class _Body(_Closed):
    """One body of the agent and where it is from."""

    source: Literal["recorded", "documented"] = Field(
        description="recorded: byte for byte from the agent; documented:"
        " put together by its documentation"
    )
    origin: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    body: str


class _Sample(_Body):
    """A body that speaks of an order and what it must come to."""

    order: Annotated[
        str, StringConstraints(pattern=r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")
    ] = Field(description="the payment the body is of")
    verdict: Verdict
    amount: int | None = Field(
        ge=0, description="minor units; null where the verdict is not of money"
    )
    currency: str | None


class CallbackSample(_Sample):
    """``headers`` and ``at``, the moment it is read, seconds of Unix time --
    of a body signed in a header alone."""

    call: Literal["callback"]
    headers: dict[HeaderName, str] = Field(default_factory=dict)
    at: int | None = Field(default=None, ge=0)


class StatusSample(_Sample):
    call: Literal["status"]
    http_status: int = Field(ge=100, le=599)


class CreateSample(_Body):
    """An answer to a creation (DM-392): ``page`` -- it opens the agent's
    form; ``refused`` -- a row of ``create.refused``; ``not_in_form`` --
    neither."""

    call: Literal["create"]
    http_status: int = Field(ge=100, le=599)
    verdict: Literal["page", "refused", "not_in_form"]


Sample = Annotated[
    CallbackSample | StatusSample | CreateSample, Field(discriminator="call")
]


class SamplesFile(_Closed):
    """``agents/<type>.samples.yaml``: the money table, and the refusals of
    an order (DM-392), checked on bodies of the agent (TZ 10.1). ``params``
    and ``secrets`` are the agent's public test merchant's alone (par0 13)."""

    params: dict[Name, JsonValue]
    secrets: dict[Key, str]
    samples: list[Sample] = Field(min_length=1)
