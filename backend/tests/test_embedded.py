"""An agent whose form the page puts up itself, and that knows its orders by
its own id alone (DM-372): the form of its data, and the document of the page.

The agent is the invented ``zzpay`` of ``tests.agent_data`` turned into such a
one -- no words of an agent, no key of anybody. Every refusal of a file stands
beside the whole file that is taken."""

import json
import re
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.types import ASGIApp

from app.configuration.loader import ConfigError, read_set
from app.main import create_app
from tests.agent_data import (
    KEY,
    agent_document,
    samples_document,
    write_agent,
    zz_connection,
)
from tests.conftest import TEST_ENV, client_for, make_settings, package_tariffs
from tests.fakes import channel, profile, write_set
from tests.test_agent_package import Document, put
from tests.test_invoice_page import NOW

SOURCES = {
    "script-src": ["https://js.zz.example", "https://*.js.zz.example"],
    "frame-src": ["https://js.zz.example", "https://form.zz.example"],
    "connect-src": ["https://api.zz.example"],
    "img-src": ["https://*.zz.example"],
}
BEARER = {"kind": "bearer", "key": "zzkey"}


def document() -> Document:
    """``zzpay`` embedded, asked by its own id with a key in a header; its
    callback stays signed field by field."""
    given = agent_document()
    given["secrets"] = ["zzkey", "zzsign", "zzpage"]
    given["external_hosts"] = []
    given["key_hosts"] = ["api.zz.example"]
    given["signature"] = {**given["signature"], "key": "zzsign"}  # type: ignore[dict-item]
    create = given["create"]
    create["page"] = None  # type: ignore[index]
    create["headers"] = {"Auth": BEARER, "Once": {"kind": "reference"}}  # type: ignore[index]
    create["order"] = "id"  # type: ignore[index]
    create["repeat"] = {  # type: ignore[index]
        "refused": 400,
        "used": {"path": "error", "value": "used"},
        "odd": [409],
    }
    del create["fields"]["at"]  # type: ignore[index]
    del create["fields"]["sign"]  # type: ignore[index]
    readings = given["readings"]
    readings["answer"] = {  # type: ignore[index]
        **readings["event"],  # type: ignore[index]
        "signature": {"kind": "tls"},
        "order": "id",
    }
    given["status"] = {
        "url": "https://api.zz.example/orders/",
        "kind": "get",
        "headers": {"Auth": BEARER},
        "fields": {"with": {"kind": "const", "value": "all"}},
        "by_order": {"probe": "none"},
        "read": "answer",
        "not_found": {"kind": "http", "status": 404},
    }
    given["embedded"] = {
        "script": "https://js.zz.example/v1.js",
        "start": "ZzPay",
        "create": "form",
        "option": "session",
        "key": "zzpage",
        "session": "opens",
        "sources": SOURCES,
    }
    own: Document = json.loads(json.dumps(given))  # nothing of it shared
    return own


def samples() -> Document:
    given = samples_document()
    given["params"] = {"shop": "s-1", "pages": {"m-card": "embedded"}}
    given["secrets"] = {"zzkey": "k", "zzsign": KEY, "zzpage": "p"}
    return given


def test_a_whole_file_is_taken(tmp_path: Path) -> None:
    """The pair of every refusal below."""
    root = write_agent(write_set(tmp_path), document(), samples())
    agent = read_set(root, {}).agents["zzpay"].agent
    assert agent.repeats_creation is True
    assert agent.external_hosts == frozenset()
    assert agent.embedded is not None
    assert agent.embedded.start == "ZzPay"


def test_the_one_before_has_none_of_it(tmp_path: Path) -> None:
    """The type of a page of its own: nothing new in its data, so nothing in
    the fingerprint of an agent whose file did not change."""
    known = read_set(write_agent(write_set(tmp_path)), {}).agents["zzpay"]
    assert (known.agent.embedded, known.agent.repeats_creation) == (None, False)
    assert known.data == agent_document()


HEADER = {
    "kind": "header",
    "header": "X-Sign",
    "time": "t",
    "value": "v",
    "tolerance_s": 60,
}


@pytest.mark.parametrize(
    ("path", "value", "problem"),
    [
        # where a secret goes
        ("key_hosts", ["other.zz.example"], "create.url is on no host of key_hosts"),
        ("key_hosts", [], "create.url is on no host of key_hosts"),
        ("key_hosts", ["api.zz.example"] * 2, "key_hosts: twice"),
        (
            "status/url",
            "https://other.zz.example/orders/",
            "status.url is on no host of key_hosts",
        ),
        ("create/headers/Auth/key", "zzother", "['zzother'] is no secret"),
        ("create/fields/way", BEARER, "does not match any"),
        ("create/headers/auth", BEARER, "create.headers: twice ['auth']"),
        ("create/headers/Bad Name", BEARER, "String should match pattern"),
        # what the page is given
        ("embedded/key", "zzkey", "embedded.key is a secret velpay asks or signs"),
        ("embedded/key", "zzsign", "embedded.key is a secret velpay asks or signs"),
        ("embedded/key", "zzother", "embedded.key: 'zzother' is no secret"),
        ("embedded/script", "https://zz.example/v1.js", "on no host of script-src"),
        ("embedded/script", "http://js.zz.example/v1.js", "on no host of script-src"),
        (
            "embedded/script",
            "https://evil-js.zz.example.evil/v1.js",
            "on no host of script-src",
        ),
        ("embedded/start", "Zz.Pay", "String should match pattern"),
        ("embedded/start", "Zz()", "String should match pattern"),
        ("embedded/create", "form;x", "String should match pattern"),
        ("embedded/option", "__proto__", "String should match pattern"),
        ("embedded/sources/img-src", ["*"], "'*' is no source"),
        ("embedded/sources/img-src", ["https:"], "'https:' is no source"),
        ("embedded/sources/img-src", ["http://zz.example"], "is no source"),
        ("embedded/sources/img-src", ["https://zz.example; x"], "is no source"),
        ("embedded/sources/img-src", ["'unsafe-inline'"], "is no source"),
        ("embedded/sources/img-src", ..., "the sources are of"),
        ("embedded/sources/style-src", [], "Input should be"),
        # one way to the form
        ("external_hosts", ["pay.zz.example"], "the hosts of a page: none with"),
        ("create/page", "links.page", "is create.page or embedded"),
        # who is believed
        ("callback/read", "answer", "a callback is never read by tls"),
        ("status/headers", {}, "an answer read by tls is to a question with a key"),
        ("readings/answer/signature", HEADER, "an answer is not read by a header"),
        (
            "readings/event/signature",
            {**HEADER, "tolerance_s": 0},
            "greater than or equal to 1",
        ),
        (
            "readings/event/signature",
            {**HEADER, "value": "t"},
            "time and value are one entry",
        ),
        # an order by the agent's own id
        ("status/by_order", ..., "create.order and status.by_order are given"),
        ("create/repeat", ..., "order and repeat are given together"),
        ("create/order", ..., "order and repeat are given together"),
        ("create/headers/Once", ..., "a creation repeated has its key in a header"),
        (
            "create/fields/at",
            {"kind": "time"},
            "a creation repeated sends no moment of its own",
        ),
        ("create/repeat/refused", 401, "takes [401] for a word of the order"),
        ("create/repeat/odd", [429], "takes [429] for a word of the order"),
        ("create/repeat/odd", [400], "names a status twice"),
        ("status/url", "https://api.zz.example/orders", "by_order ends with /"),
        ("status/url", "https://api.zz.example/orders?x=/", "by_order ends with /"),
        ("status/by_order/probe", "..", "String should match pattern"),
        ("status/by_order/probe", "a/b", "String should match pattern"),
        (
            "status/not_found",
            {"kind": "field", "column": "step", "number": 1, "when": {"state": "x"}},
            "by_order: not_found is by the HTTP status",
        ),
        # the columns of two bodies
        ("readings/answer/columns/more", "x", "a reading has ['more'], no column"),
        ("outcomes/columns", ["state", "step", "more"], "['more'] is in no reading"),
    ],
)
def test_a_file_of_another_form_is_refused(
    tmp_path: Path, path: str, value: object, problem: str
) -> None:
    root = write_agent(write_set(tmp_path), put(document(), path, value), samples())
    with pytest.raises(ConfigError) as refused:
        read_set(root, {})
    assert [
        p
        for p in refused.value.problems
        if problem in p and p.startswith("agents/zzpay.yaml: ")
    ], refused.value.problems


def test_a_row_no_body_can_fall_in_is_refused(tmp_path: Path) -> None:
    """Each reading has a part of the columns: a row is of one of them."""
    given = document()
    put(given, "readings/event/columns", {"state": "data.state"})
    put(given, "readings/event/log/reason", "state")
    put(given, "readings/answer/columns", {"step": "data.step.state"})
    put(given, "readings/answer/log", {"status": "step", "reason": "step"})
    with pytest.raises(ConfigError, match=r"rows\.0 is of no reading's columns"):
        read_set(write_agent(write_set(tmp_path), given, samples()), {})


@pytest.mark.parametrize("page", ["frame", "external"])
def test_a_connection_of_it_has_no_page(tmp_path: Path, page: str) -> None:
    params = {"shop": "s-1", "pages": {"m-card": page}}
    root = write_agent(
        write_set(tmp_path, {"c1": zz_connection(params=params)}), document(), samples()
    )
    with pytest.raises(ConfigError, match="Input should be 'embedded'"):
        read_set(root, {})


@pytest.mark.parametrize("at", [None, 5])
def test_a_sample_says_its_moment_where_the_header_does(
    tmp_path: Path, at: int | None
) -> None:
    """The headers and the moment are of a body signed in a header, both; a
    sample of another body has neither."""
    given = samples_document()
    sample = given["samples"][0]  # type: ignore[index]
    sample.update({"headers": {"X-Sign": "t=5"}, "at": at})
    with pytest.raises(ConfigError, match="are of a body signed in a header"):
        read_set(write_agent(write_set(tmp_path), samples=given), {})


# -- the document of the page --------------------------------------------------------

USUAL = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self';"
    " connect-src 'self'; frame-src 'none'; frame-ancestors https://instance.test;"
    " form-action 'none'; base-uri 'none'; require-trusted-types-for 'script'"
)
EMBEDDED = (
    "default-src 'none';"
    " script-src 'self' https://js.zz.example https://*.js.zz.example;"
    " style-src 'self'; img-src 'self' https://*.zz.example;"
    " connect-src 'self' https://api.zz.example;"
    " frame-src https://js.zz.example https://form.zz.example;"
    " frame-ancestors https://instance.test;"
    " form-action 'none'; base-uri 'none'; require-trusted-types-for 'script'"
)
SECRETS = {"zzkey": "zz-hidden-key", "zzsign": "zz-hidden-sign", "zzpage": "zz-open"}


def make_app(root: Path, url: str, given: Document) -> ASGIApp:
    page = "embedded" if "embedded" in given else "frame"
    params = {"shop": "s-1", "pages": {"m-card": page}}
    write_set(
        root,
        {"c1": zz_connection(params=params)},
        {"p1": profile(channel(id="card"))},
    )
    write_agent(root, given, samples() if "embedded" in given else None)
    secrets = SECRETS if "embedded" in given else {"zzkey": KEY}
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps({"c1": secrets}),
        }
    )
    return create_app(settings, url, clock=lambda: NOW)


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, document()))


class Metas(HTMLParser):
    """The ``meta`` of a document by name, as a browser reads them."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.found: dict[str, str] = {}
        self.feed(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        given = dict(attrs)
        if tag == "meta" and given.get("name", "") is not None:
            self.found[given.get("name") or ""] = given.get("content") or ""


def test_the_document_names_the_agent_s_script_and_no_key(client: TestClient) -> None:
    response = client.get("/v1/page/embedded/card")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["content-security-policy"] == EMBEDDED
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    metas = Metas(response.text).found
    assert {k: v for k, v in metas.items() if k.startswith("velpay-")} == {
        "velpay-product-origin": "https://instance.test",  # DM-411: the way out
        "velpay-channel": "card",
        "velpay-script": "https://js.zz.example/v1.js",
        "velpay-scripts": "https://js.zz.example https://*.js.zz.example",
        "velpay-start": "ZzPay",
        "velpay-create": "form",
        "velpay-option": "session",
    }
    assert "__VELPAY_" not in response.text
    for secret in SECRETS.values():
        assert secret not in response.text


def test_the_page_itself_has_no_source_of_the_agent(client: TestClient) -> None:
    """The policy of ``GET /`` is what it was with no host of an agent."""
    response = client.get("/")
    assert response.headers["content-security-policy"] == USUAL
    assert "zz.example" not in response.text
    assert client.get("/v1/page/embedded.js").status_code == 200


@pytest.mark.parametrize("name", ["other", "card%22%3E%3Cscript%3E", "Card"])
def test_a_channel_with_no_such_form_has_no_agent_in_the_document(
    client: TestClient, name: str
) -> None:
    """Of the page's own policy, and not blank: ``embedded.js`` says the
    failure, and the neutral text is there without it. Changed by DM-411: the
    product's origin is there, for the way out."""
    response = client.get(f"/v1/page/embedded/{name}")
    assert response.headers["content-security-policy"] == USUAL
    metas = Metas(response.text).found
    assert metas.pop("velpay-product-origin") == "https://instance.test"
    assert {v for k, v in metas.items() if k.startswith("velpay-")} == {""}
    assert re.search(r'<p id="fallback" role="alert">[^<]+</p>', response.text)
    assert '<button id="close" type="button" hidden>Close</button>' in response.text


def test_a_channel_of_a_page_of_its_own_has_no_document_either(
    tmp_path: Path, migrated_db: str
) -> None:
    for client in client_for(make_app(tmp_path, migrated_db, agent_document())):
        found = client.get("/v1/page/embedded/card")
        assert found.headers["content-security-policy"] == USUAL
        assert client.get("/").headers["content-security-policy"] == USUAL.replace(
            "frame-src 'none'", "frame-src https://pay.zz.example"
        )
