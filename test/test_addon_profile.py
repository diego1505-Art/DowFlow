"""DowFlow Extension addon descriptor in the user's Stremio profile."""
from __future__ import annotations

import json
from pathlib import Path

import _bootstrap  # noqa: F401  (puts the project root on sys.path)

from dowflow_extension import ADDON_ID
from dowflow_extension.install import addon_state, install, migrate

CENTRAL_URL = "http://127.0.0.1:8765/addon/manifest.json"
STANDALONE_URL = "http://127.0.0.1:8090/manifest.json"
MANIFEST = {
    "id": ADDON_ID,
    "version": "0.2.0",
    "name": "DowFlow Ultimate",
    "resources": [{"name": "stream", "types": ["movie", "series"]}],
}


class _ManifestResponse:
    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return json.loads(json.dumps(MANIFEST))


def _serve(monkeypatch) -> None:
    monkeypatch.setattr(
        "dowflow_extension.install.httpx.get", lambda *args, **kwargs: _ManifestResponse()
    )


def _descriptor(url: str, version: str = "0.1.0") -> dict:
    return {
        "manifest": {**MANIFEST, "version": version},
        "transportUrl": url,
        "flags": {"official": False, "protected": False},
    }


def _backups(profile: Path) -> list[Path]:
    return sorted(profile.parent.glob(f"{profile.name}.dowflow-backup-*"))


def test_install_creates_a_missing_profile(tmp_path: Path, monkeypatch) -> None:
    """A fresh DowFlow install has no film-library.json yet."""
    _serve(monkeypatch)
    profile = tmp_path / "fresh" / "film-library.json"

    removed_comet, installed = install(profile, CENTRAL_URL)

    assert installed is True
    assert removed_comet is False
    data = json.loads(profile.read_text(encoding="utf-8"))
    assert [addon["manifest"]["id"] for addon in data["profile"]["addons"]] == [ADDON_ID]
    assert data["profile"]["addons"][0]["transportUrl"] == CENTRAL_URL
    assert _backups(profile) == []


def test_install_twice_writes_once(tmp_path: Path, monkeypatch) -> None:
    _serve(monkeypatch)
    profile = tmp_path / "film-library.json"

    install(profile, CENTRAL_URL)
    first = profile.read_text(encoding="utf-8")
    install(profile, CENTRAL_URL)

    assert profile.read_text(encoding="utf-8") == first
    # The second call changes nothing, so it writes no backup either.
    assert _backups(profile) == []


def test_install_removes_comet_and_duplicates(tmp_path: Path, monkeypatch) -> None:
    _serve(monkeypatch)
    profile = tmp_path / "film-library.json"
    profile.write_text(
        json.dumps(
            {
                "profile": {
                    "addons": [
                        _descriptor(STANDALONE_URL),
                        {
                            "manifest": {"id": "stremio.comet.fast"},
                            "transportUrl": "http://127.0.0.1:8000/manifest.json",
                        },
                        _descriptor(STANDALONE_URL),
                        {
                            "manifest": {"id": "com.linvo.cinemeta"},
                            "transportUrl": "https://v3-cinemeta.strem.io/manifest.json",
                        },
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    removed_comet, installed = install(profile, CENTRAL_URL)

    assert removed_comet is True
    assert installed is True
    ids = [
        addon["manifest"]["id"]
        for addon in json.loads(profile.read_text(encoding="utf-8"))["profile"]["addons"]
    ]
    assert ids == [ADDON_ID, "com.linvo.cinemeta"]


def test_migrate_moves_8090_and_is_idempotent(tmp_path: Path) -> None:
    profile = tmp_path / "film-library.json"
    profile.write_text(
        json.dumps(
            {
                "profile": {
                    "addons": [
                        {
                            "manifest": {"id": "com.linvo.cinemeta"},
                            "transportUrl": "https://v3-cinemeta.strem.io/manifest.json",
                        },
                        _descriptor(STANDALONE_URL),
                        _descriptor(STANDALONE_URL, version="0.0.9"),
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    assert migrate(profile, CENTRAL_URL, MANIFEST) is True
    data = json.loads(profile.read_text(encoding="utf-8"))
    urls = [
        addon["transportUrl"]
        for addon in data["profile"]["addons"]
        if addon["manifest"]["id"] == ADDON_ID
    ]
    assert urls == [CENTRAL_URL]
    assert data["profile"]["addons"][-1]["manifest"]["id"] == ADDON_ID
    assert len(_backups(profile)) == 1

    assert migrate(profile, CENTRAL_URL, MANIFEST) is False
    assert len(_backups(profile)) == 1
    assert addon_state(profile, CENTRAL_URL)["url_matches"] is True


def test_migrate_ignores_a_profile_without_dowflow(tmp_path: Path) -> None:
    profile = tmp_path / "film-library.json"
    original = json.dumps(
        {
            "profile": {
                "addons": [
                    {
                        "manifest": {"id": "com.linvo.cinemeta"},
                        "transportUrl": "https://v3-cinemeta.strem.io/manifest.json",
                    }
                ]
            }
        }
    )
    profile.write_text(original, encoding="utf-8")

    assert migrate(profile, CENTRAL_URL, MANIFEST) is False
    assert profile.read_text(encoding="utf-8") == original
    assert _backups(profile) == []


def test_migrate_and_state_tolerate_a_missing_profile(tmp_path: Path) -> None:
    profile = tmp_path / "film-library.json"
    assert migrate(profile, CENTRAL_URL, MANIFEST) is False
    assert profile.exists() is False
    assert addon_state(profile, CENTRAL_URL)["profile_exists"] is False
