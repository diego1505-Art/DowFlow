"""Tests for DowFlow Extension's local catalog and delivery contract."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import _bootstrap  # noqa: F401  (puts the project root on sys.path)
import pytest
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.catalog import (
    load_items,
    meta_payload,
    parse_filename,
    series_groups,
    stream_item,
)
from dowflow_extension.engines.normalize import normalize_streams
from dowflow_extension.security import TokenError, make_token, parse_token
from dowflow_extension.settings import Settings


def _db(path: Path, rows: list[dict]) -> Path:
    connection = sqlite3.connect(path)
    connection.execute(
        """
        CREATE TABLE downloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            url TEXT NOT NULL,
            domain TEXT,
            extractor_type TEXT,
            player_name TEXT,
            download_type TEXT,
            quality TEXT,
            status TEXT NOT NULL,
            error_message TEXT,
            file_path TEXT,
            file_size_bytes INTEGER,
            duration_ms INTEGER,
            started_at REAL NOT NULL,
            finished_at REAL,
            metadata_json TEXT DEFAULT '{}'
        )
        """
    )
    for row in rows:
        connection.execute(
            """
            INSERT INTO downloads
                (url, download_type, status, file_path, file_size_bytes,
                 started_at, finished_at, metadata_json)
            VALUES (?, ?, ?, ?, ?, 1, 2, ?)
            """,
            (
                row.get("url", "https://example.invalid/video"),
                row.get("download_type", "video"),
                row.get("status", "success"),
                str(row["path"]),
                row.get("size"),
                row.get("metadata", "{}"),
            ),
        )
    connection.commit()
    connection.close()
    return path


def _settings(db: Path) -> Settings:
    return Settings(
        db_path=db,
        secret=b"test-secret",
        comet_url="http://127.0.0.1:9",
        comet_timeout=1.0,
        token_ttl=60,
    )


def test_parse_filename_movie_and_episode() -> None:
    movie = parse_filename("Big.Buck.Bunny.2008.1080p.BluRay.x264-GRP")
    assert movie.title == "Big Buck Bunny"
    assert movie.year == 2008
    assert movie.season is None

    episode = parse_filename("The.Show.S02E07.1080p.WEB-DL")
    assert episode.title == "The Show"
    assert episode.season == 2
    assert episode.episode == 7


def test_series_grouping_and_meta(tmp_path: Path) -> None:
    first = tmp_path / "The.Show.S01E01.1080p.mp4"
    second = tmp_path / "The.Show.S01E02.1080p.mp4"
    first.write_bytes(b"a" * 100)
    second.write_bytes(b"b" * 200)
    db = _db(
        tmp_path / "dowflow.db",
        [
            {"path": first, "size": 100},
            {"path": second, "size": 200},
        ],
    )

    items = load_items(db)
    assert len(items) == 2
    groups = series_groups(items)
    assert len(groups) == 1
    assert len(groups[0].items) == 2

    payload = meta_payload(items, "series", groups[0].series_id)
    assert payload is not None
    assert len(payload["meta"]["videos"]) == 2
    episode_id = payload["meta"]["videos"][0]["id"]
    assert stream_item(items, "series", episode_id) is not None


def test_missing_files_are_excluded(tmp_path: Path) -> None:
    missing = tmp_path / "gone.mp4"
    db = _db(tmp_path / "dowflow.db", [{"path": missing}])
    assert load_items(db) == []


def test_local_range_delivery(tmp_path: Path) -> None:
    media = tmp_path / "clip.mp4"
    media.write_bytes(b"0123456789" * 100)
    db = _db(tmp_path / "dowflow.db", [{"path": media, "size": len(media.read_bytes())}])
    client = TestClient(create_app(_settings(db)))

    manifest = client.get("/manifest.json")
    assert manifest.status_code == 200
    assert manifest.json()["id"] == "org.dowflow.extension"
    assert manifest.json()["logo"] == "http://127.0.0.1:8090/icon.png"
    # Stremio decodes the manifest itself: the charset must be explicit, as an
    # ASGI mount used to send a bare application/json and latin-1 fallbacks
    # displayed "TÃ©lÃ©chargements".
    assert manifest.headers["content-type"] == "application/json; charset=utf-8"
    assert "Téléchargements DowFlow" in [
        catalog["name"] for catalog in manifest.json()["catalogs"]
    ]

    icon = client.get("/icon.png")
    assert icon.status_code == 200
    assert icon.headers["content-type"].startswith("image/png")
    assert icon.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert client.get("/favicon.ico").status_code == 200

    catalog = client.get("/catalog/movie/dowflow-local-movies.json")
    assert catalog.status_code == 200
    metas = catalog.json()["metas"]
    # Stremio rejects a catalog preview without a poster: the whole answer is
    # dropped and the row stays empty on the board.
    assert metas
    assert all(meta.get("poster", "").endswith("/icon.png") for meta in metas)
    detail = client.get(f"/meta/movie/{metas[0]['id']}.json")
    assert detail.status_code == 200
    assert detail.json()["meta"].get("poster", "").endswith("/icon.png")
    assert len(metas) == 1

    item_id = metas[0]["id"]
    stream = client.get(f"/stream/movie/{item_id}.json")
    assert stream.status_code == 200
    url = stream.json()["streams"][0]["url"]

    ranged = client.get(url, headers={"Range": "bytes=0-9"})
    assert ranged.status_code == 206
    assert ranged.content == b"0123456789"
    assert ranged.headers["content-range"] == "bytes 0-9/1000"

    head = client.head(url)
    assert head.status_code == 200
    assert head.headers["accept-ranges"] == "bytes"


def test_tampered_token_is_rejected() -> None:
    token = make_token(3, b"test-secret", 60)
    assert parse_token(token, b"test-secret") == 3
    with pytest.raises(TokenError):
        parse_token(token + "x", b"test-secret")
    with pytest.raises(TokenError):
        parse_token(token, b"wrong-secret")


def test_comet_streams_are_deduplicated_and_prefixed() -> None:
    streams = [
        {"name": "[TORRENT] Comet 1080p", "infoHash": "ABC", "fileIdx": 0, "description": "one"},
        {"name": "[TORRENT] Comet 1080p", "infoHash": "abc", "fileIdx": 0, "description": "duplicate"},
        {"name": "[DIRECT] Comet", "url": "https://example.invalid/video", "description": "two"},
    ]
    normalized = normalize_streams(streams, engine="comet", label="Comet", max_streams=10)
    assert len(normalized) == 2
    assert normalized[0]["name"].startswith("DowFlow · ")
    assert normalized[0]["title"] == "one"
    assert normalized[0]["behaviorHints"]["bingeGroup"]


def test_catalog_search_extra_segment(tmp_path: Path) -> None:
    """Stremio appends the search extra to the path, not the query string."""
    wanted = tmp_path / "Big.Buck.Bunny.2008.mp4"
    wanted.write_bytes(b"a" * 10)
    other = tmp_path / "Another.Show.2020.mp4"
    other.write_bytes(b"b" * 10)
    db = _db(tmp_path / "dowflow.db", [{"path": wanted}, {"path": other}])
    client = TestClient(create_app(_settings(db)))

    response = client.get("/catalog/movie/dowflow-local-movies/search=big%20buck.json")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    metas = response.json()["metas"]
    assert len(metas) == 1
    assert "Big Buck Bunny" in metas[0]["name"]

    skipped = client.get(
        "/catalog/movie/dowflow-local-movies/search=big%20buck&skip=0.json"
    )
    assert skipped.status_code == 200
    assert skipped.json()["metas"] == metas

    empty = client.get("/catalog/movie/dowflow-local-movies/search=absent.json")
    assert empty.status_code == 200
    assert empty.json() == {"metas": []}


def test_catalog_extra_keeps_the_unknown_catalog_404(tmp_path: Path) -> None:
    db = _db(tmp_path / "dowflow.db", [])
    client = TestClient(create_app(_settings(db)))
    assert client.get("/catalog/movie/other/search=x.json").status_code == 404
    assert client.get("/catalog/music/dowflow-local-movies/search=x.json").status_code == 404


class _FakeSearch:
    """Records the stream searches the addon route performs."""

    def __init__(self, partial: bool) -> None:
        self.partial = partial
        self.calls: list[dict] = []

    async def search(self, media_type: str, item_id: str, *, bypass_cache: bool = False):
        self.calls.append({"type": media_type, "id": item_id, "bypass": bypass_cache})
        return {"streams": [], "meta": {"partial": self.partial}}


def _client_with_search(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, partial: bool):
    monkeypatch.setattr("dowflow_extension.app.EMPTY_STREAM_RETRY_DELAY", 0)
    db = _db(tmp_path / "dowflow.db", [])
    client = TestClient(create_app(_settings(db)))
    fake = _FakeSearch(partial)
    client.app.state.unified = fake
    return client, fake


def test_stream_retries_once_when_the_search_was_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, fake = _client_with_search(tmp_path, monkeypatch, partial=True)

    response = client.get("/stream/movie/tt1234567.json")

    assert response.status_code == 200
    assert response.json() == {"streams": []}
    assert [call["bypass"] for call in fake.calls] == [False, True]


def test_stream_answers_at_once_when_no_source_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, fake = _client_with_search(tmp_path, monkeypatch, partial=False)

    response = client.get("/stream/movie/tt1234567.json")

    assert response.status_code == 200
    assert response.json() == {"streams": []}
    assert len(fake.calls) == 1


class _StaticManager:
    def __init__(self, services: dict) -> None:
        self._services = services

    def status(self, *args, **kwargs) -> dict:
        return {"services": self._services}


def _notice_app(tmp_path: Path, services: dict):
    db = _db(tmp_path / "dowflow.db", [])
    settings = Settings(
        db_path=db,
        secret=b"test-secret",
        comet_url="http://127.0.0.1:9",
        comet_timeout=1.0,
        token_ttl=60,
        config_path=tmp_path / "config.json",
        sources_db_path=tmp_path / "sources.db",
    )
    application = create_app(settings, config_path=tmp_path / "config.json")
    application.state.service_manager = _StaticManager(services)
    return application


def test_configure_page_explains_why_no_engine_can_answer(tmp_path: Path) -> None:
    application = _notice_app(
        tmp_path,
        {
            "comet": {
                "label": "Comet",
                "running": False,
                "available": False,
                "unavailable_reason": "dossier absent : C:/DowFlow/data/films/comet",
            },
            "keyless": {
                "label": "DowFlow Keyless",
                "running": False,
                "available": True,
                "unavailable_reason": "",
            },
        },
    )
    client = TestClient(application)

    page = client.get("/configure")
    assert page.status_code == 200
    assert 'id="engine-notice"' in page.text
    assert "Aucun moteur de flux n&#x27;est disponible" in page.text
    assert "Comet indisponible : non installé (dossier films/comet absent)" in page.text
    assert "Keyless local : pas encore démarré" in page.text

    api = client.get("/api/engines")
    assert api.status_code == 200
    notices = api.json()["notices"]
    assert any("Comet indisponible" in note for note in notices)
    assert any("Keyless" in note for note in notices)


def test_configure_page_names_the_engines_that_still_work(tmp_path: Path) -> None:
    application = _notice_app(
        tmp_path,
        {
            "comet": {
                "label": "Comet",
                "running": False,
                "available": False,
                "unavailable_reason": "dossier absent : C:/DowFlow/data/films/comet",
            },
            "keyless": {
                "label": "DowFlow Keyless",
                "running": True,
                "available": True,
                "unavailable_reason": "",
            },
        },
    )
    client = TestClient(application)

    page = client.get("/configure")
    assert page.status_code == 200
    assert "Certains moteurs de flux sont indisponibles" in page.text
    assert "Comet indisponible" in page.text
    assert "pas encore démarré" not in page.text


def test_stremio_streams_never_carry_two_label_fields() -> None:
    """Stremio aliases ``title`` to ``description``.

    A stream that carries both fails its JSON parser with a duplicate field,
    and the whole addon group then disappears from the source list.
    """
    from dowflow_extension.app import _stremio_streams

    prepared = _stremio_streams(
        [
            {"name": "a", "infoHash": "a" * 40, "title": "Label", "description": "Label"},
            {"name": "b", "infoHash": "b" * 40, "description": "Only description"},
            {"name": "c", "infoHash": "c" * 40, "title": "Only title"},
        ]
    )
    assert all("description" not in stream for stream in prepared)
    assert prepared[0]["title"] == "Label"
    assert prepared[1]["title"] == "Only description"
    assert prepared[2]["title"] == "Only title"


class _StreamSearch:
    def __init__(self, streams: list[dict]) -> None:
        self.streams = streams

    async def search(self, media_type: str, item_id: str, *, bypass_cache: bool = False):
        return {"streams": self.streams, "meta": {"partial": False}}


def test_stream_route_returns_a_stremio_parseable_payload(tmp_path: Path) -> None:
    db = _db(tmp_path / "dowflow.db", [])
    client = TestClient(create_app(_settings(db)))
    client.app.state.unified = _StreamSearch(
        [
            {
                "name": "DowFlow · Comet · 1080p",
                "title": "Movie.2026.1080p",
                "description": "Movie.2026.1080p",
                "infoHash": "a" * 40,
                "fileIdx": 0,
            }
        ]
    )
    payload = client.get("/stream/movie/tt1234567.json").json()
    assert len(payload["streams"]) == 1
    assert "description" not in payload["streams"][0]
    assert payload["streams"][0]["title"] == "Movie.2026.1080p"
