"""The rows of ``create.refused`` (DM-392) on the agent that no agent is
(``tests.agent_data``): their form in the package, how an answer to a creation
is read by them, and the samples that show them."""

import dataclasses
from pathlib import Path

import httpx
import pytest

from app.agents.bricks.money import FormError
from app.agents.interface import OrderRefusedError, PageAction
from app.configuration.loader import read_set
from tests.agent_data import (
    agent_document,
    created_sample,
    sample,
    samples_document,
    write_agent,
)
from tests.agents.bricks.test_bricks import PAYMENT, make, run
from tests.agents.bricks.test_bricks import fixed_now as fixed_now
from tests.fakes import write_set
from tests.test_agent_package import problems, put, refused
from tests.test_boundary import REQUEST

Rows = list[dict[str, object]]
PAGE = "https://pay.zz.example/p"


def with_rows(rows: object) -> dict[str, object]:
    return put(agent_document(), "create/refused", rows)


def row(http: object = 200, **when: object) -> dict[str, object]:
    return {"http": http, "when": when}


def taken(root: Path, rows: Rows, *samples: dict[str, object]) -> None:
    """The package with these rows and samples passes."""
    given = samples_document()
    given["samples"] = [sample(), *samples]
    read_set(write_agent(write_set(root), with_rows(rows), given), {})


# -- the form ----------------------------------------------------------------------


def test_the_refusals_are_always_given(tmp_path: Path) -> None:
    found = refused(tmp_path, put(agent_document(), "create/refused", ...))
    assert found == "agents/zzpay.yaml: create.refused: Field required"


def test_an_agent_that_refuses_no_order_says_so_by_an_empty_list(
    tmp_path: Path,
) -> None:
    taken(tmp_path, [])


@pytest.mark.parametrize(
    ("rows", "problem"),
    [
        (None, "create.refused: Input should be a valid list"),
        ([row()], "at least 1 item"),
        ([{"http": 200}], "create.refused.0.when: Field required"),
        ([{"when": {"code": "17"}}], "create.refused.0.http: Field required"),
        ([row(code=17)], "Input should be a valid string"),
        ([row(code="")], "at least 1 character"),
        ([row(code=["17", "18"])], "Input should be a valid string"),
        ([row(code={"gt": 5})], "Input should be a valid string"),
        ([{**row(code="17"), "unless": {}}], "Extra inputs are not permitted"),
        ([row("200", code="17")], "Input should be a valid integer"),
        ([row(401, code="17")], "401 is no status of a refusal of an order"),
        ([row(403, code="17")], "403 is no status of a refusal of an order"),
        ([row(429, code="17")], "429 is no status of a refusal of an order"),
        ([row(201, code="17")], "201 is no status of a refusal of an order"),
        ([row(302, code="17")], "302 is no status of a refusal of an order"),
        ([row(399, code="17")], "399 is no status of a refusal of an order"),
        ([row(500, code="17")], "500 is no status of a refusal of an order"),
        ([row(code="17"), row(code="17")], "refused.1 is never reached: refused.0"),
        (
            [row(code="1"), row(code="17"), row(code="17", type="x")],
            "refused.2 is never reached: refused.1",
        ),
    ],
)
def test_rows_of_another_form_are_refused(
    tmp_path: Path, rows: object, problem: str
) -> None:
    found = problems(write_agent(write_set(tmp_path), with_rows(rows)))
    assert [p for p in found if problem in p and p.startswith("agents/zzpay.yaml: ")]


def test_the_pairs_of_the_rows_refused(tmp_path: Path) -> None:
    """The same texts under another HTTP status, and the closer row before the
    wider one, are each reached."""
    rows = [
        row(code="17", type="x"),
        row(code="17"),
        row(400, code="17"),
        row(499, code="17"),
    ]
    taken(
        tmp_path,
        rows,
        created_sample(body='{"code":17,"type":"x"}'),
        created_sample(body='{"code":17}'),
        created_sample(http=400, body='{"code":17}'),
        created_sample(http=499, body='{"code":17}'),
    )


# -- an answer read ----------------------------------------------------------------

ROWS: Rows = [
    {"http": 200, "when": {"fault.code": "17"}},
    {"http": 200, "when": {"fault.code": "18", "fault.final": "true"}},
    {"http": 400, "when": {"fault.kind": "sum", "fault.code": "small"}},
]


def created(http: int, body: str) -> object:
    adapter, _ = make(
        lambda _: httpx.Response(http, content=body.encode()), with_rows(ROWS)
    )
    asked = dataclasses.replace(REQUEST, payment_id=PAYMENT, method="m-card")
    return run(adapter.create_payment(asked))


@pytest.mark.parametrize(
    ("http", "body"),
    [
        (200, '{"fault":{"code":17}}'),
        (200, '{"fault":{"code":"17"}}'),
        (200, '{"fault":{"code":17,"text":"any"},"more":1}'),
        (200, '{"fault":{"code":18,"final":true}}'),
        (200, '{"fault":{"code":18,"final":"true"}}'),
        (400, '{"fault":{"kind":"sum","code":"small"}}'),
        # nothing opens the form: a name with no address in it
        (200, '{"links":{"page":null},"fault":{"code":17}}'),
        (200, '{"links":{"page":""},"fault":{"code":17}}'),
        (200, '{"links":{"page":5},"fault":{"code":17}}'),
        (
            400,
            f'{{"links":{{"page":"{PAGE}"}},"fault":{{"kind":"sum","code":"small"}}}}',
        ),
    ],
)
def test_an_answer_of_a_row_is_a_refusal_of_the_order(http: int, body: str) -> None:
    with pytest.raises(OrderRefusedError):
        created(http, body)


@pytest.mark.parametrize(
    ("http", "body"),
    [
        # the text exactly as written
        (200, '{"fault":{"code":17.0}}'),
        (200, '{"fault":{"code":"17 "}}'),
        (200, '{"fault":{"code":"017"}}'),
        (200, '{"fault":{"code":[17]}}'),
        (200, '{"fault":{"code":null}}'),
        (200, '{"fault.code":17}'),
        (200, '{"code":17}'),
        # every column of the row, and its HTTP status
        (200, '{"fault":{"code":18}}'),
        (200, '{"fault":{"code":18,"final":false}}'),
        (400, '{"fault":{"kind":"sum"}}'),
        (400, '{"fault":{"code":"small"}}'),
        (400, '{"fault":{"kind":"SUM","code":"small"}}'),
        (400, '{"fault":{"code":17}}'),
        (422, '{"fault":{"kind":"sum","code":"small"}}'),
        (200, '{"fault":{"kind":"sum","code":"small"}}'),
        # no row, the address under another name, no object
        (200, "{}"),
        (200, f'{{"links":{{"address":"{PAGE}"}}}}'),
        (200, f'{{"page":"{PAGE}"}}'),
        (200, ""),
        (200, "<html></html>"),
        (200, "[]"),
        (200, "17"),
        (400, ""),
        (404, "not found"),
        (201, f'{{"links":{{"page":"{PAGE}"}}}}'),
        (302, ""),
    ],
)
def test_any_other_answer_is_not_of_the_agent_s_form(http: int, body: str) -> None:
    with pytest.raises(FormError):
        created(http, body)


def test_an_address_is_read_before_the_rows() -> None:
    """An order that was made is never taken for one refused."""
    body = f'{{"links":{{"page":"{PAGE}"}},"fault":{{"code":17}}}}'
    assert created(200, body) == PageAction(kind="external", url=PAGE)


# -- the samples -------------------------------------------------------------------


def test_every_row_has_a_sample(tmp_path: Path) -> None:
    """However many samples there are of another row."""
    given = samples_document()
    given["samples"] = [sample(), created_sample(), created_sample()]
    rows = [row(**{"fault.code": "17"}), row(**{"fault.code": "18"})]
    assert refused(tmp_path, with_rows(rows), given) == (
        "agents/zzpay.samples.yaml: no sample of create.refused.1"
    )


def test_refusals_alone_ask_for_the_file_of_samples(tmp_path: Path) -> None:
    """No row says ``approved``: the refusals want their bodies all the same;
    the pair, with none of either, has nothing to show."""
    document = put(agent_document(), "outcomes/rows/0/then", "pending")
    root = write_agent(write_set(tmp_path / "a"), document, samples=False)
    assert problems(root) == ["agents/zzpay.samples.yaml: no such file"]
    none = put(document, "create/refused", [])
    read_set(write_agent(write_set(tmp_path / "b"), none, samples=False), {})


PAGED = f'{{"links":{{"page":"{PAGE}"}}}}'


@pytest.mark.parametrize(
    ("given", "problem"),
    [
        (created_sample("page"), "samples.2: refused, expected page"),
        (created_sample("not_in_form"), "samples.2: refused, expected not_in_form"),
        (created_sample(body="{}"), "samples.2: not_in_form, expected refused"),
        (created_sample(http=400), "samples.2: not_in_form, expected refused"),
        (created_sample(body="x"), "samples.2: not_in_form, expected refused"),
        (created_sample(body=PAGED), "samples.2: page, expected refused"),
        (created_sample("not_in_form", body=PAGED), "page, expected not_in_form"),
    ],
)
def test_a_sample_of_another_verdict_is_refused(
    tmp_path: Path, given: dict[str, object], problem: str
) -> None:
    whole = samples_document()
    whole["samples"] = [sample(), created_sample(), given]
    assert refused(tmp_path, samples=whole) == (
        f"agents/zzpay.samples.yaml: samples.2: {problem.removeprefix('samples.2: ')}"
    )


def test_each_verdict_of_a_creation_is_shown_by_a_sample(tmp_path: Path) -> None:
    taken(
        tmp_path,
        [row(**{"fault.code": "17"})],
        created_sample(),
        created_sample("page", body=PAGED),
        created_sample("not_in_form", body="{}"),
        created_sample("not_in_form", http=500, body=""),
    )


@pytest.mark.parametrize(
    ("changed", "problem"),
    [
        ({"amount": 1}, "Extra inputs are not permitted"),
        ({"order": "x"}, "Extra inputs are not permitted"),
        ({"verdict": "approved"}, "Input should be 'page', 'refused' or 'not_in_form'"),
        ({"http_status": None}, "Input should be a valid integer"),
        ({"source": "guessed"}, "Input should be 'recorded' or 'documented'"),
    ],
)
def test_a_sample_of_a_creation_of_another_form_is_refused(
    tmp_path: Path, changed: dict[str, object], problem: str
) -> None:
    given = samples_document()
    given["samples"] = [sample(), {**created_sample(), **changed}]
    assert problem in refused(tmp_path, samples=given)
