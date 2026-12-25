"""The warnings of ``/health`` (DM-339; protocol 1.19, DM-338): what velpay
does not as the server's owner meant and still works, for the server's
administrator, in the Panel.

The secrets of the connections (DM-327, ``app.connection_secrets``) and the
tariffs of the channels (DM-330, ``app.channel_tariffs``) are said loudly by
lines ``error`` at every start and by ``details.secrets`` and
``details.tariffs`` -- which the Panel does not show. A check would turn
``/ready`` red and fail a deploy (the decision of DM-327, fork 2); a warning
changes neither ``status``, ``checks`` nor ``/ready``.

One line for each problem: a sentence or two in English -- what is wrong and
what to do -- naming the connection or the channel, never a value of a
secret, never a number of a tariff, never a code (the path of a field of a
wrong form stays in the log). Built from the same states as ``details``, on
every ``/health``, from memory: a key let go by the reconciliation after the
start (``SecretsState.let_go``) is a line from the next answer on.

The agent of a connection that answers in a form velpay does not know
(DM-384, ``Connections.out_of_form``) is a line too, by name, offered or
finishing, one for each window (DM-399): on the outcome -- payments on it
wait; on the creation -- they do not open. So is an agent that refuses the key
of a connection its probe passes with (DM-399, ``Connections.key_refused``):
the key has not every right. Nothing else in ``/health`` says why.

The extra origins the page may be framed in (DM-404, ``app.frame_ancestors``)
not of their form are one line for the whole parameter: nothing of it is taken,
and where the product is framed itself nobody pays.

More readers of the feed than it lets wait (DM-415, ``app.feed.Released``) are
one line: they push each other out, each time a transaction, and nothing else
in ``/health`` says why the database is busy.

Many requests to the page refused over its bound (DM-419, ``app.page_limit``)
are one line: a flood, or a crowd behind one address that cannot pay.

The order: by kind -- not readable, the extra origins of the page, the agents'
form of the outcome and the keys refused (somebody's money waits already), the
agents' form of the creation and missing (no payment without them), of a wrong
form, the requests refused, the readers of the feed, extra; within a kind the
secrets, then the tariffs; within a source by name. A source not readable gives
no line ``missing`` of its own: those are its consequence, and its line says
what to do. At most ``WARNINGS_MOST`` lines: over it, the first nine and a
tenth that counts the rest. Every line fits ``WARNING_LONGEST`` with the
longest identifier (63).

KNOWN CEILING -- a machine older than pridem v0.1.30.
1. Mechanics: a machine before protocol 1.19 checks ``/health`` field by
   field and calls ``warnings`` a field too many (``health-field extra``):
   its check of ``/health`` is red while there is a warning.
2. Status: acknowledged by design -- the field is sent only while there is a
   problem; with none, an older machine sees nothing new.
3. Task: none -- the server runs pridem v0.1.30 (owner, 2026-12-21); the
   instruction of the release says so.
4. Trigger: ``health-field extra`` of ``warnings`` on any machine.
"""

from collections.abc import Sequence
from typing import Final

from app.channel_tariffs import TariffsState
from app.connection_secrets import SecretsState
from primer_report import WARNINGS_MOST

KEYS_UNREADABLE: Final = (
    "The connection keys in the secrets are not a readable JSON object with each"
    " key written once, so no payment connection has its key. Fix the value of"
    " VELPAY_CONNECTION_SECRETS in the passport."
)
TARIFFS_UNREADABLE: Final = (
    "The channel tariffs are not a readable JSON object with each key written"
    " once, so no payment channel is offered. Fix the value of"
    " VELPAY_CHANNEL_TARIFFS in the passport."
)
KEY_MISSING: Final = (
    'Connection "{}" is enabled in this instance\'s profile but has no key in'
    " the secrets, so it takes no payments. Add its key to the secrets."
)
KEY_MALFORMED: Final = (
    'The key of connection "{}" in the secrets is not of its agent\'s form, so'
    " the connection takes no payments. Fix the key in the secrets."
)
KEY_EXTRA: Final = (
    'Connection key "{}" is not in this instance\'s profile and is ignored.'
    " Remove it from the secrets."
)
KEYS_UNNAMED: Final = (
    "Entries of no connection in the connection secrets: {}. They are ignored."
    " Remove them from VELPAY_CONNECTION_SECRETS in the passport."
)
TARIFF_MISSING: Final = (
    'Channel "{}" of this instance\'s profile has no tariff, so it is not'
    " offered to payers. Add its tariff to the channel tariffs."
)
TARIFF_MALFORMED: Final = (
    'The tariff of channel "{}" is not of its form, so the channel is not'
    " offered to payers. Fix its tariff in the channel tariffs."
)
TARIFF_EXTRA: Final = (
    'Channel tariff "{}" is not of a channel in this instance\'s profile and is'
    " ignored. Remove it from the channel tariffs."
)
TARIFFS_UNNAMED: Final = (
    "Entries not named as a channel in the channel tariffs: {}. They are ignored."
    " Remove them from VELPAY_CHANNEL_TARIFFS in the passport."
)
ANCESTORS_MALFORMED: Final = (
    "The extra origins the payment page may be framed in are not of their form,"
    " so the page opens in the product's own frame alone. Fix the value of"
    " VELPAY_FRAME_ANCESTORS in the passport."
)
OUTCOME_FORM: Final = (
    'The agent of connection "{}" answers about payments in a form velpay does'
    " not know, so payments on it may wait without a result. Report it to the"
    " velpay team."
)
KEY_REFUSED: Final = (
    'The agent refuses the key of connection "{}", so payments on it may not'
    " open or may wait without a result. Check this key and its rights at the"
    " agent."
)
CREATION_FORM: Final = (
    'The agent of connection "{}" answers new payments in a form velpay does'
    " not know, so payments on it may not open. Report it to the velpay team."
)
READERS_OVER: Final = (
    "More than 8 readers wait for the payment facts at the same time, so they push"
    " each other out and keep the database busy. Let the product read the feed from"
    " one place."
)
THROTTLED: Final = (
    "velpay refused more than 100 requests to the payment page within a minute:"
    " one address or one payment sends too many. If people say that the page does"
    " not open, report it to the velpay team."
)
MORE: Final = "And {} more problems. See the service log."

_KINDS: Final = ("unreadable", "missing", "malformed", "extra")


def _of(
    unreadable: bool,
    missing: set[str],
    malformed: dict[str, list[str]],
    extra: set[str],
    unnamed: int,
    texts: tuple[str, str, str, str, str],
) -> dict[str, list[str]]:
    """The lines of one source by kind; ``texts`` -- not readable, missing,
    of a wrong form, extra, and how many extra have no name to say."""
    whole, absent, wrong, more, counted = texts
    return {
        "unreadable": [whole] if unreadable else [],
        "missing": [] if unreadable else [absent.format(i) for i in sorted(missing)],
        "malformed": [wrong.format(i) for i in sorted(malformed)],
        "extra": [
            *(more.format(i) for i in sorted(extra)),
            *([counted.format(unnamed)] if unnamed else []),
        ],
    }


def _secrets(state: SecretsState) -> dict[str, list[str]]:
    return _of(
        state.unreadable,
        state.missing,
        state.malformed,
        state.extra,
        state.unnamed,
        (KEYS_UNREADABLE, KEY_MISSING, KEY_MALFORMED, KEY_EXTRA, KEYS_UNNAMED),
    )


def _tariffs(state: TariffsState) -> dict[str, list[str]]:
    return _of(
        state.unreadable,
        state.missing,
        state.malformed,
        state.extra,
        state.unnamed,
        (
            TARIFFS_UNREADABLE,
            TARIFF_MISSING,
            TARIFF_MALFORMED,
            TARIFF_EXTRA,
            TARIFFS_UNNAMED,
        ),
    )


def secrets_warnings(state: SecretsState) -> list[str]:
    """The lines of the secrets of the connections, in the order of kinds."""
    found = _secrets(state)
    return [line for kind in _KINDS for line in found[kind]]


def tariffs_warnings(state: TariffsState) -> list[str]:
    """The lines of the tariffs of the channels, in the order of kinds."""
    found = _tariffs(state)
    return [line for kind in _KINDS for line in found[kind]]


def warnings_of(
    secrets: SecretsState,
    tariffs: TariffsState,
    outcomes: Sequence[str] = (),
    keys: Sequence[str] = (),
    creations: Sequence[str] = (),
    *,
    ancestors_malformed: bool = False,
    readers_over: bool = False,
    throttled: bool = False,
) -> Sequence[str]:
    """``warnings`` of ``/health``: every source, by kind, at most
    ``WARNINGS_MOST`` lines -- over it nine and the count of the rest.
    ``outcomes``, ``creations`` -- the connections whose agent answers so out
    of form; ``keys`` -- those whose key it refuses; ``readers_over`` -- the
    readers of the feed push each other out; ``throttled`` -- many requests to
    the page were refused."""
    of_secrets, of_tariffs = _secrets(secrets), _tariffs(tariffs)
    lines = [line for kind in _KINDS for line in (*of_secrets[kind], *of_tariffs[kind])]
    extra = len(lines) - len(of_secrets["extra"]) - len(of_tariffs["extra"])
    lines[extra:extra] = [
        *([THROTTLED] if throttled else []),
        *([READERS_OVER] if readers_over else []),
    ]
    whole = len(of_secrets["unreadable"]) + len(of_tariffs["unreadable"])
    lines[whole:whole] = [
        *([ANCESTORS_MALFORMED] if ancestors_malformed else []),
        *(OUTCOME_FORM.format(ident) for ident in outcomes),
        *(KEY_REFUSED.format(ident) for ident in keys),
        *(CREATION_FORM.format(ident) for ident in creations),
    ]
    if len(lines) <= WARNINGS_MOST:
        return lines
    kept = lines[: WARNINGS_MOST - 1]
    return [*kept, MORE.format(len(lines) - len(kept))]
