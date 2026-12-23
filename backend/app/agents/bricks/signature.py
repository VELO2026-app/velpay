"""The signature of an agent (brick 1): an HMAC over texts joined by a
separator."""

import hmac


def sign(key: str, parts: list[str], separator: str, name: str) -> str:
    """The HMAC of the parts joined by ``separator`` in UTF-8, lower-case
    hex; ``name`` -- the hash, of the closed list of the data
    (``form.HashName``)."""
    joined = separator.join(parts).encode("utf-8")
    return hmac.new(key.encode("utf-8"), joined, name).hexdigest()
