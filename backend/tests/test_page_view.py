"""The payment page itself (DM-261, ``app.page_view``): its routes, their
headers and types, the policy of its content, the texts of the Brand by
language, the skin and the logo; the start with no Brand and with a Brand
of a wrong form.

The app is that of the page's tests (tests/test_invoice_page.py): ``c1`` of
the strict fake agent, whose ``external_hosts`` are ``pay.`` and
``qr.fake-agent.example``; the Brand -- tests/fixtures/payments (its own
skin, a logo, ``uk`` and ``pt-br``). Every expected value is written out.
"""

import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.types import ASGIApp

from app.brand import NEUTRAL
from app.main import create_app
from app.page_view import policy
from tests.conftest import (
    BRAND_SET,
    TEST_ENV,
    client_for,
    make_settings,
    package_tariffs,
)
from tests.fakes import AGENTS, connection, profile, write_set
from tests.test_invoice_page import CHANNELS, NOW, SECRETS, make_app, token

POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self';"
    " connect-src 'self';"
    " frame-src https://pay.fake-agent.example https://qr.fake-agent.example;"
    " frame-ancestors https://instance.test; form-action 'none'; base-uri 'none';"
    " require-trusted-types-for 'script'"
)
LOGO_POLICY = "default-src 'none'; style-src 'unsafe-inline'"
PAGE_HEADERS = {
    "referrer-policy": "no-referrer",
    "x-content-type-options": "nosniff",
    "cache-control": "no-store",
}
SKIN_CSS = (
    ":root{--velpay-primary:#0b6e4f;--velpay-background:#fdfdf8;"
    "--velpay-text:#202020;--velpay-error:#a00000;--velpay-font:serif}\n"
)
NEUTRAL_SKIN_CSS = (
    ":root{--velpay-primary:#1f4fd1;--velpay-background:#ffffff;"
    "--velpay-text:#1a1a1a;--velpay-error:#b3261e;--velpay-font:system-ui}\n"
)
STATIC = Path(__file__).parent.parent / "app" / "page_static"


def brand_app(root: Path, url: str, payments: str | None) -> ASGIApp:
    """The page's app with ``VELPAY_PAYMENTS_DIR`` = ``payments``, or with
    none at all."""
    write_set(root, {"c1": connection()}, {"p1": profile(*CHANNELS)})
    values = {
        **TEST_ENV,
        "VELPAY_CONFIG_DIR": str(root),
        "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
        "VELPAY_CONNECTION_SECRETS": SECRETS,
    }
    del values["VELPAY_PAYMENTS_DIR"]
    if payments is not None:
        values["VELPAY_PAYMENTS_DIR"] = payments
    return create_app(make_settings(values), url, AGENTS, clock=lambda: NOW)


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


@pytest.fixture
def neutral(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(brand_app(tmp_path / "set", migrated_db, None))


# -- the routes and their headers --------------------------------------------


@pytest.mark.parametrize(
    ("path", "media"),
    [
        ("/", "text/html; charset=utf-8"),
        ("/page.css", "text/css; charset=utf-8"),
        ("/logic.js", "text/javascript; charset=utf-8"),
        ("/page.js", "text/javascript; charset=utf-8"),
        ("/brand/skin.css", "text/css; charset=utf-8"),
        ("/brand/logo.svg", "image/svg+xml"),
        ("/v1/page/texts?lang=uk", "application/json"),
    ],
)
def test_every_route_of_the_page_has_its_type_and_the_three_headers(
    client: TestClient, path: str, media: str
) -> None:
    response = client.get(path)
    assert response.status_code == 200
    assert response.headers["content-type"] == media
    for name, value in PAGE_HEADERS.items():
        assert response.headers[name] == value


def test_the_page_with_the_token_alone_is_isolated(client: TestClient) -> None:
    """DM-417: the document whose address holds the token is out of the reach
    of the agent's script of a neighbour window; the document that script is in
    has no such header -- of one kind, the two would see each other again."""
    name = "document-isolation-policy"
    assert client.get("/").headers.get_list(name) == ["isolate-and-credentialless"]
    for path in (
        "/v1/page/embedded/card",
        "/v1/page/embedded/other",
        "/v1/page/embedded.js",
        "/page.js",
        "/logic.js",
        "/page.css",
        "/brand/skin.css",
        "/brand/logo.svg",
        "/v1/page/texts",
        "/health",
    ):
        response = client.get(path)
        assert response.status_code == 200
        assert name not in response.headers, path
    for path in ("/v1/page/invoice", "/v1/page/payment", "/v1/page/attempt"):
        assert name not in client.post(path, json={}).headers, path


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/page/invoice", {"token": "x.y"}),
        ("/v1/page/payment", {"token": "x.y"}),
        ("/v1/page/attempt", {"attempt": "x.y"}),
    ],
)
def test_the_endpoints_of_the_page_have_the_three_headers_on_a_refusal(
    client: TestClient, path: str, body: object
) -> None:
    response = client.post(path, json=body)
    assert response.status_code == 422
    for name, value in PAGE_HEADERS.items():
        assert response.headers[name] == value


def test_the_endpoints_of_the_page_have_them_on_an_answer(client: TestClient) -> None:
    response = client.post("/v1/page/invoice", json={"token": token()})
    assert response.status_code == 200
    for name, value in PAGE_HEADERS.items():
        assert response.headers[name] == value


@pytest.mark.parametrize("path", ["/health", "/ready", "/v1/facts?limit=1&wait=0"])
def test_the_routes_of_the_service_are_not_the_page_s(
    client: TestClient, path: str
) -> None:
    """The headers are the page's: the service's own routes are left as
    they were."""
    response = client.get(path)
    assert "referrer-policy" not in response.headers
    assert "x-content-type-options" not in response.headers


def test_each_of_the_three_headers_comes_once(client: TestClient) -> None:
    response = client.get("/")
    names = [name for name, _ in response.headers.multi_items()]
    for name in PAGE_HEADERS:
        assert names.count(name) == 1


def test_a_path_not_of_the_page_is_not_found(client: TestClient) -> None:
    """Nothing serves the directory as a whole."""
    for path in ("/index.html", "/page_static/page.js", "/logo.svg", "/brand/"):
        assert client.get(path).status_code == 404


# -- the policy of the content ------------------------------------------------


def test_the_page_has_its_policy_written_out(client: TestClient) -> None:
    assert client.get("/").headers["content-security-policy"] == POLICY


def test_no_host_of_an_agent_frames_nothing() -> None:
    assert policy("https://instance.test/", (), set()) == POLICY.replace(
        "frame-src https://pay.fake-agent.example https://qr.fake-agent.example",
        "frame-src 'none'",
    )


def test_the_page_is_framed_only_by_the_product_s_origin(client: TestClient) -> None:
    found = client.get("/").headers["content-security-policy"]
    directives = dict(part.split(" ", 1) for part in found.split("; "))
    assert directives["frame-ancestors"] == "https://instance.test"
    assert "*" not in found


def test_the_logo_has_its_own_policy(client: TestClient) -> None:
    response = client.get("/brand/logo.svg")
    assert response.headers["content-security-policy"] == LOGO_POLICY
    assert response.content == (BRAND_SET / "logo.svg").read_bytes()


def test_the_page_names_the_product_s_origin_and_the_agents_hosts(
    client: TestClient,
) -> None:
    body = client.get("/").text
    assert '<meta name="velpay-product-origin" content="https://instance.test">' in body
    assert (
        '<meta name="velpay-agent-hosts"'
        ' content="pay.fake-agent.example qr.fake-agent.example">'
    ) in body
    assert "__VELPAY_" not in body


# -- the texts, the skin, the logo -------------------------------------------


def texts(client: TestClient, query: str) -> dict[str, object]:
    found: dict[str, object] = client.get(f"/v1/page/texts{query}").json()
    return found


@pytest.mark.parametrize(
    ("query", "lang"),
    [
        ("?lang=uk", "uk"),
        ("?lang=uk-UA", "uk"),
        ("?lang=UK", "uk"),
        ("?lang=pt-BR", "pt-br"),
        ("?lang=pt", "en"),
        ("?lang=de", "en"),
        ("?lang=en", "en"),
        ("?lang=", "en"),
        ("", "en"),
        ("?lang=%3Cscript%3E", "en"),
        ("?lang=uk-" + "a" * 40, "en"),
    ],
)
def test_the_language_is_the_exact_tag_its_primary_subtag_or_the_neutral(
    client: TestClient, query: str, lang: str
) -> None:
    """Contract 8.2: ``pt`` with ``pt-br`` in the Brand is the neutral English
    -- never another language of the Brand."""
    found = texts(client, query)
    assert found["lang"] == lang
    expected = (
        NEUTRAL
        if lang == "en"
        else json.loads((BRAND_SET / "texts" / f"{lang}.json").read_text())
    )
    assert found["texts"] == expected
    assert found["logo"] is True


def test_the_skin_is_the_brand_s(client: TestClient) -> None:
    assert client.get("/brand/skin.css").text == SKIN_CSS


def test_no_brand_is_the_neutral_look(neutral: TestClient) -> None:
    """Twin LACK: no ``VELPAY_PAYMENTS_DIR`` -- neutral texts in every
    language, the neutral skin, no logo."""
    for query in ("?lang=uk", "?lang=pt-BR", ""):
        assert texts(neutral, query) == {"lang": "en", "texts": NEUTRAL, "logo": False}
    assert neutral.get("/brand/skin.css").text == NEUTRAL_SKIN_CSS
    assert neutral.get("/brand/logo.svg").status_code == 404
    assert neutral.get("/health").json()["details"]["brand"] == {
        "skin": False,
        "logo": False,
        "languages": [],
        "problems": 0,
    }


def test_a_brand_of_one_part_is_neutral_in_the_others(
    tmp_path: Path, migrated_db: str
) -> None:
    """Twin LACK: a Brand of texts alone -- its languages, the neutral skin,
    no logo."""
    payments = tmp_path / "payments"
    (payments / "texts").mkdir(parents=True)
    (payments / "texts" / "uk.json").write_bytes(
        (BRAND_SET / "texts" / "uk.json").read_bytes()
    )
    for each in client_for(brand_app(tmp_path / "set", migrated_db, str(payments))):
        assert texts(each, "?lang=uk")["logo"] is False
        assert texts(each, "?lang=uk")["lang"] == "uk"
        assert each.get("/brand/skin.css").text == NEUTRAL_SKIN_CSS
        assert each.get("/brand/logo.svg").status_code == 404


def test_a_brand_of_a_wrong_form_starts_with_its_problems_logged(
    tmp_path: Path, migrated_db: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Changed by DM-292 (it was: the start stops): the machine no longer
    stops a rollout for a Brand (DM-291), so the start takes what is of the
    form -- here nothing: the neutral skin -- and says every problem, each a
    line of its own; ``/health`` counts them."""
    payments = tmp_path / "payments"
    payments.mkdir()
    (payments / "planted.txt").write_text("x")
    (payments / "skin.json").write_text("{}")
    caplog.set_level(logging.WARNING)
    for each in client_for(brand_app(tmp_path / "set", migrated_db, str(payments))):
        assert each.get("/brand/skin.css").text == NEUTRAL_SKIN_CSS
        assert each.get("/health").json()["details"]["brand"] == {
            "skin": False,
            "logo": False,
            "languages": [],
            "problems": 2,
        }
    found = [
        r.ctx["problem"]  # type: ignore[attr-defined]
        for r in caplog.records
        if getattr(r, "event", None) == "brand.problem"
    ]
    assert found == [
        "planted.txt: not a part of payments/",
        "skin.json: keys are not the five: extra [], missing"
        " ['background', 'error', 'font', 'primary', 'text']",
    ]


def test_a_payments_dir_that_is_not_there_is_neutral(
    tmp_path: Path, migrated_db: str
) -> None:
    """Changed by DM-292 (it was: the start stops): a variable with no
    directory behind it -- the neutral look and one problem."""
    for each in client_for(
        brand_app(tmp_path / "set", migrated_db, str(tmp_path / "none"))
    ):
        assert texts(each, "?lang=uk") == {
            "lang": "en",
            "texts": NEUTRAL,
            "logo": False,
        }
        assert each.get("/health").json()["details"]["brand"]["problems"] == 1


# -- the files of the page ----------------------------------------------------


def test_the_files_are_the_page_s_own(client: TestClient) -> None:
    for path, name in (
        ("/page.css", "page.css"),
        ("/logic.js", "logic.js"),
        ("/page.js", "page.js"),
    ):
        assert client.get(path).content == (STATIC / name).read_bytes()


def test_the_page_loads_nothing_but_its_own() -> None:
    """No third party: every link and script of ``index.html`` is a path of
    the page; no inline script or style; the CSS loads no font, no image, no
    sheet; the modules import and call only the page's own paths."""
    index = (STATIC / "index.html").read_text()
    assert re.findall(r'(?:href|src)="([^"]*)"', index) == [
        "/page.css",
        "/brand/skin.css",
        "/page.js",
    ]
    assert re.findall(r"<script[^>]*>([^<]*)</script>", index) == [""]
    assert "<style" not in index
    assert " style=" not in index
    css = (STATIC / "page.css").read_text()
    for word in ("url(", "@import", "@font-face"):
        assert word not in css
    for name in ("logic.js", "page.js"):
        code = (STATIC / name).read_text()
        assert re.findall(r'from "([^"]*)"', code) == (
            ["/logic.js"] if name == "page.js" else []
        )
        assert "import(" not in code
        assert all(
            path.startswith("/v1/page/")
            for path in re.findall(r'(?:fetch|post)\(\s*[`"]([^`"]*)', code)
        )


def test_the_page_writes_text_never_html_and_hears_no_message() -> None:
    """Trusted Types are required and the page needs none: no sink of HTML or
    code; no listener of ``message`` -- a frame of the agent or a window
    tells the page nothing. Changed by DM-411: the document of an embedded form
    too -- what it stored, the agent's script would read."""
    for name in ("logic.js", "page.js", "embedded.js"):
        code = (STATIC / name).read_text()
        for sink in (
            "innerHTML",
            "outerHTML",
            "insertAdjacentHTML",
            "document.write",
            "eval(",
            "new Function",
            'setAttribute("on',
            ".style",
            "localStorage",
            "sessionStorage",
            "document.cookie",
            '"message"',
        ):
            assert sink not in code, f"{name}: {sink}"


@pytest.mark.parametrize(
    ("currency", "unit", "amount"),
    [("JPY", 0, 50_000), ("BHD", 3, 50_000), ("EUR", 2, 50_000)],
)
def test_the_invoice_names_the_decimals_of_its_currency(
    tmp_path: Path, migrated_db: str, currency: str, unit: int, amount: int
) -> None:
    """``minor_unit`` by ISO 4217 (``app.iso4217``), not a constant: the page
    shows an amount exactly."""
    app = make_app(tmp_path / "set", migrated_db, CHANNELS, currency=currency)
    for each in client_for(app):
        response = each.post(
            "/v1/page/invoice",
            json={"token": token(currency=currency, amount=amount)},
        )
        assert response.status_code == 200
        assert response.json()["invoice"]["minor_unit"] == unit
