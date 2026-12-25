"""``Settings``: every variable required but ``VELPAY_PAYMENTS_DIR``, each
refused by its form, no value in the text of a refusal; and the tests'
settings never come from the environment (tests/conftest.py).

Changed by DM-261: ``VELPAY_PAYMENTS_DIR`` -- the variable of
``accepts.texts`` the machine gives only with the package -- may be absent;
given, it is refused by its form like any other.

Changed by DM-263: ``VELPAY_SERVER_ROLE`` -- ``server.role`` of the passport,
the role the stand's command runs on -- is one more required variable;
``VARIABLES``, ``GARBAGE`` and the garbage test name it.

Changed by DM-404: ``VELPAY_FRAME_ANCESTORS`` -- the extra origins the page may
be framed in -- is one more variable, no value of which stops the start."""

import pytest
from pydantic import ValidationError

from app.config import Settings
from tests.conftest import COMMIT, MARKER, RELEASE, TEST_ENV, make_settings

# Every variable Settings reads, written out: a field added to Settings and not
# here fails test_the_tests_give_every_variable.
VARIABLES = {
    "PRIMER_RELEASE",
    "PRIMER_COMMIT",
    "VELPAY_INVOICE_KEY",
    "VELPAY_API_KEY",
    "VELPAY_PUBLIC_URL",
    "VELPAY_PRODUCT_ORIGIN",
    "VELPAY_CONNECTION_SECRETS",
    "VELPAY_PROFILE",
    "VELPAY_CHANNEL_TARIFFS",
    "VELPAY_FRAME_ANCESTORS",
    "VELPAY_SERVER_ROLE",
    "VELPAY_CONFIG_DIR",
    "VELPAY_PAYMENTS_DIR",
}

# The one variable that may not come (ci/check_config.py OPTIONAL).
OPTIONAL = {"VELPAY_PAYMENTS_DIR"}
REQUIRED = VARIABLES - OPTIONAL
# The variables no value of which stops the start: absent, empty or of a
# wrong form, the secrets of the connections (DM-327) and the tariffs of the
# channels (DM-330) are "not readable" -- judged by the start
# (app.connection_secrets, app.channel_tariffs), never refused here; and the
# extra origins the page may be framed in (DM-404, app.frame_ancestors).
NEVER_REFUSED = {
    "VELPAY_CONNECTION_SECRETS",
    "VELPAY_CHANNEL_TARIFFS",
    "VELPAY_FRAME_ANCESTORS",
}

# Garbage of a wrong form for every variable: read from the environment, each
# one is refused.
GARBAGE = {
    "PRIMER_RELEASE": "",
    "PRIMER_COMMIT": "",
    "VELPAY_INVOICE_KEY": "short",
    "VELPAY_API_KEY": "short",
    "VELPAY_PUBLIC_URL": "ftp://garbage",
    "VELPAY_PRODUCT_ORIGIN": "garbage",
    "VELPAY_CONNECTION_SECRETS": "[not, json",
    "VELPAY_PROFILE": "GARBAGE!",
    "VELPAY_CHANNEL_TARIFFS": "[not, json",
    "VELPAY_FRAME_ANCESTORS": "[not, json",
    "VELPAY_SERVER_ROLE": "",
    "VELPAY_CONFIG_DIR": "relative/garbage",
    "VELPAY_PAYMENTS_DIR": "relative/garbage",
}


@pytest.fixture
def no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """None of the variables in the environment: a missing value is missing."""
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)


def _refused(values: dict[str, str]) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        make_settings(values)
    return caught.value


def _names(error: ValidationError) -> set[str]:
    return {str(item["loc"][0]) for item in error.errors()}


def test_the_tests_give_every_variable() -> None:
    """The settings of the tests name every field of ``Settings``: none is
    left to the environment (the machine gives the test container
    ``DATABASE_URL`` alone)."""
    aliases = {str(field.validation_alias) for field in Settings.model_fields.values()}
    assert aliases == VARIABLES
    assert set(TEST_ENV) == VARIABLES


def test_the_tests_settings_ignore_garbage_in_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The dispatcher's pair to the conftest: with garbage in every variable of
    the environment the tests' settings are still exactly ``TEST_ENV`` -- and
    the garbage is real: ``Settings()`` reading that environment refuses.
    Changed by DM-327: every variable but the secrets of the connections,
    whose garbage the start takes as "not readable"."""
    for name, value in GARBAGE.items():
        monkeypatch.setenv(name, value)
    given = make_settings(TEST_ENV)
    assert given.release == RELEASE
    assert given.commit == COMMIT
    assert given.invoice_key.get_secret_value() == TEST_ENV["VELPAY_INVOICE_KEY"]
    assert given.api_key.get_secret_value() == TEST_ENV["VELPAY_API_KEY"]
    assert given.public_url == "https://pay.instance.test/"
    assert given.product_origin == "https://instance.test/"
    secrets = TEST_ENV["VELPAY_CONNECTION_SECRETS"]
    assert given.connection_secrets.get_secret_value() == secrets
    assert given.profile == "p1"
    assert given.server_role == "test"
    assert given.payments_dir == TEST_ENV["VELPAY_PAYMENTS_DIR"]
    with pytest.raises(ValidationError) as caught:
        Settings()
    assert _names(caught.value) == VARIABLES - NEVER_REFUSED


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize("name", sorted(REQUIRED - NEVER_REFUSED))
def test_a_missing_variable_stops_the_start_with_its_name(name: str) -> None:
    """Twin LACK: absent -- refused, named. Changed by DM-327: the secrets of
    the connections aside (``test_no_secrets_variable_is_the_empty_text``)."""
    values = {k: v for k, v in TEST_ENV.items() if k != name}
    assert _names(_refused(values)) == {name}


@pytest.mark.usefixtures("no_env")
def test_no_brand_is_no_variable_and_starts() -> None:
    """Twin LACK of the optional one: the passport gives no package of texts,
    the machine gives no variable -- the start goes on, with no Brand."""
    values = {k: v for k, v in TEST_ENV.items() if k != "VELPAY_PAYMENTS_DIR"}
    assert make_settings(values).payments_dir is None


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize("value", ["relative/payments", "payments", "./payments"])
def test_the_payments_dir_is_an_absolute_path(value: str) -> None:
    values = {**TEST_ENV, "VELPAY_PAYMENTS_DIR": value}
    assert _names(_refused(values)) == {"VELPAY_PAYMENTS_DIR"}


@pytest.mark.usefixtures("no_env")
def test_no_secrets_variable_is_the_empty_text() -> None:
    """DM-327: no ``VELPAY_CONNECTION_SECRETS`` at all is not a refusal --
    the start reads it as the empty text, "not readable" (the field stays
    declared, with no default: ``ci/check_config.py``)."""
    values = {k: v for k, v in TEST_ENV.items() if k != "VELPAY_CONNECTION_SECRETS"}
    assert make_settings(values).connection_secrets.get_secret_value() == ""
    field = Settings.model_fields["connection_secrets"]
    assert field.is_required()


@pytest.mark.usefixtures("no_env")
def test_no_tariffs_variable_is_the_empty_text() -> None:
    """DM-330: no ``VELPAY_CHANNEL_TARIFFS`` at all is not a refusal -- the
    start reads it as the empty text, "not readable"; the pair: given, it is
    taken as it is, and the field has no default."""
    values = {k: v for k, v in TEST_ENV.items() if k != "VELPAY_CHANNEL_TARIFFS"}
    assert make_settings(values).channel_tariffs == ""
    given = {**TEST_ENV, "VELPAY_CHANNEL_TARIFFS": '{"card": "x"}'}
    assert make_settings(given).channel_tariffs == '{"card": "x"}'
    assert Settings.model_fields["channel_tariffs"].is_required()


@pytest.mark.usefixtures("no_env")
def test_no_frame_ancestors_variable_is_the_empty_text() -> None:
    """DM-404: none at all is the empty text, "no extra origin"; the pair:
    given, it is taken as it is, and the field has no default."""
    values = {k: v for k, v in TEST_ENV.items() if k != "VELPAY_FRAME_ANCESTORS"}
    assert make_settings(values).frame_ancestors == ""
    given = {**TEST_ENV, "VELPAY_FRAME_ANCESTORS": '["x"]'}
    assert make_settings(given).frame_ancestors == '["x"]'
    assert Settings.model_fields["frame_ancestors"].is_required()


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize("name", sorted(VARIABLES - NEVER_REFUSED))
def test_an_empty_variable_stops_the_start_with_its_name(name: str) -> None:
    """Twin EMPTY: present and empty -- refused, named. Changed by DM-327:
    the secrets of the connections aside, kept as they are."""
    assert _names(_refused({**TEST_ENV, name: ""})) == {name}


@pytest.mark.usefixtures("no_env")
def test_every_bad_variable_is_named_at_once() -> None:
    """Several at once: one refusal names them all. Changed by DM-327: all
    but the secrets of the connections."""
    error = _refused({**TEST_ENV, **GARBAGE})
    assert _names(error) == VARIABLES - NEVER_REFUSED


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize("name", ["VELPAY_INVOICE_KEY", "VELPAY_API_KEY"])
def test_a_key_shorter_than_32_is_refused(name: str) -> None:
    assert _names(_refused({**TEST_ENV, name: "k" * 31})) == {name}
    assert make_settings({**TEST_ENV, name: "k" * 32})


URL_FORMS = [
    ("http://pay.instance.test/", False),
    ("https://pay.instance.test", False),
    ("https:///", False),
    ("https://user:pw@pay.instance.test/", False),
    ("https://pay.instance.test/?a=1", False),
    ("https://pay.instance.test/?", False),
    ("https://pay.instance.test/#x", False),
    ("https://pay.instance.test/#", False),
    ("pay.instance.test/", False),
    ("https://pay.instance.test/", True),
    ("https://pay.instance.test:8443/", True),
]


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize(("value", "accepted"), URL_FORMS)
def test_the_public_url_is_an_https_root(value: str, accepted: bool) -> None:
    """The seam from the product: ``https://<domain pay>/`` (contract 1.2)."""
    values = {**TEST_ENV, "VELPAY_PUBLIC_URL": value}
    if accepted:
        assert make_settings(values).public_url == value
    else:
        assert _names(_refused(values)) == {"VELPAY_PUBLIC_URL"}


@pytest.mark.usefixtures("no_env")
def test_the_public_url_may_have_a_path_ending_with_a_slash() -> None:
    """The rules of the form ask for a trailing ``/``, not for the root."""
    values = {**TEST_ENV, "VELPAY_PUBLIC_URL": "https://instance.test/pay/"}
    assert make_settings(values).public_url == "https://instance.test/pay/"


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize(("value", "accepted"), URL_FORMS)
def test_the_product_origin_has_the_form_of_the_public_url(
    value: str, accepted: bool
) -> None:
    values = {**TEST_ENV, "VELPAY_PRODUCT_ORIGIN": value}
    if accepted:
        assert make_settings(values).product_origin == value
    else:
        assert _names(_refused(values)) == {"VELPAY_PRODUCT_ORIGIN"}


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize(
    "value", ["https://instance.test/app/", "https://instance.test//"]
)
def test_the_product_origin_is_an_origin_its_path_is_slash(value: str) -> None:
    """An origin has no path (contract 3.4, 3.5): only ``/``."""
    values = {**TEST_ENV, "VELPAY_PRODUCT_ORIGIN": value}
    assert _names(_refused(values)) == {"VELPAY_PRODUCT_ORIGIN"}


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize(
    "value",
    [
        "",
        "[not, json",
        "[]",
        '"a string"',
        "42",
        "null",
        '{"conn-1": "a string"}',
        '{"conn-1": {"secret": "x"}, "conn-2": []}',
    ],
)
def test_connection_secrets_of_any_form_are_kept_for_the_start(value: str) -> None:
    """Changed by DM-327 (was: refused unless a JSON object of objects): a
    fault of one connection never takes the instance down (TZ 10.4) --
    the text is kept as it came and judged by the start, connection by
    connection (tests/test_connection_secrets.py)."""
    values = {**TEST_ENV, "VELPAY_CONNECTION_SECRETS": value}
    assert make_settings(values).connection_secrets.get_secret_value() == value


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize(
    "value", ["{}", '{"conn-1": {}}', '{"a": {"k": 1}, "b": {"k": "v"}}']
)
def test_connection_secrets_of_any_number_of_connections_are_taken(value: str) -> None:
    """Zero connections is a form too: the number changes in the passport,
    not in ``primer.yaml`` (TZ 10.4); the inner form is each adapter's."""
    values = {**TEST_ENV, "VELPAY_CONNECTION_SECRETS": value}
    assert make_settings(values).connection_secrets.get_secret_value() == value


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize(
    ("value", "accepted"),
    [
        ("p1", True),
        ("a", True),
        ("abcd", True),
        ("a-b_c9", True),
        ("a" * 63, True),
        ("a" * 64, False),
        ("P1", False),
        ("-a", False),
        ("_a", False),
        ("a b", False),
        ("a.b", False),
        ("a\n", False),
    ],
)
def test_the_profile_label_is_opaque_and_plain(value: str, accepted: bool) -> None:
    values = {**TEST_ENV, "VELPAY_PROFILE": value}
    if accepted:
        assert make_settings(values).profile == value
    else:
        assert _names(_refused(values)) == {"VELPAY_PROFILE"}


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("VELPAY_INVOICE_KEY", f"{MARKER}-short"),
        ("VELPAY_API_KEY", f"{MARKER}-short"),
    ],
)
def test_a_refusal_never_carries_the_value(name: str, value: str) -> None:
    """par0 10 and 15, the secrets fence: the text of the refusal -- what the
    start prints -- names the variable and carries nothing of its value."""
    error = _refused({**TEST_ENV, name: value})
    assert _names(error) == {name}
    assert name in str(error)
    assert MARKER not in str(error)


@pytest.mark.usefixtures("no_env")
@pytest.mark.parametrize(
    "secrets",
    [f'{{"conn-1": "{MARKER}"}}', f"{MARKER} not json", f'["{MARKER}"]'],
)
def test_a_refusal_carries_nothing_of_the_connection_secrets(secrets: str) -> None:
    """Changed by DM-327 (the secrets of the connections are refused no
    more): with them of a wrong form and another variable refused, the text
    of the refusal carries nothing of them either."""
    error = _refused(
        {**TEST_ENV, "VELPAY_CONNECTION_SECRETS": secrets, "VELPAY_PROFILE": "BAD!"}
    )
    assert _names(error) == {"VELPAY_PROFILE"}
    assert MARKER not in str(error)


def test_secrets_are_hidden_in_the_settings_repr() -> None:
    """A logged ``Settings`` shows no key and no connection secret."""
    given = make_settings(TEST_ENV)
    assert MARKER not in repr(given)
    assert MARKER not in str(given)
