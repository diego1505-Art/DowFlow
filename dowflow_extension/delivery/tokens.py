"""Signed tokens for proxy destinations."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Iterable

from .models import ProxyTarget
from .security import sanitize_headers

VALID_MODES = {"http", "hls", "segment", "mediaflow"}
MAX_HEADERS = 12


class TargetTokenError(ValueError):
    """Malformed, forged, expired or incompatible proxy token."""


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _signature(payload: bytes, secret: bytes) -> str:
    return hmac.new(secret, payload, hashlib.sha256).hexdigest()


def make_target_token(
    target: ProxyTarget,
    secret: bytes,
    ttl: int,
) -> str:
    if target.mode not in VALID_MODES:
        raise TargetTokenError("mode de livraison inconnu")
    if not isinstance(target.url, str) or not target.url:
        raise TargetTokenError("URL cible vide")
    headers = sanitize_headers(target.headers)
    if len(headers) > MAX_HEADERS:
        raise TargetTokenError("trop d'en-têtes dans le jeton")
    expires = int(time.time()) + max(1, int(ttl))
    payload = json.dumps(
        {
            "e": expires,
            "h": [[name, value] for name, value in sorted(headers.items())],
            "m": target.mode,
            "u": target.url,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return f"{_b64encode(payload)}.{_signature(payload, secret)}"


def parse_target_token(token: str, secret: bytes) -> ProxyTarget:
    try:
        body, signature = token.split(".", 1)
        payload = _b64decode(body)
    except (ValueError, TypeError) as exc:
        raise TargetTokenError("jeton malformé") from exc

    expected = _signature(payload, secret)
    if not hmac.compare_digest(signature, expected):
        raise TargetTokenError("signature invalide")

    try:
        data = json.loads(payload.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError
        url = str(data["u"])
        mode = str(data["m"])
        expires = int(data["e"])
        raw_headers = data.get("h", [])
    except (KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TargetTokenError("contenu du jeton invalide") from exc

    if mode not in VALID_MODES:
        raise TargetTokenError("mode de livraison inconnu")
    if not url or len(url) > 8192:
        raise TargetTokenError("URL cible invalide")
    if expires < int(time.time()):
        raise TargetTokenError("jeton expiré")

    headers: list[tuple[str, str]] = []
    if isinstance(raw_headers, list):
        for entry in raw_headers[:MAX_HEADERS]:
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                headers.append((str(entry[0]), str(entry[1])))
    return ProxyTarget(url=url, mode=mode, headers=tuple(headers))


def token_headers(target: ProxyTarget) -> dict[str, str]:
    return sanitize_headers(target.headers)
