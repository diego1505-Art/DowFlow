"""Boundaries of the packaged editions and of the job API.

Two regressions are locked here:

* a scoped build only exposes the routes its edition needs, and the Movies /
  Series edition must keep ``/api/film-library`` (its shared Stremio library);
* a job returned over HTTP never carries ``meta``, which holds the download
  keywords (paths, folder overrides).
"""

from __future__ import annotations

from unittest.mock import patch

import app as app_module
from app import _scope_allows_path
from jobs import _new_job, get_job, list_jobs


def test_all_scope_allows_every_route() -> None:
    for path in ("/", "/video", "/film", "/anime", "/api/music/download", "/api/film-library"):
        assert _scope_allows_path("all", path) is True


def test_film_scope_exposes_its_page_and_shared_library() -> None:
    assert _scope_allows_path("film", "/film") is True
    assert _scope_allows_path("film", "/api/films/status") is True
    assert _scope_allows_path("film", "/api/films/start") is True
    # The Stremio fork syncs its library through this endpoint; without it every
    # saved film disappears from a film-only build.
    assert _scope_allows_path("film", "/api/film-library") is True
    # The Stremio player's Download button saves the stream through the shared
    # download engine; without this route it failed with HTTP 404.  The page
    # then follows the job and can cancel it through /jobs/<id>.
    assert _scope_allows_path("film", "/download-async") is True
    assert _scope_allows_path("film", "/jobs/abc123") is True
    assert _scope_allows_path("film", "/jobs/abc123/cancel") is True
    assert _scope_allows_path("film", "/api/music/download") is False
    assert _scope_allows_path("film", "/video") is False


def test_video_scope_keeps_its_pages_and_jobs() -> None:
    for path in ("/video", "/jobs", "/jobs/abc123", "/download", "/download-async", "/api/local-videos"):
        assert _scope_allows_path("video", path) is True
    assert _scope_allows_path("video", "/api/music/download") is False
    assert _scope_allows_path("video", "/api/film-library") is False


def test_central_music_backend_serves_the_dowflow_pages() -> None:
    """The central backend keeps serving the menu's Video/Film pages."""
    app_module.app.config["DOWFLOW_CENTRAL_MODE"] = True
    try:
        with patch.object(app_module, "IS_FROZEN", True), patch.object(
            app_module, "APP_SCOPE", "music"
        ):
            client = app_module.app.test_client()
            menu = client.get("/")
            assert menu.status_code == 200
            assert b'data-menu-id="music"' in menu.data
            assert b"data-open-music" in menu.data
            assert b"data-menu-id=\"video\"" in menu.data
            assert b"data-menu-id=\"film\"" in menu.data
            # Music starts the Liner desktop app; the menu itself has no Music
            # page and no embedded workspace.
            assert b"/api/music/open" in menu.data
            assert b'id="musicOverlay"' not in menu.data
            assert b'id="musicFrame"' not in menu.data
            csp = menu.headers["Content-Security-Policy"]
            assert "frame-ancestors" in csp
            assert "file:" in csp
            assert "http://127.0.0.1:*" in csp
            assert "http://localhost:*" in csp

            assert client.get("/video").status_code == 200
            assert client.get("/api/music/settings").status_code == 200
    finally:
        app_module.app.config.pop("DOWFLOW_CENTRAL_MODE", None)


def test_music_scope_keeps_its_api_and_jobs() -> None:
    for path in ("/api/music/download", "/api/music/settings", "/jobs/abc123"):
        assert _scope_allows_path("music", path) is True
    assert _scope_allows_path("music", "/api/film-library") is False
    assert _scope_allows_path("music", "/video") is False


def test_common_routes_are_available_in_every_scope() -> None:
    for scope in ("video", "music", "film", "anime"):
        for path in ("/api/status", "/api/download-folder", "/api/stats", "/static/app.css", "/media/clip.mp4"):
            assert _scope_allows_path(scope, path) is True, (scope, path)


def test_job_payload_never_exposes_its_meta() -> None:
    job_id = _new_job("https://example.test/media", meta={"output_path": "C:\\private", "title": "secret"})
    job = get_job(job_id)

    assert job is not None
    assert job["id"] == job_id
    assert "meta" not in job
    assert all("meta" not in item for item in list_jobs())
    assert "private" not in str(job)
