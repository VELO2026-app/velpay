"""The configuration package: its form, the instance's profile, the secrets
each adapter gets, the fingerprint, the exported schema (DM-255).

Every refusal is checked by the problem it names, not by refusal alone: a
check that refuses for another reason hides the one it lost.
"""

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from app.agents.registry import Known
from app.configuration.export import FILES, SCHEMA_DIR, rendered
from app.configuration.loader import ConfigError, read_set, resolve
from tests.conftest import CONFIG_SET, MARKER
from tests.fakes import AGENTS, channel, connection, profile, write_set

NO_AGENTS: dict[str, Known] = {}


def refused(directory: Path, agents: Mapping[str, Known] = AGENTS) -> list[str]:
    with pytest.raises(ConfigError) as caught:
        read_set(directory, agents)
    return caught.value.problems


def one(problems: list[str], text: str) -> str:
    """The one problem that holds ``text``."""
    hit = [problem for problem in problems if text in problem]
    assert len(hit) == 1, problems
    return hit[0]


# -- the set ----------------------------------------------------------------


def test_the_tests_package_is_read_with_its_two_profiles() -> None:
    """Pair of every refusal below: the set of the tests passes, with no
    agent known, as on a box of this build."""
    config = read_set(CONFIG_SET, {})
    assert sorted(config.profiles) == ["ci", "p1"]
    assert config.connections == {}
    assert config.profiles["p1"].currency == "EUR"


def test_a_set_with_a_connection_and_a_channel_is_read(tmp_path: Path) -> None:
    config = read_set(
        write_set(tmp_path, {"c1": connection()}, {"p1": profile(channel())}), AGENTS
    )
    assert list(config.connections) == ["c1"]
    assert [c.id for c in config.profiles["p1"].channels] == ["card"]


def test_no_directory_is_refused(tmp_path: Path) -> None:
    """Twin LACK: no directory at the path -- no default set (par0 3)."""
    assert refused(tmp_path / "none") == [f"{tmp_path / 'none'}: no such directory"]


def test_an_empty_directory_is_refused_with_each_file_named(tmp_path: Path) -> None:
    """Twin EMPTY: the directory is there, the package is not."""
    problems = refused(tmp_path)
    one(problems, "primer-package.yaml: no such file")
    one(problems, "connections.yaml: no such file")
    one(problems, "profiles/: no such directory")


def test_a_profiles_directory_without_a_profile_is_refused(tmp_path: Path) -> None:
    write_set(tmp_path)
    (tmp_path / "profiles" / "p1.yaml").unlink()
    assert refused(tmp_path) == ["profiles/: no profile"]


def test_a_file_not_of_the_package_is_refused(tmp_path: Path) -> None:
    write_set(tmp_path)
    (tmp_path / "extra.yaml").write_text("x: 1\n", encoding="utf-8")
    (tmp_path / "data").mkdir()
    problems = refused(tmp_path)
    one(problems, "extra.yaml: not a file of the package")
    one(problems, "data: not a file of the package")


def test_the_repository_entries_and_documents_are_not_read(tmp_path: Path) -> None:
    """The package is a git worktree on the box: ``.git`` is a file there,
    ``.github`` the repository's workflows; ``README.md`` is a document."""
    write_set(tmp_path)
    (tmp_path / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "ci.yml").write_text("{", encoding="utf-8")
    (tmp_path / "README.md").write_text("# package\n", encoding="utf-8")
    assert sorted(read_set(tmp_path, AGENTS).profiles) == ["p1"]


@pytest.mark.parametrize(
    "name", ["P1.yaml", "p1.yml", "p1.yaml.bak", "-p1.yaml", f"{'a' * 64}.yaml"]
)
def test_a_profile_file_not_named_by_a_label_is_refused(
    tmp_path: Path, name: str
) -> None:
    write_set(tmp_path)
    (tmp_path / "profiles" / name).write_text(
        yaml.safe_dump(profile()), encoding="utf-8"
    )
    one(refused(tmp_path), f"profiles/{name}: not a profile")


def test_a_directory_among_the_profiles_is_refused(tmp_path: Path) -> None:
    write_set(tmp_path)
    (tmp_path / "profiles" / "p2.yaml").mkdir()
    one(refused(tmp_path), "profiles/p2.yaml: not a profile")


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("currency: EUR\ncurrency: EUR\nchannels: []\n", "a key twice"),
        ("currency: EUR\nchannels: [{id: a, id: b}]\n", "a key twice"),
        ("- 1\n", "not a mapping"),
        ("", "not a mapping"),
        ("currency: [\n", "not YAML"),
        ("a: 1\n---\nb: 2\n", "not YAML"),
    ],
)
def test_a_file_of_another_form_is_refused(
    tmp_path: Path, text: str, problem: str
) -> None:
    write_set(tmp_path)
    (tmp_path / "profiles" / "p1.yaml").write_text(text, encoding="utf-8")
    one(refused(tmp_path), f"profiles/p1.yaml: {problem}")


@pytest.mark.parametrize(
    ("text", "accepted"),
    [
        ('schema: 1\ncontract: "1.0"\n', True),
        ('schema: 1\ncontract: "1.7"\n', True),
        ('schema: 1\ncontract: "2.0"\n', False),
        ('schema: 1\ncontract: "1"\n', False),
        ("schema: 1\ncontract: 1.0\n", False),
        ('schema: 2\ncontract: "1.0"\n', False),
        ('schema: 1\ncontract: "1.0"\nextra: 1\n', False),
    ],
)
def test_the_manifest_holds_a_contract_this_velpay_reads(
    tmp_path: Path, text: str, accepted: bool
) -> None:
    write_set(tmp_path)
    (tmp_path / "primer-package.yaml").write_text(text, encoding="utf-8")
    if accepted:
        assert read_set(tmp_path, AGENTS)
    else:
        assert all(p.startswith("primer-package.yaml: ") for p in refused(tmp_path))


# -- connections --------------------------------------------------------------


@pytest.mark.parametrize("enabled", [True, False])
def test_a_connection_of_no_agent_s_type_is_refused(
    tmp_path: Path, enabled: bool
) -> None:
    """With no adapter in the build, any type is unknown -- switched off or
    not: the form comes before the flag."""
    write_set(tmp_path, {"c1": connection(enabled)})
    assert refused(tmp_path, NO_AGENTS) == [
        "connections.yaml: connections.c1.type: 'fakeagent' is no agent's type"
    ]


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({}, "params.account"),
        ({"account": 1}, "params.account"),
        ({"account": "a", "x": 1}, "params.x"),
    ],
)
def test_params_are_checked_by_the_agent_s_schema(
    tmp_path: Path, params: dict[str, object], field: str
) -> None:
    bad = {**connection(), "params": params}
    write_set(tmp_path, {"c1": bad})
    one(refused(tmp_path), f"connections.yaml: connections.c1.{field}")


@pytest.mark.parametrize(
    ("health", "field"),
    [
        (None, "health"),
        ({"failures": 3}, "health.retry_s"),
        ({"retry_s": 60}, "health.failures"),
        ({"failures": 0, "retry_s": 60}, "health.failures"),
        ({"failures": 3, "retry_s": 0}, "health.retry_s"),
        ({"failures": "3", "retry_s": 60}, "health.failures"),
        ({"failures": 3, "retry_s": 1.5}, "health.retry_s"),
        ({"failures": 3, "retry_s": 60, "x": 1}, "health.x"),
    ],
)
def test_a_connection_s_health_is_required_whole_and_at_least_one(
    tmp_path: Path, health: dict[str, object] | None, field: str
) -> None:
    """DM-258: no default -- a property of the merchant, written in the
    package."""
    bad = {key: value for key, value in connection().items() if key != "health"}
    if health is not None:
        bad["health"] = health
    write_set(tmp_path, {"c1": bad})
    one(refused(tmp_path), f"connections.yaml: connections.c1.{field}")


@pytest.mark.parametrize(
    ("changed", "field"),
    [
        ({"enabled": "yes"}, "enabled"),
        ({"enabled": 1}, "enabled"),
        ({"enabled": None}, "enabled"),
        ({"type": None}, "type"),
        ({"params": None}, "params"),
        ({"secret": "x"}, "secret"),
    ],
)
def test_a_connection_of_another_form_is_refused(
    tmp_path: Path, changed: dict[str, object], field: str
) -> None:
    raw = {**connection(), **changed}
    bad = {key: value for key, value in raw.items() if value is not None}
    write_set(tmp_path, {"c1": bad})
    one(refused(tmp_path), f"connections.c1.{field}")


def test_a_connection_identifier_of_another_form_is_refused(tmp_path: Path) -> None:
    write_set(tmp_path, {"C 1": connection()})
    one(refused(tmp_path), "connections.yaml: connections.C 1")


# -- channels -----------------------------------------------------------------


def _channel_problems(tmp_path: Path, *channels: dict[str, object]) -> list[str]:
    write_set(tmp_path, {"c1": connection()}, {"p1": profile(*channels)})
    return refused(tmp_path)


@pytest.mark.parametrize(
    ("limits", "accepted"),
    [
        ({"min": 1, "max": None}, True),
        ({"min": 100, "max": 100}, True),
        ({"min": 100, "max": 101}, True),
        ({"min": 100, "max": 99}, False),
        ({"min": 0, "max": None}, False),
        ({"min": -1, "max": None}, False),
        ({"min": 1.5, "max": None}, False),
        ({"min": True, "max": None}, False),
        ({"min": "100", "max": None}, False),
        ({"min": 100}, False),
        ({"max": None}, False),
        ({"min": 100, "max": None, "extra": 1}, False),
    ],
)
def test_limits_are_whole_ordered_and_given(
    tmp_path: Path, limits: dict[str, object], accepted: bool
) -> None:
    """No default for a money rule: a maximum left out is refused, ``null``
    says there is none (TZ 6.6)."""
    write_set(tmp_path, {"c1": connection()}, {"p1": profile(channel(limits=limits))})
    if accepted:
        assert read_set(tmp_path, AGENTS)
    else:
        one(refused(tmp_path), "channels.0.limits")


@pytest.mark.parametrize(
    ("percent", "accepted"),
    [
        ("0", True),
        ("1.5", True),
        ("1.50", True),
        ("99.9999", True),
        ("0.0001", True),
        ("100", False),
        ("-1", False),
        ("01", False),
        ("1.23456", False),
        ("1,5", False),
        (" 1", False),
        ("", False),
        (1.5, False),
        (0, False),
    ],
)
def test_the_percent_is_a_decimal_string_below_100(
    tmp_path: Path, percent: object, accepted: bool
) -> None:
    fee = {"percent": percent, "fixed": 0, "payer": "person"}
    write_set(tmp_path, {"c1": connection()}, {"p1": profile(channel(fee=fee))})
    if accepted:
        assert read_set(tmp_path, AGENTS)
    else:
        one(refused(tmp_path), "channels.0.fee.percent")


@pytest.mark.parametrize(
    ("fixed", "accepted"),
    [(0, True), (250, True), (-1, False), (1.5, False), (False, False), ("5", False)],
)
def test_the_fixed_fee_is_whole_and_not_negative(
    tmp_path: Path, fixed: object, accepted: bool
) -> None:
    fee = {"percent": "0", "fixed": fixed, "payer": "person"}
    write_set(tmp_path, {"c1": connection()}, {"p1": profile(channel(fee=fee))})
    if accepted:
        assert read_set(tmp_path, AGENTS)
    else:
        one(refused(tmp_path), "channels.0.fee.fixed")


@pytest.mark.parametrize("field", ["percent", "fixed", "payer"])
def test_no_part_of_the_fee_has_a_default(tmp_path: Path, field: str) -> None:
    """A zero fee is written, never assumed (TZ 6.3)."""
    fee = {"percent": "0", "fixed": 0, "payer": "person"}
    del fee[field]
    one(_channel_problems(tmp_path, channel(fee=fee)), f"channels.0.fee.{field}")


@pytest.mark.parametrize(
    "field", ["id", "kind", "direction", "connection", "method", "limits", "fee"]
)
def test_every_field_of_a_channel_is_required(tmp_path: Path, field: str) -> None:
    problems = _channel_problems(tmp_path, channel(**{field: None}))
    one(problems, f"channels.0.{field}: Field required")


@pytest.mark.parametrize(
    ("changed", "field"),
    [
        ({"direction": "withdraw"}, "direction"),
        ({"kind": "cash"}, "kind"),
        ({"fee": {"percent": "0", "fixed": 0, "payer": "instance"}}, "fee.payer"),
        ({"id": "Card"}, "id"),
        ({"extra": 1}, "extra"),
    ],
)
def test_a_channel_of_another_form_is_refused(
    tmp_path: Path, changed: dict[str, object], field: str
) -> None:
    one(_channel_problems(tmp_path, channel(**changed)), f"channels.0.{field}")


@pytest.mark.parametrize("kind", ["card", "apple_pay", "google_pay", "qr"])
def test_each_kind_of_the_list_is_taken(tmp_path: Path, kind: str) -> None:
    write_set(tmp_path, {"c1": connection()}, {"p1": profile(channel(kind=kind))})
    assert read_set(tmp_path, AGENTS).profiles["p1"].channels[0].kind == kind


def test_a_channel_id_twice_is_refused(tmp_path: Path) -> None:
    problems = _channel_problems(tmp_path, channel(), channel(kind="qr"))
    one(problems, "a channel id twice: ['card']")


def test_a_channel_on_no_connection_is_refused(tmp_path: Path) -> None:
    problems = _channel_problems(tmp_path, channel(connection="c2"))
    assert problems == [
        "profiles/p1.yaml: channels.0.connection: 'c2' is no connection"
    ]


def test_a_method_the_agent_does_not_declare_is_refused(tmp_path: Path) -> None:
    problems = _channel_problems(tmp_path, channel(method="m-cash"))
    assert problems == [
        "profiles/p1.yaml: channels.0.method: 'm-cash' is no method of 'fakeagent'"
    ]


@pytest.mark.parametrize("ident", ["fakeagent", "my-fakeword-1", "cardfakeagent"])
def test_a_channel_id_holding_a_word_of_an_agent_is_refused(
    tmp_path: Path, ident: str
) -> None:
    """A channel is a method, not an agent (contract 4.7): its id is shown
    to the product and names no agent."""
    problems = _channel_problems(tmp_path, channel(id=ident))
    one(problems, f"channels.0.id: {ident!r} holds")


def test_a_channel_on_a_switched_off_connection_is_valid(tmp_path: Path) -> None:
    """TZ 10.10: ``enabled: false`` is how a connection is switched off."""
    write_set(tmp_path, {"c1": connection(False)}, {"p1": profile(channel())})
    assert read_set(tmp_path, AGENTS).connections["c1"].enabled is False


@pytest.mark.parametrize("currency", ["xts", "XT", "XTSS", "", 840])
def test_the_currency_is_three_capitals(tmp_path: Path, currency: object) -> None:
    write_set(tmp_path, profiles={"p1": {"currency": currency, "channels": []}})
    one(refused(tmp_path), "profiles/p1.yaml: currency")


def test_a_profile_without_its_currency_is_refused(tmp_path: Path) -> None:
    write_set(tmp_path, profiles={"p1": {"channels": []}})
    assert refused(tmp_path) == ["profiles/p1.yaml: currency: Field required"]


def test_every_problem_is_named_at_once(tmp_path: Path) -> None:
    write_set(
        tmp_path,
        {"c1": connection(), "c2": {**connection(), "type": "other", "params": {}}},
        {"p1": profile(channel(connection="c9")), "p2": {"channels": []}},
    )
    (tmp_path / "stray").write_text("", encoding="utf-8")
    problems = refused(tmp_path)
    one(problems, "stray: not a file of the package")
    one(problems, "'other' is no agent's type")
    one(problems, "'c9' is no connection")
    one(problems, "profiles/p2.yaml: currency")


# -- the instance's profile ---------------------------------------------------

SECRETS = {"c1": {"key": f"{MARKER}-c1"}, "c2": {"key": f"{MARKER}-c2"}}


def _two(tmp_path: Path, enabled2: bool = True) -> Path:
    return write_set(
        tmp_path,
        {"c1": connection(), "c2": connection(enabled2, "acc-2"), "c3": connection()},
        {
            "p1": profile(
                channel(), channel(id="qr", kind="qr", connection="c2", method="m-qr")
            ),
            "p2": profile(channel(connection="c3")),
        },
    )


def _resolve_refused(
    directory: Path, label: str, secrets: Mapping[str, object]
) -> list[str]:
    config = read_set(directory, AGENTS)
    with pytest.raises(ConfigError) as caught:
        resolve(config, label, secrets, AGENTS)
    return caught.value.problems


def test_a_label_the_package_does_not_hold_is_refused(tmp_path: Path) -> None:
    assert _resolve_refused(_two(tmp_path), "p9", SECRETS) == [
        "VELPAY_PROFILE: no profile 'p9' in the package"
    ]


def test_each_adapter_gets_its_own_connection_and_secrets_only(tmp_path: Path) -> None:
    """TZ 10.4: an adapter sees the secrets of its connection, never another's
    and never the settings; entries of connections not in the package are not
    read.

    Changed by DM-285: ``c3``, a connection of the package the profile does
    not name, with its entry, now gets an adapter -- finishing, for the
    payments started on it (TZ 10.10); before, it was not read. ``zz``, not
    in the package, is still not read."""
    secrets = {**SECRETS, "c3": {"key": f"{MARKER}-c3"}, "zz": {"any": 1}}
    active = resolve(read_set(_two(tmp_path), AGENTS), "p1", secrets, AGENTS)
    assert sorted(active.connections) == ["c1", "c2"]
    assert sorted(active.adapters) == ["c1", "c2", "c3"]
    assert sorted(active.finishing) == ["c3"]
    first = active.adapters["c1"]
    assert first.id == "c1"
    assert first.params.model_dump() == {"account": "acc-1"}
    assert first.secrets.model_dump() == {"key": f"{MARKER}-c1"}
    assert active.adapters["c2"].secrets.model_dump() == {"key": f"{MARKER}-c2"}
    assert active.adapters["c3"].secrets.model_dump() == {"key": f"{MARKER}-c3"}
    assert MARKER not in repr(first)


def test_a_switched_off_connection_needs_no_secret_and_gets_no_adapter(
    tmp_path: Path,
) -> None:
    active = resolve(
        read_set(_two(tmp_path, enabled2=False), AGENTS),
        "p1",
        {"c1": SECRETS["c1"]},
        AGENTS,
    )
    assert sorted(active.connections) == ["c1", "c2"]
    assert sorted(active.adapters) == ["c1"]


def test_an_enabled_connection_without_its_secret_is_missing(tmp_path: Path) -> None:
    """Changed by DM-327 (was: refused): the connection gets no adapter and
    is ``missing``; the other is offered."""
    active = resolve(
        read_set(_two(tmp_path), AGENTS), "p1", {"c1": SECRETS["c1"]}, AGENTS
    )
    assert sorted(active.adapters) == ["c1"]
    assert active.secrets.missing == {"c2"}
    assert active.secrets.malformed == {}


@pytest.mark.parametrize(
    ("entry", "problems"),
    [
        ({}, ["key: missing"]),
        ({"key": 5}, ["(the entry): not an object of strings"]),
        (
            {"key": f"{MARKER}-x", "other": f"{MARKER}-y"},
            ["other: extra_forbidden"],
        ),
        (f"{MARKER}-z", ["(the entry): not an object of strings"]),
        ([f"{MARKER}-z"], ["(the entry): not an object of strings"]),
        ({"key": None}, ["(the entry): not an object of strings"]),
        ({"key": {"k": f"{MARKER}-n"}}, ["(the entry): not an object of strings"]),
    ],
)
def test_secrets_of_another_form_are_malformed_without_their_value(
    tmp_path: Path, entry: object, problems: list[str]
) -> None:
    """Changed by DM-327 (was: refused): an entry that is not an object of
    strings, or not of its agent's schema, gives the connection no adapter
    -- ``malformed`` with the path and the kind of each problem, never a
    value; the other connection is offered."""
    config = read_set(_two(tmp_path), AGENTS)
    active = resolve(config, "p1", {**SECRETS, "c2": entry}, AGENTS)
    assert sorted(active.adapters) == ["c1"]
    assert active.secrets.malformed == {"c2": problems}
    assert active.secrets.missing == set()
    assert MARKER not in str(active.secrets)


# -- the fingerprint ----------------------------------------------------------


def test_the_fingerprint_is_the_sha256_of_the_canonical_json(tmp_path: Path) -> None:
    """Written out as the consumer would compute it, not by the loader."""
    write_set(tmp_path, {"c1": connection()}, {"p1": profile(channel())})
    active = resolve(read_set(tmp_path, AGENTS), "p1", SECRETS, AGENTS)
    canonical = (
        '{"connections":{"c1":{"attempt":{"lifetime_s":900,"per_minute":60},'
        '"enabled":true,'
        '"health":{"failures":3,'
        '"retry_s":60},"params":{"account":"acc-1"},'
        '"type":"fakeagent"}},"label":"p1","profile":{"channels":[{"connection":'
        '"c1","direction":"topup","fee":{"fixed":0,"payer":"person","percent":"0"},'
        '"id":"card","kind":"card","limits":{"max":null,"min":100},'
        '"method":"m-card"}],"currency":"EUR"}}'
    )
    expected = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    assert active.fingerprint == expected


def _fingerprint(directory: Path, label: str = "p1") -> str:
    return resolve(read_set(directory, AGENTS), label, SECRETS, AGENTS).fingerprint


def test_the_fingerprint_keeps_through_comments_order_and_other_profiles(
    tmp_path: Path,
) -> None:
    """Twin REPEAT: the same profile read twice, written otherwise -- one
    fingerprint."""
    first = _fingerprint(_two(tmp_path / "a"))
    assert first == _fingerprint(_two(tmp_path / "a"))
    other = _two(tmp_path / "b")
    path = other / "profiles" / "p1.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    reordered = "# a comment\n" + yaml.safe_dump(
        dict(reversed(list(document.items()))), sort_keys=False
    )
    path.write_text(reordered, encoding="utf-8")
    (other / "profiles" / "p2.yaml").write_text(
        yaml.safe_dump(profile(channel(connection="c3"), currency="USD")),
        encoding="utf-8",
    )
    assert _fingerprint(other) == first


@pytest.mark.parametrize("change", ["fee", "enabled", "params", "label"])
def test_the_fingerprint_follows_what_the_instance_takes(
    tmp_path: Path, change: str
) -> None:
    base = _fingerprint(_two(tmp_path / "a"))
    other = _two(tmp_path / "b", enabled2=change != "enabled")
    label = "p1"
    if change == "fee":
        path = other / "profiles" / "p1.yaml"
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        document["channels"][0]["fee"]["fixed"] = 1
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
    if change == "params":
        path = other / "connections.yaml"
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        document["connections"]["c1"]["params"]["account"] = "acc-9"
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
    if change == "label":
        (other / "profiles" / "p1.yaml").rename(other / "profiles" / "p3.yaml")
        label = "p3"
    assert _fingerprint(other, label) != base


# -- the schema ---------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(FILES))
def test_the_schema_files_are_the_export_of_the_models(name: str) -> None:
    """TZ 10.5: the file of record is what the models export now."""
    model, title = FILES[name]
    text = (SCHEMA_DIR / name).read_text(encoding="utf-8")
    assert text == rendered(model, title)
    assert json.loads(text)["additionalProperties"] is False
