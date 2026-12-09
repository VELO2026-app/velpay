"""The strict reading of a JSON document of velpay's core (DM-277).

``loads`` is ``json.loads`` that refuses, at any depth, what the standard
module takes silently:

* a key twice in one object -- ``json.loads`` keeps the last, and the two
  readers of one document (velpay and whoever wrote it) may then disagree;
* ``NaN``, ``Infinity``, ``-Infinity`` -- not JSON (RFC 8259), a number of
  no value.

Either is a ``ValueError``, as any other document not JSON is; the caller
turns it into its own refusal. The texts name the key or the constant: the
problems of the Brand's files carry them (``app.brand``, the self-test of
``app.validate``).

One place for the core: the invoice's payload (``app.invoices``), the body of
an acknowledgement of the feed (``app.feed``), the files of the Brand
(``app.brand``). An adapter of an agent keeps its own reading: the fence of
imports lets it import the interface of adapters alone.
"""

import json


def _no_twice(pairs: list[tuple[str, object]]) -> dict[str, object]:
    found: dict[str, object] = {}
    for key, value in pairs:
        if key in found:
            raise ValueError(f"the key {key!r} twice")
        found[key] = value
    return found


def _no_constant(name: str) -> object:
    raise ValueError(f"the constant {name} is not JSON")


def loads(raw: str | bytes) -> object:
    """The document of ``raw``; ``ValueError`` if it is not JSON, holds a key
    twice in one object, or a constant that is not JSON."""
    document: object = json.loads(
        raw, object_pairs_hook=_no_twice, parse_constant=_no_constant
    )
    return document
