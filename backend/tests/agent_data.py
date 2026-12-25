"""An agent given by data that no agent is (DM-371): ``zzpay``, made of the
variants of the bricks the first agent does not use -- whole minor units, a
currency in lower case, nested fields, "not found" by the HTTP status, an
empty reply -- so that the form of the package is held by tests before an
agent needs them. Its words are of nobody.

``agent_document`` and ``samples_document`` are files of the package as YAML
gives them; ``signed`` signs a body by the rule of the document, written
apart from the bricks."""

import copy
import hashlib
import hmac
import json
from pathlib import Path
from typing import Final

import yaml

KEY: Final = "zz-invented-key"
ORDER: Final = "00000000-0000-4000-8000-0000000000aa"
SIGNED: Final = (
    "shop",
    "data.ref",
    "data.sum",
    "data.cur",
    "data.state",
    "data.step.state",
)

_AGENT: Final[dict[str, object]] = {
    "words": ["zzpay", "zzterm"],
    "params": {"shop": "text"},
    "secrets": ["zzkey"],
    "external_hosts": ["pay.zz.example"],
    "person_fields": ["zzmail"],
    "dropped_fields": ["zztoken"],
    "timeouts": {},
    "lifetime": {"min_s": None, "max_s": None},
    "methods": {"m-card": "zzcard"},
    "languages": {"default": "en", "tags": {"uk": "ua"}},
    "amount": {"kind": "minor", "currency": "lower"},
    "signature": {"kind": "hmac", "hash": "md5", "separator": "|", "key": "zzkey"},
    "create": {
        "url": "https://api.zz.example/orders",
        "kind": "json",
        "fields": {
            "shop": {"kind": "param", "name": "shop"},
            "ref": {"kind": "reference"},
            "sum": {"kind": "payment", "field": "amount"},
            "cur": {"kind": "payment", "field": "currency"},
            "way": {"kind": "payment", "field": "method"},
            "at": {"kind": "time"},
            "sign": {"kind": "signature", "of": ["ref", "sum", "cur", "at"]},
        },
        "page": "links.page",
        "refused": [{"http": 200, "when": {"fault.code": "17"}}],
    },
    "readings": {
        "event": {
            "signature": {"kind": "field", "path": "sign", "of": list(SIGNED)},
            "expects": [{"path": "shop", "param": "shop"}],
            "reference": "data.ref",
            "amount": "data.sum",
            "currency": "data.cur",
            "columns": {"state": "data.state", "step": "data.step.state"},
            "log": {"status": "state", "reason": "step"},
        }
    },
    "callback": {"read": "event", "reply": {"kind": "empty"}},
    "status": {
        "url": "https://api.zz.example/ask",
        "kind": "form",
        "fields": {
            "ref": {"kind": "reference"},
            "sign": {"kind": "signature", "of": ["ref"]},
        },
        "read": "event",
        "not_found": {"kind": "http", "status": 404},
    },
    "outcomes": {
        "columns": ["state", "step"],
        "rows": [
            {"when": {"state": "done", "step": "paid"}, "then": "approved"},
            {"when": {"state": "done", "step": "wait"}, "then": "pending"},
            {"when": {"state": "open"}, "then": "pending"},
            {"when": {"state": "gone"}, "then": "expired"},
            {"when": {"state": "other"}, "then": "not_ours"},
        ],
    },
}


def agent_document() -> dict[str, object]:
    """The file of ``zzpay``, a copy of its own for the caller to change."""
    return copy.deepcopy(_AGENT)


def signed(
    ref: str = ORDER,
    amount: object = 50750,
    currency: str = "eur",
    state: str = "done",
    step: str = "paid",
    shop: str = "s-1",
) -> bytes:
    """A body of ``zzpay`` signed: HMAC_MD5 of its fields joined by ``|``."""
    parts = "|".join([shop, ref, str(amount), currency, state, step])
    sign = hmac.new(KEY.encode(), parts.encode(), hashlib.md5).hexdigest()
    data = {"ref": ref, "sum": amount, "cur": currency, "state": state}
    body = {"shop": shop, "data": {**data, "step": {"state": step}}, "sign": sign}
    return json.dumps(body).encode()


def sample(verdict: str = "approved", **body: object) -> dict[str, object]:
    """A sample of a callback of ``zzpay``: its money, unless a verdict has
    none."""
    money = verdict in ("approved", "pending", "expired")
    return {
        "call": "callback",
        "source": "documented",
        "origin": "tests",
        "order": ORDER,
        "body": signed(**body).decode(),  # type: ignore[arg-type]
        "verdict": verdict,
        "amount": 50750 if money else None,
        "currency": "EUR" if money else None,
    }


def created_sample(
    verdict: str = "refused", http: int = 200, body: str = '{"fault":{"code":17}}'
) -> dict[str, object]:
    """A sample of an answer to a creation of ``zzpay`` (DM-392)."""
    return {
        "call": "create",
        "source": "documented",
        "origin": "tests",
        "http_status": http,
        "body": body,
        "verdict": verdict,
    }


def samples_document(*samples: dict[str, object]) -> dict[str, object]:
    """The samples given, or the least the document asks for; the refusal of an
    order is always shown."""
    return {
        "params": {"shop": "s-1", "pages": {"m-card": "frame"}},
        "secrets": {"zzkey": KEY},
        "samples": [*(list(samples) or [sample()]), created_sample()],
    }


def write_agent(
    root: Path,
    agent: object = None,
    samples: object = None,
    name: str = "zzpay",
) -> Path:
    """The type of ``name`` in the package ``root``: the documents given, or
    those of ``zzpay``; ``samples`` ``False`` -- no file of them."""
    folder = root / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.yaml").write_text(
        yaml.safe_dump(agent_document() if agent is None else agent), encoding="utf-8"
    )
    if samples is not False:
        (folder / f"{name}.samples.yaml").write_text(
            yaml.safe_dump(samples_document() if samples is None else samples),
            encoding="utf-8",
        )
    return root


def zz_connection(**changed: object) -> dict[str, object]:
    """A connection of ``zzpay``."""
    return {
        "type": "zzpay",
        "enabled": True,
        "params": {"shop": "s-1", "pages": {"m-card": "frame"}},
        "health": {"failures": 3, "retry_s": 60},
        "attempt": {"lifetime_s": 900, "per_minute": 60},
        "reconcile": {"first_s": 60, "every_s": 30},
        **changed,
    }
