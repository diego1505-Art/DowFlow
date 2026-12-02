"""Small, safe appearance settings shared by DowFlow and the Stremio bundle.

Only built-in themes are accepted.  A theme is a CSS file shipped with
DowFlow; no user-provided CSS, remote stylesheet or plugin is loaded.  The
selection lives in ``film-ui.json`` next to the other DowFlow data files and
is read by ``film_web_server.py`` when it serves the Stremio ``index.html``.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

THEMES: dict[str, str] = {
    "default": "Stremio",
    "amoled": "AMOLED",
    "midnight": "Midnight",
    "glass": "Glass",
}
DEFAULT_THEME = "default"
_THEME_RE = re.compile(r"^[a-z0-9-]{1,32}$")


def data_file() -> Path:
    """Return the appearance file in the active DowFlow data root."""

    raw = os.environ.get("DOWFLOW_DATA_ROOT", "").strip()
    root = Path(raw).expanduser() if raw else Path(__file__).resolve().parent
    return root / "film-ui.json"


def normalize_theme(value: object) -> str:
    candidate = str(value or "").strip().lower()
    return candidate if candidate in THEMES else DEFAULT_THEME


def read_theme(path: Path | None = None) -> str:
    target = Path(path) if path is not None else data_file()
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return DEFAULT_THEME
    if not isinstance(payload, dict):
        return DEFAULT_THEME
    return normalize_theme(payload.get("theme"))


def write_theme(theme: object, path: Path | None = None) -> str:
    """Persist a theme atomically and return the normalized value.

    ``default`` is stored explicitly so a later rename cannot silently change
    the meaning of an existing file.
    """

    target = Path(path) if path is not None else data_file()
    normalized = normalize_theme(theme)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"theme": normalized}, ensure_ascii=False, indent=2) + "\n"
    # Windows can refuse a rename over an open file; retry with replace().
    handle = tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=target.parent,
        prefix=".film-ui-",
        suffix=".tmp",
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(payload)
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return normalized


def theme_css_path(theme: object, themes_dir: Path) -> Path | None:
    normalized = normalize_theme(theme)
    if normalized == DEFAULT_THEME:
        return None
    if not _THEME_RE.fullmatch(normalized):
        return None
    candidate = (Path(themes_dir) / f"{normalized}.css").resolve()
    try:
        candidate.relative_to(Path(themes_dir).resolve())
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def inject_theme(html_text: str, theme: object) -> str:
    """Add the built-in theme stylesheet to a Stremio HTML document.

    The caller still has to serve ``/dowflow-theme.css``; this function only
    inserts a local, same-origin link.  ``default`` returns the document
    unchanged.
    """

    normalized = normalize_theme(theme)
    if normalized == DEFAULT_THEME:
        return html_text
    link = (
        '<link id="dowflow-theme" rel="stylesheet" '
        'href="/dowflow-theme.css">'
    )
    lowered = html_text.lower()
    position = lowered.find("</head>")
    if position == -1:
        return html_text + link
    return html_text[:position] + link + html_text[position:]


__all__ = [
    "DEFAULT_THEME",
    "THEMES",
    "data_file",
    "inject_theme",
    "normalize_theme",
    "read_theme",
    "theme_css_path",
    "write_theme",
]
