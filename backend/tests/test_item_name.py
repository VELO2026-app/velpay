"""The name of the item at the agent is the Brand's (DM-262, TZ 13.12).

``PaymentRequest.item_name`` -- a field of the core's interface added by
DM-262 -- is the Brand's text ``item_name`` in the invoice's language,
chosen as the page's texts are (contract 8.2): the exact tag, its primary
subtag, the neutral English. The Brand of the tests (tests/fixtures/payments)
has ``uk`` and ``pt-br``, each text prefixed by its tag.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import client_for
from tests.fakes import script
from tests.test_invoice_page import CHANNELS, make_app, token
from tests.test_payment_page import ACTION, pay


@pytest.fixture
def client(tmp_path: Path, migrated_db: str) -> Iterator[TestClient]:
    yield from client_for(make_app(tmp_path / "set", migrated_db, CHANNELS))


@pytest.mark.parametrize(
    ("lang", "item_name"),
    [
        ("uk", "[uk] Balance top-up"),
        ("uk-UA", "[uk] Balance top-up"),
        ("pt-BR", "[pt-br] Balance top-up"),
        ("pt", "Balance top-up"),
        ("en", "Balance top-up"),
    ],
)
def test_the_agent_gets_the_brand_s_item_name_in_the_invoice_s_language(
    client: TestClient, lang: str, item_name: str
) -> None:
    script("c1").expect("create_payment", returns=ACTION)
    code, _ = pay(client, token(lang=lang))
    assert code == 200
    ((call, request),) = script("c1").taken
    assert call == "create_payment"
    assert request.item_name == item_name  # type: ignore[attr-defined]
    assert request.lang == lang  # type: ignore[attr-defined]
