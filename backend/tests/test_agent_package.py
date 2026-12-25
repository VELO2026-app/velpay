"""A type of an agent as a file of the package (DM-371, TZ 10.1): its form,
closed and with no expression in it; the names in it that must point at what
it declares; the bodies that show its table of money; the core's bounds on
it; its place in the fingerprint of the configuration.

The agent is the invented one of ``tests.agent_data``. Every refusal is
checked by the problem it names (``tests.test_configuration``)."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from app.agents.boundary import Connections
from app.agents.interface import HttpClient
from app.configuration.loader import ActiveProfile, ConfigError, read_set, resolve
from app.main import create_app
from app.validate import check_package
from tests.agent_data import (
    KEY,
    agent_document,
    sample,
    samples_document,
    write_agent,
    zz_connection,
)
from tests.conftest import TEST_ENV, make_settings
from tests.fakes import AGENTS, channel, profile, tariffs_of, write_set

Document = dict[str, object]


def problems(root: Path) -> list[str]:
    with pytest.raises(ConfigError) as refused:
        read_set(root, {})
    return refused.value.problems


def refused(root: Path, agent: object = None, samples: object = None) -> str:
    """The one problem of a package with this agent."""
    (found,) = problems(write_agent(write_set(root), agent, samples))
    return found


def put(document: Document, path: str, value: object) -> Document:
    """``document`` with ``value`` at a path of names and numbers joined by
    ``/``; ``...`` takes the field out."""
    *way, last = path.split("/")
    at: object = document
    for name in way:
        at = at[int(name)] if isinstance(at, list) else at[name]  # type: ignore[index]
    if value is ...:
        del at[last]  # type: ignore[attr-defined]
    elif isinstance(at, list):
        at[int(last)] = value
    else:
        at[last] = value  # type: ignore[index]
    return document


# -- the form ----------------------------------------------------------------------


def test_a_whole_file_is_taken(tmp_path: Path) -> None:
    """The pair of every refusal below."""
    found = read_set(write_agent(write_set(tmp_path)), {})
    assert list(found.agents) == ["zzpay"]


@pytest.mark.parametrize("field", sorted(agent_document()))
def test_every_field_of_an_agent_is_required(tmp_path: Path, field: str) -> None:
    """No default stands for anything of an agent (par0 3)."""
    found = refused(tmp_path, put(agent_document(), field, ...))
    assert found == f"agents/zzpay.yaml: {field}: Field required"


@pytest.mark.parametrize(
    ("path", "value", "problem"),
    [
        # no expression, condition or template: a closed form
        ("outcomes/rows/0/when/step", {"gt": 5}, "Input should be a valid string"),
        ("outcomes/rows/0/when/step", ["paid", "x"], "Input should be a valid string"),
        ("outcomes/rows/0/when/step", 1100, "Input should be a valid string"),
        ("outcomes/rows/0/if", "step == 'paid'", "Extra inputs are not permitted"),
        ("create/fields/sum", "{charge} / 100", "valid dictionary or object"),
        ("create/fields/sum/kind", "expression", "does not match any"),
        ("create/fields/sum/field", "charge * 2", "Input should be 'amount'"),
        ("outcomes/rows/0/then", "paid", "Input should be"),
        # a kind off its list
        ("signature/kind", "rsa", "Input should be 'hmac'"),
        ("signature/hash", "sha1", "Input should be 'md5'"),
        ("amount/kind", "float", "Input should be 'decimal' or 'minor'"),
        ("callback/reply/kind", "text", "does not match any"),
        ("status/not_found/kind", "body", "does not match any"),
        ("status/not_found/status", 200, "greater than or equal to 400"),
        # a row
        ("outcomes/rows", [], "at least 1 item"),
        ("outcomes/rows/0/when", {}, "at least 1 item"),
        (
            "outcomes/rows/1/when",
            {"state": "done", "step": "paid"},
            "rows.1 is never reached: rows.0 takes it",
        ),
        (
            "outcomes/rows/0/when",
            {"state": "done"},
            "rows.1 is never reached: rows.0 takes it",
        ),
        ("outcomes/rows/0/when", {"sate": "done"}, "rows.0 names ['sate'], no column"),
        ("outcomes/columns", ["state", "step", "state"], "a column twice: ['state']"),
        # a name that points at nothing
        ("signature/key", "zzother", "'zzother' is no secret"),
        ("create/fields/shop/name", "shoppe", "['shoppe'] is no parameter"),
        ("create/fields/sign/of", ["ref", "total"], "signs ['total'], no field of it"),
        ("create/fields/sign/of", ["ref", "sign"], "signs ['sign'], no field of it"),
        ("create/fields/sign/of", ["ref", "ref"], "signs twice: ['ref']"),
        ("status/fields/sign/of", ["sum"], "signs ['sum'], no field of it"),
        ("callback/read", "order", "callback.read: 'order' is no reading"),
        ("status/read", "order", "status.read: 'order' is no reading"),
        (
            "status/not_found",
            {"kind": "field", "column": "code", "number": 1, "when": {"state": "x"}},
            "status.not_found names ['code'], no column",
        ),
        (
            "status/not_found",
            {"kind": "field", "column": "step", "number": 1, "when": {}},
            "at least 1 item",
        ),
        ("readings/event/expects/0/param", "shoppe", "['shoppe'] is no parameter"),
        ("readings/event/log/reason", "code", "log names ['code'], no column"),
        (
            "readings/event/columns",
            {"state": "data.state"},
            "log names ['step'], no column",
        ),
        ("params", {"shop": "text", "pages": "text"}, "pages is of every connection"),
        ("params/shop", "number", "Input should be 'text' or 'domain'"),
        # money under the signature
        (
            "readings/event/signature/of",
            ["shop", "data.ref", "data.cur", "data.state", "data.step.state"],
            "money stands on ['data.sum'], not under the signature",
        ),
        (
            "readings/event/signature/of",
            ["shop", "data.ref", "data.sum", "data.cur", "data.state"],
            "money stands on ['data.step.state'], not under the signature",
        ),
        ("readings/event/amount", "data.total", "money stands on ['data.total']"),
        ("readings/event/signature/of", [], "at least 1 item"),
        # an address
        ("create/url", "http://api.zz.example/orders", "create.url is not https"),
        ("create/url", "https://api.zz.example:444/orders", "create.url is not https"),
        ("create/url", "https://u@api.zz.example/orders", "create.url is not https"),
        ("status/url", "https://10.0.0.5/ask", "status.url is not https"),
        ("status/url", "https://postgres/ask", "status.url is not https"),
        ("status/url", "https://api.zz.example\\@evil", "status.url is not https"),
        # the core's bounds
        ("timeouts", {"status": 0}, "greater than 0"),
        ("timeouts", {"repeat": 1}, "Input should be"),
        ("timeouts", {"status": 10.5}, "timeouts.status: more than the core's 10 s"),
        (
            "timeouts",
            {"parse_callback": 3},
            "timeouts.parse_callback: more than the core's 2 s",
        ),
        ("secrets", ["zzkey", "zzkey"], "secrets: twice ['zzkey']"),
        ("methods", {}, "at least 1 item"),
        ("words", ["zz pay"], "String should match pattern"),
    ],
)
def test_a_file_of_another_form_is_refused(
    tmp_path: Path, path: str, value: object, problem: str
) -> None:
    found = problems(
        write_agent(write_set(tmp_path), put(agent_document(), path, value))
    )
    assert [p for p in found if problem in p and p.startswith("agents/zzpay.yaml: ")]


def test_a_text_like_an_expression_is_sent_as_it_is(tmp_path: Path) -> None:
    """A constant is a constant: never evaluated, so never refused either."""
    text = "{{ charge }} if ${currency}"
    document = put(
        agent_document(), "create/fields/way", {"kind": "const", "value": text}
    )
    found = read_set(write_agent(write_set(tmp_path), document), {})
    create = found.agents["zzpay"].data["create"]
    assert create["fields"]["way"]["value"] == text  # type: ignore[index, call-overload]


def test_the_core_s_timeouts_themselves_are_taken(tmp_path: Path) -> None:
    document = put(agent_document(), "timeouts", {"status": 10, "parse_callback": 0.5})
    agent = read_set(write_agent(write_set(tmp_path), document), {}).agents["zzpay"]
    assert dict(agent.agent.timeouts) == {"status": 10.0, "parse_callback": 0.5}


def test_a_timeout_of_the_type_is_the_boundary_s(tmp_path: Path) -> None:
    document = put(agent_document(), "timeouts", {"status": 1.5})
    active = _active(tmp_path, document)
    made = Connections(
        active.connections, active.adapters, active.agents, HttpClient()
    ).limits("c1")
    assert (made["status"], made["create_payment"]) == (1.5, 10.0)


# -- the files ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["Zzpay.yaml", "zzpay.yml", "zz.pay.yaml", "zzpay.json", ".zz.yaml", "zzmore"],
)
def test_a_file_not_of_an_agent_is_refused(tmp_path: Path, name: str) -> None:
    write_agent(write_set(tmp_path))
    (tmp_path / "agents" / name).write_text("{}\n", encoding="utf-8")
    assert problems(tmp_path) == [
        f"agents/{name}: not a type of an agent -- <type>.yaml or <type>.samples.yaml"
    ]


def test_samples_of_no_type_are_refused(tmp_path: Path) -> None:
    write_agent(write_set(tmp_path))
    (tmp_path / "agents" / "zzpay.yaml").unlink()
    assert problems(tmp_path) == ["agents/zzpay.samples.yaml: samples of no type"]


def test_a_type_given_twice_is_refused(tmp_path: Path) -> None:
    """The strict fake of the tests, and a file of the package of its name."""
    write_agent(write_set(tmp_path), name="fakeagent")
    with pytest.raises(ConfigError) as caught:
        read_set(tmp_path, AGENTS)
    assert caught.value.problems == ["agents/fakeagent.yaml: a type given twice"]


def test_a_connection_of_a_type_the_package_has_not_is_refused(tmp_path: Path) -> None:
    write_set(tmp_path, {"c1": zz_connection()})
    assert problems(tmp_path) == [
        "connections.yaml: connections.c1.type: 'zzpay' is no agent's type"
    ]


@pytest.mark.parametrize(
    ("params", "problem"),
    [
        ({"pages": {"m-card": "frame"}}, "params.shop: Field required"),
        ({"shop": "", "pages": {"m-card": "frame"}}, "params.shop: String should"),
        ({"shop": "s"}, "params.pages: Field required"),
        ({"shop": "s", "pages": {}}, "pages names exactly the methods ['m-card']"),
        ({"shop": "s", "pages": {"m-card": "embedded"}}, "'frame' or 'external'"),
        ({"shop": "s", "pages": {"m-card": "frame"}, "x": 1}, "params.x: Extra"),
    ],
)
def test_the_params_of_a_connection_are_of_the_type(
    tmp_path: Path, params: object, problem: str
) -> None:
    write_agent(write_set(tmp_path, {"c1": zz_connection(params=params)}))
    (found,) = problems(tmp_path)
    assert problem in found


# -- the samples -------------------------------------------------------------------


def test_an_agent_that_takes_money_has_its_samples(tmp_path: Path) -> None:
    """Changed by DM-392: with no refusal of an order, which asks for them
    too (``tests/agents/bricks/test_refusal.py``)."""
    document = put(agent_document(), "create/refused", [])
    write_agent(write_set(tmp_path), document, samples=False)
    assert problems(tmp_path) == ["agents/zzpay.samples.yaml: no such file"]


def test_every_row_of_money_has_a_sample(tmp_path: Path) -> None:
    """Two rows say ``approved``; the sample shows the first alone -- however
    many samples there are of it."""
    document = put(agent_document(), "outcomes/rows/1/then", "approved")
    found = refused(tmp_path / "a", document, samples_document(sample(), sample()))
    assert found == (
        "agents/zzpay.samples.yaml: no sample of outcomes.rows.1, which says approved"
    )
    both = samples_document(sample(), sample(step="wait"))
    read_set(write_agent(write_set(tmp_path / "b"), document, both), {})


@pytest.mark.parametrize(
    ("samples", "problem"),
    [
        # the table says money where the body says none: the misprint it is for
        ([sample("pending")], "approved 50750 EUR, expected pending 50750 EUR"),
        ([sample(), {**sample(), "amount": 507}], "expected approved 507 EUR"),
        ([sample(), {**sample(), "currency": "USD"}], "expected approved 50750 USD"),
        (
            [sample(), {**sample(), "order": "00000000-0000-4000-8000-0000000000ab"}],
            "approved 50750 EUR of another order",
        ),
        ([sample(), sample("form", step="paid")], "expected form None None"),
        (
            [sample(), {**sample(), "body": "{}"}],
            "unconfirmed None None, expected approved",
        ),
    ],
)
def test_a_sample_that_comes_to_something_else_is_refused(
    tmp_path: Path, samples: list[dict[str, object]], problem: str
) -> None:
    write_agent(write_set(tmp_path), samples=samples_document(*samples))
    hit = [p for p in problems(tmp_path) if problem in p]
    assert len(hit) == 1
    assert hit[0].startswith("agents/zzpay.samples.yaml: samples.")


def test_a_misprint_in_the_table_of_money_is_refused(tmp_path: Path) -> None:
    """What the samples are for (TZ 10.1): ``wait`` read as money."""
    document = put(agent_document(), "outcomes/rows/1/then", "approved")
    samples = samples_document(sample(), sample("pending", step="wait"))
    found = problems(write_agent(write_set(tmp_path), document, samples))
    assert (
        "agents/zzpay.samples.yaml: samples.1: approved 50750 EUR, expected" in found[0]
    )


ASKED = {**sample(), "call": "status", "http_status": 200}


@pytest.mark.parametrize(
    "samples",
    [
        [ASKED],
        [sample(), {**sample("unknown"), "call": "status", "http_status": 404}],
        [sample(), {**sample("form"), "call": "status", "http_status": 500}],
        [sample(), sample("form", step="new")],
        [sample(), sample("not_ours", state="other")],
        [sample(), {**sample("unconfirmed"), "body": "x"}],
        [
            sample(),
            {
                **sample("order_odd", step="new"),
                **{"call": "status"},
                "http_status": 200,
            },
        ],
        [sample(), sample("expired", state="gone")],
    ],
)
def test_each_verdict_is_shown_by_a_sample(
    tmp_path: Path, samples: list[dict[str, object]]
) -> None:
    root = write_agent(write_set(tmp_path), samples=samples_document(*samples))
    assert list(read_set(root, {}).agents) == ["zzpay"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda d: put(d, "samples", []), "samples: List should have at least 1"),
        (lambda d: put(d, "samples/0/source", "guessed"), "'recorded' or 'documented'"),
        (lambda d: put(d, "samples/0/origin", ""), "origin: String should have"),
        (lambda d: put(d, "samples/0/call", "probe"), "does not match any"),
        (lambda d: put(d, "samples/0/order", "x"), "order: String should match"),
        (lambda d: put(d, "params/shop", ...), "shop: missing"),
        (lambda d: put(d, "secrets/zzkey", ...), "zzkey: missing"),
    ],
)
def test_samples_of_another_form_are_refused(
    tmp_path: Path, change: Callable[[Document], Document], problem: str
) -> None:
    found = refused(tmp_path, samples=change(samples_document()))
    assert problem in found


def test_no_problem_of_the_samples_shows_a_secret(tmp_path: Path) -> None:
    document = put(samples_document(), "secrets", {"zzkey": KEY, "more": KEY})
    found = refused(tmp_path, samples=document)
    assert "more: extra_forbidden" in found
    assert KEY not in found


# -- the start, the check, the fingerprint -----------------------------------------


def _active(root: Path, document: object = None, **changed: object) -> ActiveProfile:
    write_set(
        root,
        {"c1": zz_connection(**changed)},
        {"p1": profile(channel()), "p2": profile()},
    )
    write_agent(root, document)
    config = read_set(root, {})
    return resolve(
        config,
        "p1",
        {"c1": {"zzkey": KEY}},
        config.agents,
        tariffs=tariffs_of(root),
    )


def test_a_table_of_money_changed_changes_the_fingerprint(tmp_path: Path) -> None:
    first = _active(tmp_path / "a").fingerprint
    assert _active(tmp_path / "b").fingerprint == first
    changed = put(agent_document(), "outcomes/rows/3/then", "declined")
    assert _active(tmp_path / "c", changed).fingerprint != first


def test_a_type_no_connection_of_the_profile_is_of_is_not_in_it(tmp_path: Path) -> None:
    first = _active(tmp_path).fingerprint
    write_agent(tmp_path, name="zzmore")
    config = read_set(tmp_path, {})
    assert sorted(config.agents) == ["zzmore", "zzpay"]
    again = resolve(
        config,
        "p1",
        {"c1": {"zzkey": KEY}},
        config.agents,
        tariffs=tariffs_of(tmp_path),
    )
    assert again.fingerprint == first


def test_the_adapter_of_a_type_gets_its_own_secret_hidden(tmp_path: Path) -> None:
    active = _active(tmp_path)
    given = active.adapters["c1"].secrets
    assert given.model_dump(by_alias=True) == {"zzkey": KEY}
    for shown in (repr(given), str(given), f"{given}", repr(active.adapters["c1"])):
        assert KEY not in shown


@pytest.mark.parametrize("entry", [{}, {"zzkey": ""}, {"zzkey": KEY, "more": "x"}])
def test_a_secret_of_another_form_is_malformed(
    tmp_path: Path, entry: dict[str, object]
) -> None:
    write_set(tmp_path, {"c1": zz_connection()}, {"p1": profile(channel())})
    config = read_set(write_agent(tmp_path), {})
    active = resolve(
        config, "p1", {"c1": entry}, config.agents, tariffs=tariffs_of(tmp_path)
    )
    assert list(active.secrets.malformed) == ["c1"]
    assert active.adapters == {}


def test_a_secret_of_any_length_is_taken(tmp_path: Path) -> None:
    """The pair: the length of a key is the agent's affair."""
    write_set(tmp_path, {"c1": zz_connection()}, {"p1": profile(channel())})
    config = read_set(write_agent(tmp_path), {})
    entry = {"c1": {"zzkey": "k" * 4000}}
    active = resolve(config, "p1", entry, config.agents, tariffs=tariffs_of(tmp_path))
    assert active.secrets.malformed == {}
    assert list(active.adapters) == ["c1"]


def test_the_channel_s_id_holds_no_word_of_the_file(tmp_path: Path) -> None:
    write_set(
        tmp_path, {"c1": zz_connection()}, {"p1": profile(channel(id="my-zzterm"))}
    )
    (found,) = problems(write_agent(tmp_path))
    assert "channels.0.id: 'my-zzterm' holds 'zzterm' of the agent zzpay" in found


def test_a_wrong_table_stops_the_check_and_the_start_alike(
    tmp_path: Path, test_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """One reading (TZ 10.12): what the check refuses, velpay does not start
    on. The pair: the same package with its samples right passes both."""
    root = write_agent(write_set(tmp_path))
    settings = make_settings({**TEST_ENV, "VELPAY_CONFIG_DIR": str(root)})
    assert check_package(root) == 0
    create_app(settings, test_url)
    write_agent(root, put(agent_document(), "outcomes/rows/0/then", "declined"))
    assert check_package(root) == 1
    assert "expected approved 50750 EUR" in capsys.readouterr().err
    with pytest.raises(ConfigError, match="expected approved 50750 EUR"):
        create_app(settings, test_url)


def test_the_package_of_the_form_before_is_refused_by_name(tmp_path: Path) -> None:
    """velpay-config v0.4.0 (671188b) in its form: a connection with no
    ``reconcile`` and no file of its agent. The first problem names the field."""
    old = {k: v for k, v in zz_connection().items() if k != "reconcile"}
    write_set(tmp_path, {"c1": old}, {"p1": profile(channel())})
    assert problems(tmp_path) == [
        "connections.yaml: connections.c1.reconcile: Field required",
        "profiles/p1.yaml: channels.0.connection: 'c1' is no connection",
    ]


@pytest.mark.parametrize(
    ("reconcile", "field"),
    [
        ({"first_s": 60}, "reconcile.every_s: Field required"),
        ({"every_s": 30}, "reconcile.first_s: Field required"),
        ({"first_s": 19, "every_s": 30}, "reconcile.first_s: Input should be greater"),
        ({"first_s": 60, "every_s": 29}, "reconcile.every_s: Input should be greater"),
        (
            {"first_s": 60.5, "every_s": 30},
            "reconcile.first_s: Input should be a valid",
        ),
        (
            {"first_s": "60", "every_s": 30},
            "reconcile.first_s: Input should be a valid",
        ),
        (
            {"first_s": 60, "every_s": True},
            "reconcile.every_s: Input should be a valid",
        ),
        ({"first_s": 60, "every_s": 30, "x": 1}, "reconcile.x: Extra inputs"),
    ],
)
def test_reconcile_of_another_form_is_refused(
    tmp_path: Path, reconcile: object, field: str
) -> None:
    write_agent(write_set(tmp_path, {"c1": zz_connection(reconcile=reconcile)}))
    (found,) = problems(tmp_path)
    assert found.startswith(f"connections.yaml: connections.c1.{field}")


def test_the_least_of_reconcile_is_taken(tmp_path: Path) -> None:
    least = {"first_s": 20, "every_s": 30}
    root = write_agent(write_set(tmp_path, {"c1": zz_connection(reconcile=least)}))
    found = read_set(root, {}).connections["c1"].reconcile
    assert (found.first_s, found.every_s) == (20, 30)


def test_a_package_as_yaml_gives_the_order_of_the_fields(tmp_path: Path) -> None:
    """The fields of a request go in the order of the file."""
    root = write_agent(write_set(tmp_path))
    path = root / "agents" / "zzpay.yaml"
    path.write_text(yaml.safe_dump(agent_document(), sort_keys=False), encoding="utf-8")
    create = read_set(root, {}).agents["zzpay"].data["create"]
    names = json.loads(json.dumps(create))["fields"]
    assert list(names) == ["shop", "ref", "sum", "cur", "way", "at", "sign"]
