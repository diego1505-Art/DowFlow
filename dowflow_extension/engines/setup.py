"""Real configuration for the independent engines.

WAStream and LooStream keep their own code and data.  This module only performs
the steps a user would otherwise do by hand in their web interfaces:

* WAStream needs a ``SECRET_KEY`` in ``films/wastream/.env``, at least one source
  domain and a debrid account.  The debrid account is created through its own
  ``POST /user`` API, which returns the per-user addon URL.
* LooStream stores the whole user configuration in a base64 path segment.  A bare
  ``http://127.0.0.1:7002`` therefore cannot serve streams: it answers
  "Pseudo requis".  The URL is rebuilt from the user's pseudo, TMDB key and proxy
  choice.

Nothing here rewrites upstream source files, and no key is ever logged.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit, urlunsplit

import httpx

ROOT = Path(__file__).resolve().parent.parent.parent
WA_DIR = ROOT / "films" / "wastream"
LOO_DIR = ROOT / "films" / "loostream"

DEBRID_SERVICES = ("alldebrid", "torbox", "premiumize", "onefichier", "nzbdav")
WA_SOURCE_KEYS = {
    "wawacity": "WAWACITY_URL",
    "free_telecharger": "FREE_TELECHARGER_URL",
    "movix": "MOVIX_URL",
    "webshare": "WEBSHARE_URL",
    "zone_telechargement": "ZONE_TELECHARGEMENT_URL",
}
LOO_PROXY_MODES = ("direct", "local", "mediaflow")
LOO_LANGUAGES = ("MULTI", "VF", "VOSTFR", "VO")
LOO_QUALITIES = ("4K", "1080p", "720p", "480p")


def _read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        return {}
    return values


def _write_env(path: Path, updates: dict[str, str]) -> None:
    """Update keys in place, preserving everything the user already wrote."""
    existing = ""
    try:
        existing = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        existing = ""
    lines: list[str] = []
    applied: set[str] = set()
    for raw in existing.splitlines():
        stripped = raw.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                lines.append(f"{key}={updates[key]}")
                applied.add(key)
                continue
        lines.append(raw)
    for key, value in updates.items():
        if key not in applied:
            lines.append(f"{key}={value}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def ensure_wastream_env(
    directory: Path | None = None,
    *,
    port: int = 7000,
    source_url: str = "",
    source_name: str = "wawacity",
) -> dict[str, Any]:
    """Create or repair the WAStream environment it refuses to start without."""
    target = (directory or WA_DIR) / ".env"
    values = _read_env(target)
    updates: dict[str, str] = {}
    created_secret = False
    if len(values.get("SECRET_KEY", "")) < 32:
        updates["SECRET_KEY"] = secrets.token_hex(32)
        created_secret = True
    if not values.get("DATABASE_TYPE"):
        updates["DATABASE_TYPE"] = "sqlite"
    if not values.get("DATABASE_PATH"):
        updates["DATABASE_PATH"] = "data/wastream.db"
    if not values.get("PORT"):
        updates["PORT"] = str(port)
    if not values.get("LOG_LEVEL"):
        updates["LOG_LEVEL"] = "INFO"
    key = WA_SOURCE_KEYS.get(source_name.lower())
    if source_url and key and not values.get(key):
        updates[key] = source_url
    if updates:
        _write_env(target, updates)
    return {
        "path": str(target),
        "created": bool(updates),
        "secret_created": created_secret,
        "secret_present": len(_read_env(target).get("SECRET_KEY", "")) >= 32,
        "sources": {
            name: _read_env(target).get(env_key, "")
            for name, env_key in WA_SOURCE_KEYS.items()
        },
    }


def wastream_env_status(directory: Path | None = None) -> dict[str, Any]:
    target = (directory or WA_DIR) / ".env"
    values = _read_env(target)
    return {
        "exists": target.is_file(),
        "secret_present": len(values.get("SECRET_KEY", "")) >= 32,
        "port": values.get("PORT", ""),
        "sources": {
            name: values.get(env_key, "")
            for name, env_key in WA_SOURCE_KEYS.items()
            if values.get(env_key)
        },
    }


def parse_wastream_url(url: str) -> dict[str, Any]:
    """Return the base origin and whether a per-user prefix is present."""
    try:
        parts = urlsplit((url or "").strip().rstrip("/"))
    except ValueError:
        return {"base": "", "uuid": "", "prefixed": False}
    path = [segment for segment in parts.path.split("/") if segment]
    if path and path[-1] == "manifest.json":
        path = path[:-1]
    uuid = path[0] if len(path) >= 2 else ""
    base = f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else ""
    return {"base": base, "uuid": uuid, "prefixed": bool(uuid)}


def _strip_manifest(url: str) -> str:
    candidate = (url or "").strip().rstrip("/")
    if candidate.endswith("/manifest.json"):
        candidate = candidate[: -len("/manifest.json")]
    return candidate.rstrip("/")


def create_wastream_user(
    base_url: str,
    *,
    password: str,
    debrid_service: str,
    debrid_api_key: str,
    source_url: str = "",
    source_name: str = "wawacity",
    languages: Iterable[str] = ("VF", "MULTI"),
    tmdb_api_token: str = "",
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Create the WAStream user that owns the debrid credentials.

    WAStream encrypts the debrid key with its own ``SECRET_KEY``; DowFlow only
    forwards it once and then stores the resulting URL.
    """
    base = _strip_manifest(base_url or "http://127.0.0.1:7000")
    if not debrid_service or not debrid_api_key:
        return {
            "ok": False,
            "error": "service débrideur et clé API requis pour WAStream",
            "url": "",
        }
    if len(password) < 8:
        return {"ok": False, "error": "mot de passe WAStream trop court (8 caractères minimum)", "url": ""}
    # WAStream spells the provider "1fichier"; the setup select uses the local
    # dictionary name.  Normalize here so both paths send the same service.
    if debrid_service == "onefichier":
        debrid_service = "1fichier"
    entry: dict[str, Any] = {
        "service": debrid_service,
        "api_key": debrid_api_key,
        "sources": [source_name] if source_name else [],
    }
    config: dict[str, Any] = {
        "debrid_services": [entry],
        "languages": list(languages),
    }
    if tmdb_api_token:
        config["tmdb_api_token"] = tmdb_api_token
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            response = client.post(
                f"{base}/user",
                json={"password": password, "config": config},
            )
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "error": f"WAStream injoignable ({exc.__class__.__name__}). Démarrez-le puis réessayez.",
            "url": "",
        }
    if response.status_code != 200:
        detail = ""
        try:
            detail = str(response.json().get("error") or "")
        except ValueError:
            detail = response.text[:200]
        return {
            "ok": False,
            "error": f"WAStream a refusé la configuration (HTTP {response.status_code}) {detail}".strip(),
            "url": "",
        }
    try:
        payload = response.json()
    except ValueError:
        return {"ok": False, "error": "réponse WAStream illisible", "url": ""}
    addon_url = _strip_manifest(str(payload.get("addon_url") or ""))
    if not addon_url:
        return {"ok": False, "error": "réponse WAStream sans addon_url", "url": ""}
    if source_url:
        ensure_wastream_env(source_url=source_url, source_name=source_name)
    return {
        "ok": True,
        "error": "",
        "url": addon_url,
        "uuid": payload.get("uuid", ""),
    }


def build_loostream_config(
    *,
    pseudo: str,
    tmdb_api_key: str,
    proxy_mode: str = "direct",
    quality: str = "1080p",
    languages: Iterable[str] | None = None,
    mediaflow_url: str = "",
    mediaflow_password: str = "",
    min_streams: int = 5,
) -> dict[str, Any]:
    proxy = proxy_mode if proxy_mode in LOO_PROXY_MODES else "direct"
    allowed_langs = [lang for lang in (languages or LOO_LANGUAGES) if lang in LOO_LANGUAGES]
    config: dict[str, Any] = {
        "proxy": proxy,
        "pseudo": (pseudo or "").strip()[:60],
        "prefQuality": quality if quality in LOO_QUALITIES else "1080p",
        "langOrder": allowed_langs or list(LOO_LANGUAGES),
        "minStreams": max(0, min(30, int(min_streams))),
    }
    if tmdb_api_key:
        config["tmdbKey"] = tmdb_api_key
    if proxy == "mediaflow" and mediaflow_url:
        config["mfUrl"] = mediaflow_url
        if mediaflow_password:
            config["mfPass"] = mediaflow_password
    return config


def build_loostream_url(base_url: str, config: dict[str, Any]) -> str:
    payload = json.dumps(config, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    token = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return f"{_strip_manifest(base_url or 'http://127.0.0.1:7002')}/{token}"


def loostream_base_url(url: str) -> str:
    """Return the caller-safe base of a LooStream URL (no encoded token)."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    if not parts.scheme or not parts.netloc:
        return ""
    path = parts.path.rstrip("/")
    if path.endswith("/manifest.json"):
        path = path[: -len("/manifest.json")]
    segments = [segment for segment in path.split("/") if segment]
    # Drop only the encoded token; keep a reverse-proxy prefix such as
    # ``/loostream`` when the URL is not served at the origin root.
    base_path = "/" + "/".join(segments[:-1]) if len(segments) > 1 else ""
    return urlunsplit((parts.scheme, parts.netloc, base_path, "", ""))


def strip_loostream_secrets(url: str) -> str:
    """Rebuild a LooStream URL without its embedded TMDB/MediaFlow secrets."""
    decoded = decode_loostream_url(url)
    if not decoded:
        # An unparseable path can still be a user secret.  Dropping it is safer
        # than keeping the original URL under a "clear secrets" action.
        return loostream_base_url(url) or url
    config = dict(decoded)
    config.pop("tmdbKey", None)
    config.pop("mfPass", None)
    base = loostream_base_url(url)
    return build_loostream_url(base or url, config) if base else url


def update_loostream_url(url: str, tmdb_api_key: str) -> str:
    """Rebuild a LooStream URL with the central TMDB key.

    LooStream keeps its whole configuration in the URL path.  Filling an
    ``EngineConfig.tmdb_api_key`` field alone therefore changed nothing.  Keep
    every decoded setting, replace only the TMDB token, and start from the
    documented default configuration when the URL was still bare.
    """
    key = str(tmdb_api_key or "").strip()
    if not key:
        return url
    decoded = decode_loostream_url(url)
    if not decoded:
        return build_loostream_url(
            url,
            build_loostream_config(pseudo="DowFlow", tmdb_api_key=key),
        )
    if decoded.get("mfPass") == "***":
        # The decoded view masks the MediaFlow password.  Rebuilding here would
        # store the mask as a password; keep the working URL untouched.
        return url
    config = dict(decoded)
    config.pop("tmdbKey", None)
    config["tmdbKey"] = key
    base = loostream_base_url(url)
    return build_loostream_url(base or url, config)


def decode_loostream_url(url: str) -> dict[str, Any]:
    """Decode the config segment so the UI can show what is really configured."""
    try:
        path = [segment for segment in urlsplit(url or "").path.split("/") if segment]
    except ValueError:
        return {}
    if path and path[-1] == "manifest.json":
        path = path[:-1]
    if not path:
        return {}
    token = path[-1]
    padding = "=" * (-len(token) % 4)
    try:
        raw = base64.urlsafe_b64decode(token + padding)
        decoded = json.loads(raw.decode("utf-8"))
    except (ValueError, TypeError, UnicodeDecodeError):
        return {}
    if not isinstance(decoded, dict):
        return {}
    if decoded.get("tmdbKey"):
        decoded["tmdbKey"] = "***"
    if decoded.get("mfPass"):
        decoded["mfPass"] = "***"
    return decoded


def loostream_url_issues(url: str) -> list[str]:
    """Explain, in user terms, why a LooStream URL cannot serve streams."""
    config = decode_loostream_url(url)
    issues: list[str] = []
    if not config:
        issues.append(
            "URL sans configuration encodée : LooStream répond « Pseudo requis ». "
            "Renseignez le pseudo puis appliquez."
        )
        return issues
    if not config.get("pseudo"):
        issues.append("pseudo absent : LooStream refuse de servir des flux")
    # Sans clé TMDB, LooStream bascule sur Cinemeta et les sources keyées par titre.
    # La clé est un bonus (sources tmdbId), pas un prérequis.
    if config.get("proxy") == "mediaflow" and not config.get("mfUrl"):
        issues.append("proxy MediaFlow choisi sans URL MediaFlow")
    return issues
