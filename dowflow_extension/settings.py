"""Configuration for DowFlow Extension.

The extension is intentionally independent from the Flask app, but it reads the
same SQLite database.  In a frozen/portable DowFlow build ``database.DB_PATH``
already points at the active data root, so importing it is preferable to
hard-coding the repository path.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:  # Reuse DowFlow's active data root when the extension runs in-process.
    from database import DB_PATH as _DOWFLOW_DB_PATH
except Exception:  # pragma: no cover - only when imported outside DowFlow
    _DOWFLOW_DB_PATH = ROOT / "dowflow.db"

# A frozen/installed DowFlow keeps its data in the shared data root, not in
# the program files (_internal): the secret, the saved configuration and the
# Stremio profile must follow the same root as the database and the shared
# library the Movies page syncs with.
try:
    from config import BASE_DIR as _DOWFLOW_DATA_ROOT
except Exception:  # pragma: no cover - only when imported outside DowFlow
    _DOWFLOW_DATA_ROOT = ROOT

DEFAULT_DB_PATH = Path(_DOWFLOW_DB_PATH)
DEFAULT_SECRET_PATH = Path(_DOWFLOW_DATA_ROOT) / "data" / "dowflow-extension.secret"
DEFAULT_CONFIG_PATH = _DOWFLOW_DATA_ROOT / "data" / "dowflow-extension.json"
DEFAULT_PROFILE_PATH = _DOWFLOW_DATA_ROOT / "film-library.json"


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    return Path(raw).expanduser() if raw else default


def _load_secret() -> bytes:
    configured = os.environ.get("DOWFLOW_EXTENSION_SECRET", "").strip()
    if configured:
        return configured.encode("utf-8")

    path = _env_path("DOWFLOW_EXTENSION_SECRET_FILE", DEFAULT_SECRET_PATH)
    try:
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value.encode("utf-8")
    except OSError:
        pass

    value = secrets.token_hex(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except OSError:
        # Still usable for this process; tokens will not survive a restart.
        pass
    return value.encode("utf-8")


def _load_roots() -> tuple[Path, ...]:
    raw = os.environ.get("DOWFLOW_LOCAL_ROOTS", "").strip()
    if not raw:
        return ()
    roots: list[Path] = []
    for part in raw.split(os.pathsep):
        part = part.strip()
        if part:
            roots.append(Path(part).expanduser().resolve())
    return tuple(roots)


@dataclass(frozen=True)
class Settings:
    db_path: Path = DEFAULT_DB_PATH
    secret: bytes = b""
    host: str = "127.0.0.1"
    port: int = 8090
    # Public path prefix when the addon is mounted behind the DowFlow local
    # server (for example ``/addon``). Empty keeps the standalone addon URLs.
    base_path: str = ""
    comet_url: str = "http://127.0.0.1:8000"
    comet_timeout: float = 25.0
    token_ttl: int = 12 * 60 * 60
    max_streams: int = 60
    local_roots: tuple[Path, ...] = ()
    config_path: Path = DEFAULT_CONFIG_PATH
    # Optional Source Manager database.  Empty derives it from db_path, so tests
    # and portable builds never write into the repository data folder.
    sources_db_path: Path | None = None
    # Stremio profile DowFlow writes the addon descriptor into.
    profile_path: Path = DEFAULT_PROFILE_PATH

    @property
    def public_host(self) -> str:
        return "127.0.0.1" if self.host in {"0.0.0.0", "::"} else self.host

    @property
    def origin(self) -> str:
        """Scheme and authority only; an Origin header never has a path."""
        return f"http://{self.public_host}:{self.port}"

    @property
    def base_url(self) -> str:
        prefix = "/" + self.base_path.strip("/") if self.base_path.strip("/") else ""
        return f"{self.origin}{prefix}"

    @property
    def manifest_url(self) -> str:
        return f"{self.base_url}/manifest.json"

    @property
    def resolved_sources_db_path(self) -> Path:
        return self.sources_db_path or self.db_path.parent / "dowflow-sources.db"


def load_settings() -> Settings:
    host = os.environ.get("DOWFLOW_EXTENSION_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.environ.get("DOWFLOW_EXTENSION_PORT", "8090"))
    base_path = os.environ.get("DOWFLOW_EXTENSION_BASE_PATH", "").strip()
    db_path = _env_path("DOWFLOW_DB", DEFAULT_DB_PATH)
    comet_url = os.environ.get("DOWFLOW_COMET_URL", "http://127.0.0.1:8000").rstrip("/")
    comet_timeout = float(os.environ.get("DOWFLOW_COMET_TIMEOUT", "25"))
    token_ttl = int(os.environ.get("DOWFLOW_TOKEN_TTL", str(12 * 60 * 60)))
    max_streams = int(os.environ.get("DOWFLOW_MAX_STREAMS", "60"))
    config_path = _env_path("DOWFLOW_EXTENSION_CONFIG", DEFAULT_CONFIG_PATH)
    sources_db_path = _env_path(
        "DOWFLOW_SOURCES_DB", db_path.parent / "dowflow-sources.db"
    )
    profile_path = _env_path("DOWFLOW_PROFILE", DEFAULT_PROFILE_PATH)
    return Settings(
        db_path=db_path,
        secret=_load_secret(),
        host=host,
        port=port,
        base_path=base_path,
        comet_url=comet_url,
        comet_timeout=comet_timeout,
        token_ttl=token_ttl,
        max_streams=max_streams,
        local_roots=_load_roots(),
        config_path=config_path,
        sources_db_path=sources_db_path,
        profile_path=profile_path,
    )
