"""The signature of an agent (brick 1): an HMAC over texts joined by a
separator."""

import hmac


def sign(key: str, parts: list[str], separator: str, name: str) -> str:
    """The HMAC of the parts joined by ``separator`` in UTF-8, lower-case
    hex; ``name`` -- the hash, of the closed list of the data
    (``form.HashName``)."""
    return sign_bytes(key, [part.encode("utf-8") for part in parts], separator, name)


def sign_bytes(key: str, parts: list[bytes], separator: str, name: str) -> str:
    """The same of bytes as they came: a whole body, never read before."""
    joined = separator.encode("utf-8").join(parts)
    return hmac.new(key.encode("utf-8"), joined, name).hexdigest()
