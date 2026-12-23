"""The measurement page (DM-368, ``app.stand_page``) with an invented agent:
when it is on, what the root answers, its two policies, a form asked for,
the limit, the log, and the database it never touches.

The agent's own part is tested in its directory (tests/agents/). Every
expected value is written out.
"""

import asyncio
import json
import logging
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Annotated

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, StringConstraints
from starlette.types import ASGIApp

from app.agents.interface import HttpClient, Stand, StandFailedError, StandRequest
from app.agents.registry import discover_stand, find_stand
from app.configuration.loader import ConfigError, read_set
from app.main import create_app
from app.stand_page import StandState, source_of
from primer_report import JsonFormatter
from tests.agent_data import write_agent
from tests.conftest import (
    MARKER,
    TEST_ENV,
    client_for,
    make_settings,
    package_tariffs,
    query_scalar,
)
from tests.fakes import AGENTS, connection, profile, write_set
from tests.test_invoice_page import CHANNELS, NOW, NOW_S, token

KEY = f"{MARKER}-measurement"
C1 = {"key": f"{MARKER}-c1"}
ON = {"c1": C1, "stand-zzagent": {"key": KEY}}
OFF = {"c1": C1}

ENFORCED = (
    "default-src 'none'; script-src 'self' https://js.zz.example; style-src 'self';"
    " img-src 'self' https://*.zz.example; connect-src 'self' https://api.zz.example;"
    " frame-src https://js.zz.example;"
    " report-uri /v1/page/stand/report?run={run}&policy=enforced;"
    " frame-ancestors https://instance.test; form-action 'none'; base-uri 'none';"
    " require-trusted-types-for 'script'"
)
OWN = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self';"
    " connect-src 'self'; frame-src 'none';"
    " report-uri /v1/page/stand/report?run={run}&policy=own"
)
PATHS = (
    ("GET", "/v1/page/stand/stand.js"),
    ("GET", "/v1/page/stand/stand.css"),
    ("GET", "/v1/page/stand/mount.js"),
    ("POST", "/v1/page/stand/session"),
    ("POST", "/v1/page/stand/event"),
    ("POST", "/v1/page/stand/report"),
)


class Keys(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    key: Annotated[str, StringConstraints(pattern=r"^invented-")]


class Agent:
    """The invented agent: what it was asked, and what it does."""

    def __init__(self) -> None:
        self.asked: list[tuple[StandRequest, str]] = []
        self.raises: Exception | None = None
        self.hangs = False

    async def open(
        self, client: HttpClient, secrets: BaseModel, request: StandRequest
    ) -> Mapping[str, str]:
        assert isinstance(secrets, Keys)
        self.asked.append((request, secrets.key))
        if self.hangs:
            await asyncio.Event().wait()
        if self.raises is not None:
            raise self.raises
        return {"key": "for-the-browser", "session": "s-1"}


@pytest.fixture(autouse=True)
def release(monkeypatch: pytest.MonkeyPatch) -> None:
    """The formatter of ``written`` names the release and the commit."""
    monkeypatch.setenv("PRIMER_RELEASE", TEST_ENV["PRIMER_RELEASE"])
    monkeypatch.setenv("PRIMER_COMMIT", TEST_ENV["PRIMER_COMMIT"])


@pytest.fixture
def agent() -> Agent:
    return Agent()


def stand_of(agent: Agent) -> Stand:
    return Stand(
        name="zzagent",
        secrets=Keys,
        sources={
            "script-src": ("https://js.zz.example",),
            "frame-src": ("https://js.zz.example",),
            "connect-src": ("https://api.zz.example",),
            "img-src": ("https://*.zz.example",),
        },
        script=b"export async function mount() {}\n",
        variants=("stay", "leave"),
        countries=("", "AA"),
        open=agent.open,
    )


def app_of(
    root: Path,
    url: str,
    agent: Agent,
    secrets: Mapping[str, object] = ON,
    role: str = "test",
) -> ASGIApp:
    write_set(root, {"c1": connection()}, {"p1": profile(*CHANNELS)})
    settings = make_settings(
        {
            **TEST_ENV,
            "VELPAY_CONFIG_DIR": str(root),
            "VELPAY_CHANNEL_TARIFFS": package_tariffs(root),
            "VELPAY_CONNECTION_SECRETS": json.dumps(secrets),
            "VELPAY_SERVER_ROLE": role,
        }
    )
    return create_app(settings, url, AGENTS, clock=lambda: NOW, stand=stand_of(agent))


@pytest.fixture
def client(tmp_path: Path, migrated_db: str, agent: Agent) -> Iterator[TestClient]:
    yield from client_for(app_of(tmp_path / "set", migrated_db, agent))


def run_of(client: TestClient) -> str:
    found = re.search(r'name="stand-run" content="([A-Z2-9]{5})"', client.get("/").text)
    assert found is not None
    return found[1]


def ask(
    client: TestClient, code: str, changed: Mapping[str, object] | None = None
) -> tuple[int, object]:
    """A form asked for: the run ``code``, the first of the choices, then
    what ``changed`` puts in their place."""
    body: dict[str, object] = {"token": token(), "run": code}
    body |= {"variant": "stay", "country": ""}
    body = {**body, **(changed or {})}
    response = client.post("/v1/page/stand/session", json=body)
    return response.status_code, response.json()


def lines(caplog: pytest.LogCaptureFixture, event: str) -> list[object]:
    return [
        getattr(r, "ctx", None)
        for r in caplog.records
        if getattr(r, "event", "") == event
    ]


def written(caplog: pytest.LogCaptureFixture) -> str:
    formatter = JsonFormatter("velpay")
    return "\n".join(formatter.format(r) for r in caplog.records)


def state_of(client: TestClient) -> StandState:
    found = client.app.app.state.stand  # type: ignore[attr-defined]
    assert isinstance(found, StandState)
    return found


# -- when it is on ------------------------------------------------------------------


def test_the_root_is_the_measurement_with_both_policies(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    run = re.findall(r"[A-HJ-NP-Z2-9]{5}(?=[\"<])", response.text)
    assert len(run) == 2
    assert run[0] == run[1]
    assert "__STAND_" not in response.text
    assert 'name="stand-variants" content="stay,leave"' in response.text
    assert 'name="stand-countries" content=",AA"' in response.text
    headers = response.headers
    assert headers["content-security-policy"] == ENFORCED.format(run=run[0])
    assert headers["content-security-policy-report-only"] == OWN.format(run=run[0])
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["cache-control"] == "no-store"


def test_the_payment_page_stays_behind_the_measurement(
    client: TestClient, tmp_path: Path, migrated_db: str, agent: Agent
) -> None:
    """``/?usual`` is the payment page, byte for byte the one of a server
    with no measurement, its own policy too."""
    usual = client.get("/?usual")
    for plain in client_for(app_of(tmp_path / "off", migrated_db, agent, OFF)):
        assert plain.get("/").content == usual.content
        assert (
            plain.get("/").headers["content-security-policy"]
            == usual.headers["content-security-policy"]
        )
    assert "content-security-policy-report-only" not in usual.headers
    assert b'src="/page.js"' in usual.content


def test_its_files_have_their_types(client: TestClient) -> None:
    script = client.get("/v1/page/stand/stand.js")
    assert script.headers["content-type"] == "text/javascript; charset=utf-8"
    assert b'from "/v1/page/stand/mount.js"' in script.content
    style = client.get("/v1/page/stand/stand.css")
    assert style.headers["content-type"] == "text/css; charset=utf-8"
    mount = client.get("/v1/page/stand/mount.js")
    assert mount.headers["content-type"] == "text/javascript; charset=utf-8"
    assert mount.content == b"export async function mount() {}\n"


def test_its_entry_is_no_extra_key(client: TestClient) -> None:
    body = client.get("/health").json()
    assert body["details"]["secrets"] == {
        "unreadable": False,
        "extra": [],
        "missing": [],
        "malformed": [],
    }
    assert not body.get("warnings")


@pytest.mark.parametrize("role", ["prod", "preview", "TEST"])
def test_off_a_test_server_nothing_of_it_is_there(
    tmp_path: Path, migrated_db: str, agent: Agent, role: str
) -> None:
    """The root is the payment page, no route of the measurement exists, and
    its entry is an extra key, said as any other."""
    app = app_of(tmp_path / "set", migrated_db, agent, ON, role)
    for client in client_for(app):
        root = client.get("/")
        assert b'src="/page.js"' in root.content
        assert "content-security-policy-report-only" not in root.headers
        for method, path in PATHS:
            assert client.request(method, path).status_code == 404, path
        secrets = client.get("/health").json()["details"]["secrets"]
        assert secrets["extra"] == ["stand-zzagent"]
    assert agent.asked == []


def test_with_no_entry_nothing_of_it_is_there(
    tmp_path: Path, migrated_db: str, agent: Agent
) -> None:
    for client in client_for(app_of(tmp_path / "set", migrated_db, agent, OFF)):
        assert b'src="/page.js"' in client.get("/").content
        for method, path in PATHS:
            assert client.request(method, path).status_code == 404, path
        assert client.get("/health").json()["details"]["secrets"]["extra"] == []


@pytest.mark.parametrize(
    "entry", [{"key": "live-key-of-money"}, {}, "text", {"key": KEY, "more": "x"}]
)
def test_an_entry_of_a_wrong_form_turns_nothing_on(
    tmp_path: Path,
    migrated_db: str,
    agent: Agent,
    caplog: pytest.LogCaptureFixture,
    entry: object,
) -> None:
    app = app_of(tmp_path / "set", migrated_db, agent, {**OFF, "stand-zzagent": entry})
    for client in client_for(app):
        assert b'src="/page.js"' in client.get("/").content
        assert client.get("/v1/page/stand/stand.js").status_code == 404
        secrets = client.get("/health").json()["details"]["secrets"]
        assert secrets["malformed"] == ["stand-zzagent"]
        assert secrets["extra"] == []
    assert [
        r.levelname
        for r in caplog.records
        if getattr(r, "event", "") == "secrets.malformed"
    ] == ["ERROR"]
    assert "live-key-of-money" not in written(caplog)


# -- a form asked for ---------------------------------------------------------------


def test_a_form_is_asked_of_the_agent_once(
    client: TestClient, agent: Agent, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    run = run_of(client)
    assert ask(client, run, {"variant": "leave", "country": "AA"}) == (
        200,
        {"page": {"key": "for-the-browser", "session": "s-1"}},
    )
    assert agent.asked == [
        (
            StandRequest(run, "leave", "AA", "https://pay.instance.test/?returned"),
            KEY,
        )
    ]
    assert lines(caplog, "stand.session") == [
        {"run": run, "variant": "leave", "country": "AA", "outcome": "opened"}
    ]
    for secret in (KEY, "for-the-browser", "s-1", token()):
        assert secret not in written(caplog)


@pytest.mark.parametrize(
    ("changed", "code"),
    [
        ({"token": "x.y"}, "bad_signature"),
        ({"token": token(iat=NOW_S - 100, exp=NOW_S - 1)}, "expired"),
        ({"token": None}, "bad_signature"),
        ({"run": "AAAAA0"}, "stand_form"),
        ({"run": 5}, "stand_form"),
        ({"variant": "other"}, "stand_form"),
        ({"variant": ["stay"]}, "stand_form"),
        ({"country": "BB"}, "stand_form"),
        ({"country": None}, "stand_form"),
        ({"more": 1}, "stand_form"),
    ],
)
def test_a_refusal_never_reaches_the_agent(
    client: TestClient, agent: Agent, changed: dict[str, object], code: str
) -> None:
    assert ask(client, run_of(client), changed) == (422, {"code": code})
    assert agent.asked == []


@pytest.mark.parametrize("body", [b"", b"[]", b'{"token": 1, "token": 2}', b"\xff"])
def test_a_body_not_of_the_form_is_refused(
    client: TestClient, agent: Agent, body: bytes
) -> None:
    for path in ("session", "event", "report"):
        response = client.post(f"/v1/page/stand/{path}", content=body)
        assert (response.status_code, response.json()) == (422, {"code": "stand_form"})
    assert agent.asked == []


def test_ten_calls_of_the_agent_a_minute(client: TestClient, agent: Agent) -> None:
    """The eleventh is refused with the agent not called; sixty seconds after
    the first one more is made, and one only."""
    at = [1000.0]
    state_of(client).clock = lambda: at[0]
    run = run_of(client)
    for number in range(10):
        at[0] = 1000.0 + number
        assert ask(client, run)[0] == 200
    assert ask(client, run) == (422, {"code": "stand_limit"})
    at[0] = 1059.9
    assert ask(client, run) == (422, {"code": "stand_limit"})
    assert len(agent.asked) == 10
    at[0] = 1060.0
    assert ask(client, run)[0] == 200
    assert ask(client, run) == (422, {"code": "stand_limit"})
    assert len(agent.asked) == 11


def test_a_token_not_signed_takes_no_place_of_the_limit(
    client: TestClient, agent: Agent
) -> None:
    run = run_of(client)
    for _ in range(12):
        assert ask(client, run, {"token": "x.y"})[0] == 422
    assert ask(client, run)[0] == 200


def test_the_agent_s_refusal_is_its_code_alone(
    client: TestClient, agent: Agent, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    run = run_of(client)
    agent.raises = StandFailedError(400, "parameter_unknown", "a[b]")
    assert ask(client, run) == (422, {"code": "stand_failed"})
    agent.raises = StandFailedError(None, "Text of a person <a@b.c>", "x y")
    assert ask(client, run) == (422, {"code": "stand_failed"})
    assert lines(caplog, "stand.session") == [
        {
            "run": run,
            "variant": "stay",
            "country": "",
            "outcome": "refused",
            "http_status": 400,
            "code": "parameter_unknown",
            "param": "a[b]",
        },
        {
            "run": run,
            "variant": "stay",
            "country": "",
            "outcome": "refused",
            "http_status": None,
            "code": "other",
            "param": "other",
        },
    ]


def test_an_agent_that_breaks_or_hangs_is_a_refusal(
    client: TestClient, agent: Agent, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    run = run_of(client)
    agent.raises = httpx.ConnectError(f"no route, the key {KEY}")
    assert ask(client, run) == (422, {"code": "stand_failed"})
    agent.hangs = True
    state_of(client).timeout_s = 0.05
    assert ask(client, run) == (422, {"code": "stand_failed"})
    found = lines(caplog, "stand.session")
    assert [line["error_class"] for line in found if isinstance(line, dict)] == [
        "ConnectError",
        "TimeoutError",
    ]
    assert KEY not in written(caplog)


def test_the_call_of_the_agent_has_ten_seconds(client: TestClient) -> None:
    assert state_of(client).timeout_s == 10.0


# -- the log ------------------------------------------------------------------------

SEEN = {
    "event": "mounted",
    "width": 320,
    "height": 568,
    "depth": 2,
    "payment": None,
    "isolated": False,
}


def test_an_event_of_the_page_is_a_line(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    run = run_of(client)
    response = client.post("/v1/page/stand/event", json={"run": run, **SEEN})
    assert (response.status_code, response.content) == (204, b"")
    assert lines(caplog, "stand.event") == [{"run": run, **SEEN}]


@pytest.mark.parametrize(
    "changed",
    [
        {"event": "a text of anyone"},
        {"event": ["mounted"]},
        {"width": -1},
        {"width": 1.5},
        {"height": 100_001},
        {"depth": True},
        {"payment": "yes"},
        {"isolated": None},
        {"more": 1},
        {"run": None},
    ],
)
def test_an_event_of_another_form_is_no_line(
    client: TestClient, caplog: pytest.LogCaptureFixture, changed: dict[str, object]
) -> None:
    caplog.set_level(logging.INFO)
    body = {"run": run_of(client), **SEEN, **changed}
    assert client.post("/v1/page/stand/event", json=body).status_code == 422
    assert lines(caplog, "stand.event") == []


def report(client: TestClient, run: str, blocked: object, policy: str = "own") -> int:
    body = {
        "csp-report": {
            "document-uri": "https://pay.instance.test/",
            "effective-directive": "script-src-elem",
            "blocked-uri": blocked,
        }
    }
    response = client.post(
        f"/v1/page/stand/report?run={run}&policy={policy}",
        content=json.dumps(body),
        headers={"Content-Type": "application/csp-report"},
    )
    return int(response.status_code)


def test_a_report_is_its_directive_and_origin_once(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    run = run_of(client)
    address = "https://js.zz.example/v1/a.js?person=someone#x"
    for _ in range(3):
        assert report(client, run, address) == 204
    assert report(client, run, address, "enforced") == 204
    line = {
        "run": run,
        "directive": "script-src-elem",
        "source": "https://js.zz.example",
    }
    assert lines(caplog, "stand.report") == [
        {**line, "policy": "own"},
        {**line, "policy": "enforced"},
    ]
    assert "someone" not in written(caplog)
    assert "a.js" not in written(caplog)


def test_a_report_of_no_policy_of_the_page_is_refused(client: TestClient) -> None:
    run = run_of(client)
    assert report(client, run, "inline", "other") == 422
    response = client.post(
        f"/v1/page/stand/report?run={run}&policy=own",
        json={"csp-report": {"effective-directive": "Some <text>"}},
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("blocked", "source"),
    [
        ("https://a.example/p?q=1#f", "https://a.example"),
        ("https://user:word@a.example:8443/p", "https://a.example"),
        ("wss://a.example/s", "wss://a.example"),
        ("https://pay.instance.test/page.js", "self"),
        ("inline", "inline"),
        ("trusted-types-sink", "trusted-types-sink"),
        ("data", "data"),
        ("data:text/html,someone", "data"),
        ("blob:https://a.example/1", "blob"),
        ("https://[broken", "other"),
        ("someone@a.example", "other"),
        ("about", "other"),
        (None, "other"),
    ],
)
def test_the_source_of_a_report(blocked: object, source: str) -> None:
    assert source_of(blocked, "https://pay.instance.test/") == source


def test_a_run_not_given_out_has_no_line(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """The pair of the lines above: the same requests of a code this process
    never gave."""
    caplog.set_level(logging.INFO)
    given = client.post("/v1/page/stand/event", json={"run": "someone", **SEEN})
    assert given.status_code == 204
    assert report(client, "someone", "inline") == 204
    assert lines(caplog, "stand.event") == lines(caplog, "stand.report") == []


def test_a_run_has_a_hundred_lines(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    run, other = run_of(client), run_of(client)
    for number in range(120):
        report(client, run, f"https://h{number}.example/")
    assert len(lines(caplog, "stand.report")) == 100
    assert len(state_of(client).runs[run].reports) == 100
    body = {"run": run, **SEEN}
    assert client.post("/v1/page/stand/event", json=body).status_code == 204
    assert lines(caplog, "stand.event") == []
    report(client, other, "inline")
    assert len(lines(caplog, "stand.report")) == 101


def test_the_oldest_run_is_forgotten(client: TestClient) -> None:
    first = run_of(client)
    for _ in range(255):
        client.get("/")
    assert ask(client, first)[0] == 200
    client.get("/")
    assert ask(client, first) == (422, {"code": "stand_form"})


# -- the database -------------------------------------------------------------------


def counted(url: str) -> list[object]:
    return [
        query_scalar(url, statement)
        for statement in (
            "SELECT count(*) FROM invoices",
            "SELECT count(*) FROM payments",
            "SELECT count(*) FROM facts WHERE key IS NOT NULL",
        )
    ]


def test_a_measurement_writes_nothing_and_an_invoice_does(
    client: TestClient, migrated_db: str
) -> None:
    run = run_of(client)
    assert ask(client, run)[0] == 200
    client.post("/v1/page/stand/event", json={"run": run, **SEEN})
    report(client, run, "inline")
    assert counted(migrated_db) == [0, 0, 0]
    response = client.post("/v1/page/invoice", json={"token": token()})
    assert response.status_code == 200
    assert counted(migrated_db) == [1, 0, 0]


# -- the registry -------------------------------------------------------------------

DECLARED = """
from pydantic import BaseModel
from app.agents.interface import Stand

class K(BaseModel):
    pass

async def opened(client, secrets, request):
    return {{}}

S = ({source!r},)
STAND = Stand(
    name={name!r}, secrets=K,
    sources={{"script-src": S, "frame-src": S, "connect-src": S, "img-src": S}},
    script=b"", variants=("v",), countries=("",), open=opened,
)
"""
GOOD = "https://js.zz.example"


def package(
    root: Path, name: str, bodies: Mapping[str, str], words: str | None = "zzword\n"
) -> list[str]:
    for each, body in bodies.items():
        folder = root / name / each
        folder.mkdir(parents=True)
        (folder / "__init__.py").write_text(body, encoding="utf-8")
        if words is not None:
            (folder / "words.txt").write_text(words, encoding="utf-8")
    (root / name / "__init__.py").write_text("", encoding="utf-8")
    return [str(root / name)]


def test_this_build_measures_one_agent_that_is_no_type(tmp_path: Path) -> None:
    """Changed by DM-371: the types of agents are the package's; one under the
    name of the measurement is refused, and the same under another is taken."""
    stand = discover_stand()
    assert stand is not None
    write_agent(write_set(tmp_path / "other"))
    assert list(read_set(tmp_path / "other", {}).agents) == ["zzpay"]
    write_agent(write_set(tmp_path / "same"), name=stand.name)
    with pytest.raises(ConfigError) as refused:
        read_set(tmp_path / "same", {})
    assert refused.value.problems == [
        f"agents/{stand.name}.yaml: the name of a measurement of this build"
    ]


def test_a_measurement_is_found_by_walking_the_packages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    paths = package(
        tmp_path, "zzstand_a", {"zzone": DECLARED.format(name="zzone", source=GOOD)}
    )
    found = find_stand(paths, "zzstand_a")
    assert found is not None
    assert found.name == "zzone"


@pytest.mark.parametrize(
    ("number", "names", "source", "more", "words", "problem"),
    [
        (1, ["zzone"], "https://a.example/p", "", "w\n", "are not https"),
        (2, ["zzone"], "http://a.example", "", "w\n", "are not https"),
        (3, ["zzone"], "*", "", "w\n", "are not https"),
        (4, ["zzone"], "https://*", "", "w\n", "are not https"),
        (9, ["zzone"], "https://*.com", "", "w\n", "are not https"),
        (10, ["zzone"], "https://10.0.0.1", "", "w\n", "are not https"),
        (5, ["zzone"], GOOD, "\nSTAND = 1\n", "w\n", "is not a Stand"),
        (7, ["zzone"], GOOD, "", None, "no words.txt"),
        (8, ["zzone", "zztwo"], GOOD, "", "w\n", "more than one STAND"),
    ],
)
def test_a_measurement_half_declared_stops_the_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    number: int,
    names: list[str],
    source: str,
    more: str,
    words: str | None,
    problem: str,
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    name = f"zzstand_bad_{number}"
    bodies = {each: DECLARED.format(name=each, source=source) + more for each in names}
    paths = package(tmp_path, name, bodies, words)
    with pytest.raises(RuntimeError, match=problem):
        find_stand(paths, name)


def test_a_measurement_of_another_name_stops_the_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    paths = package(
        tmp_path, "zzstand_name", {"zzone": DECLARED.format(name="other", source=GOOD)}
    )
    with pytest.raises(RuntimeError, match="is not a Stand of its name"):
        find_stand(paths, "zzstand_name")
