"""The strict reading of JSON of the core (DM-277): one place, three users.

``app.strict_json.loads`` refuses a key twice and the constants that are
not JSON at any depth; the three paths that read through it -- the
invoice's payload, the body of an acknowledgement, the Brand's files -- keep
their own answers (their tests: ``test_invoice_page``, ``test_feed``,
``test_brand`` and the self-test of ``app.validate``). Here: the function,
and the one answer that moved -- a Brand's file with ``NaN`` is refused as
not JSON, where before it was refused for a value not a string.
"""

from pathlib import Path

import pytest

from app import strict_json
from app.brand import read_skin


def test_a_document_of_json_is_read() -> None:
    """The pair of every refusal below: nested objects, a list, numbers."""
    assert strict_json.loads(b'{"a": {"b": [1, 2.5, "c"]}, "d": null}') == {
        "a": {"b": [1, 2.5, "c"]},
        "d": None,
    }


@pytest.mark.parametrize(
    ("raw", "said"),
    [
        ('{"a": 1, "a": 1}', "the key 'a' twice"),
        ('{"a": {"b": 1, "b": 2}}', "the key 'b' twice"),
        ('[{"c": 1, "c": 1}]', "the key 'c' twice"),
        ('{"a": NaN}', "the constant NaN is not JSON"),
        ('{"a": [Infinity]}', "the constant Infinity is not JSON"),
        ('{"a": {"b": -Infinity}}', "the constant -Infinity is not JSON"),
    ],
)
def test_a_key_twice_or_a_constant_is_refused_at_any_depth(raw: str, said: str) -> None:
    with pytest.raises(ValueError) as refused:
        strict_json.loads(raw)
    assert str(refused.value) == said


def test_not_json_is_a_value_error() -> None:
    with pytest.raises(ValueError):
        strict_json.loads(b"{")


def test_a_skin_with_nan_is_not_json(tmp_path: Path) -> None:
    """The text of the problem a Brand's owner reads in the output of
    ``accepts`` (changed by DM-277: before, the file was read and refused
    for a colour not a string)."""
    skin = tmp_path / "skin.json"
    skin.write_text(
        '{"primary": NaN, "background": "#ffffff", "text": "#1a1a1a",'
        ' "error": "#b3261e", "font": "system-ui"}',
        encoding="utf-8",
    )
    problems: list[str] = []
    assert read_skin(skin, problems) is None
    assert problems == [
        "skin.json: not JSON of one object: the constant NaN is not JSON"
    ]
