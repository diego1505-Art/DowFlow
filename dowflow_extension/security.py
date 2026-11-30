"""Signed local-file tokens.

The token never contains a filesystem path.  It only identifies a download row
and carries an expiry; the path is read from SQLite and checked again when the
file is served.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time


class TokenError(ValueError):
    """Raised when a local-file token is malformed, forged or expired."""


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _signature(payload: bytes, secret: bytes) -> str:
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()


def make_token(download_id: int, secret: bytes, ttl: int) -> str:
    if download_id <= 0:
        raise ValueError("download_id must be positive")
    expires = int(time.time()) + max(1, int(ttl))
    payload = f"{download_id}:{expires}".encode("ascii")
    return f"{_b64encode(payload)}.{_signature(payload, secret)}"


def parse_token(token: str, secret: bytes) -> int:
    try:
        body, signature = token.split(".", 1)
        payload = _b64decode(body)
    except (ValueError, TypeError) as exc:
        raise TokenError("malformed token") from exc

    expected = _signature(payload, secret)
    if not hmac.compare_digest(signature, expected):
        raise TokenError("invalid signature")

    try:
        raw_id, raw_expires = payload.decode("ascii").split(":", 1)
        download_id = int(raw_id)
        expires = int(raw_expires)
    except (UnicodeDecodeError, ValueError) as exc:
        raise TokenError("malformed payload") from exc

    if download_id <= 0:
        raise TokenError("invalid download id")
    if expires < int(time.time()):
        raise TokenError("expired token")
    return download_id
