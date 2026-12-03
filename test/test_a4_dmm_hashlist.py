"""A4: DMM hash lists, local hash index and optional IMDb enrichment."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import closing
import socket
import sqlite3
import stat
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.core import UnifiedSearch
from dowflow_extension.delivery.config import (
    ExtensionConfig,
    LocalSourcesConfig,
    PreferencesConfig,
    SourcesConfig,
)
from dowflow_extension.engines.base import EngineError
from dowflow_extension.engines.local_sources import LocalSourceEngine
from dowflow_extension.engines.registry import EngineRegistry
from dowflow_extension.settings import Settings
from dowflow_extension.sources import (
    HashlistError,
    HashlistIdentifyError,
    HashlistStoredError,
    SourceManager,
    SourceStore,
    parse_hashlist,
)
from dowflow_extension.delivery.config import save_extension_config
from dowflow_extension.worker.broker import (
    SourceBroker,
    SourceBrokerError,
    find_worker_binary,
)

ROOT = Path(__file__).resolve().parent.parent
BINARY = find_worker_binary(ROOT)
HASH_A = "0123456789abcdef0123456789abcdef01234567"
HASH_B = "89abcdef0123456789abcdef0123456789abcdef"
HASH_C = "0" * 39 + "3"
# Produced by lz-string 1.5.0 compressToEncodedURIComponent for the JSON below.
COMPRESSED = (
    "N4IgLglmA2CmIC4QFkCeACAMhAzmEANOAPYBOpsAdmDogNqgBmEclAhgLbxIBCEA5gDoeAVwDGAa2EjKlVIIBMABiUAOQQEY1SgA6COEgG6EQACzY5TiEEo0KAzABYArADYA7KoCcbAEZiAE1hGWwcXD28-QODQpzd3E19UMFhaBDs4iK8AXwImFipObhAAZVNiAHdBEtsAUSUFTW09A2Mic0trSP8gkIzwzx8emP747ujGROTUxC9Vd1dnR3sFDWyAXWygA"
)
TITLE = "My List"


def payload() -> dict:
    return {
        "title": TITLE,
        "torrents": [
            {
                "filename": "Big.Buck.Bunny.2008.1080p.mkv",
                "hash": HASH_A,
                "bytes": 123456789,
            },
            {
                "filename": "Show.S01E02.1080p.mkv",
                "hash": HASH_B,
                "bytes": 987654321,
            },
        ],
    }


def run(coroutine):
    return asyncio.run(coroutine)


async def resolver(media_type: str, imdb_id: str) -> dict:
    return {"title": "Big Buck Bunny", "year": 2008}


class FakeBroker:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls: list[dict] = []
        self.available = True

    async def request(self, payload, *, timeout=None):
        self.calls.append(dict(payload))
        result = self.responses.get(payload["source"], [])
        if isinstance(result, Exception):
            raise result
        return {"ok": True, "streams": result}

    async def aclose(self):
        pass

    def status(self):
        return {"state": "running", "pid": 4242}


def stream(info_hash: str = HASH_A, name: str = "movie.mkv") -> dict:
    return {
        "info_hash": info_hash,
        "name": name,
        "source": "DMM Hashlist",
        "seeders": None,
        "size": 2 * 1024**3,
        "resolution": "1080p",
        "quality": "WEB-DL",
        "codec": "h264",
        "languages": [],
        "hdr": [],
        "seasons": [],
        "episodes": [],
        "is_cached": False,
        "files": [],
    }


# ── 1. Format ───────────────────────────────────────────────────────────


def test_lz_string_uri_fragment_decodes_to_the_dmm_model() -> None:
    parsed = parse_hashlist(COMPRESSED)
    assert parsed.title == TITLE
    assert [torrent.hash for torrent in parsed.torrents] == [HASH_A, HASH_B]
    assert parsed.torrents[0].filename == "Big.Buck.Bunny.2008.1080p.mkv"
    assert parsed.torrents[0].bytes == 123456789


def test_json_url_and_page_forms_are_accepted() -> None:
    raw = json.dumps(payload())
    assert parse_hashlist(raw).torrents[0].hash == HASH_A
    assert (
        parse_hashlist(f"https://debridmediamanager.com/hashlist#{COMPRESSED}")
        .torrents[0]
        .hash
        == HASH_A
    )
    page = (
        '<!doctype html><iframe src="https://debridmediamanager.com/hashlist#'
        + COMPRESSED
        + '"></iframe>'
    )
    assert parse_hashlist(page).torrents[1].hash == HASH_B


def test_duplicates_and_invalid_hashes_are_dropped() -> None:
    raw = payload()
    raw["torrents"].extend(
        [
            {"filename": "copy.mkv", "hash": HASH_A.upper(), "bytes": 1},
            {"filename": "invalid.mkv", "hash": "not-a-hash", "bytes": 1},
            {"filename": "empty.mkv", "hash": "0" * 40, "bytes": 1},
            {"filename": "", "hash": "a" * 40, "bytes": 1},
        ]
    )
    parsed = parse_hashlist(json.dumps(raw))
    assert [torrent.hash for torrent in parsed.torrents] == [HASH_A, HASH_B]


def test_stored_list_names_its_data_url_and_malformed_input_is_an_error() -> None:
    with pytest.raises(HashlistStoredError) as stored:
        parse_hashlist(
            "https://debridmediamanager.com/hashlist#id="
            "12345678-1234-1234-1234-123456789abc"
        )
    assert "/lists/12345678-1234-1234-1234-123456789abc.txt" in stored.value.url

    with pytest.raises(HashlistError):
        parse_hashlist("not an lz-string payload!")
    with pytest.raises(HashlistError):
        parse_hashlist("{broken json")


# ── 2. Local-only import and limits ───────────────────────────────────────


def test_import_never_opens_a_network_connection(tmp_path: Path) -> None:
    manager = SourceManager(tmp_path / "sources.db", SourcesConfig(enabled=True))
    url = f"https://127.0.0.1:9/hashlist#{COMPRESSED}"
    with (
        patch("socket.create_connection", side_effect=AssertionError("réseau interdit")),
        patch("socket.getaddrinfo", side_effect=AssertionError("DNS interdit")),
        patch("httpx.Client.send", side_effect=AssertionError("HTTP interdit")),
    ):
        result = manager.import_hashlist(
            url,
            source_url="http://192.168.1.1/private-list",
        )
        with pytest.raises(HashlistStoredError):
            manager.import_hashlist(
                "https://debridmediamanager.com/hashlist#id="
                "12345678-1234-1234-1234-123456789abc"
            )
    assert result["imported"] == 2
    assert len(manager.search_hashlist(info_hash=HASH_A)) == 1


def test_stored_list_is_reported_without_fetching_it(tmp_path: Path) -> None:
    manager = SourceManager(tmp_path / "sources.db", SourcesConfig(enabled=True))
    url = (
        "https://debridmediamanager.com/hashlist#id="
        "12345678-1234-1234-1234-123456789abc"
    )
    with patch("socket.create_connection", side_effect=AssertionError("réseau interdit")):
        with pytest.raises(HashlistStoredError) as caught:
            parse_hashlist(url)
    assert "12345678-1234-1234-1234-123456789abc" in caught.value.url


def test_parser_rejects_payload_before_decompression() -> None:
    with pytest.raises(HashlistError, match="trop volumineuse"):
        parse_hashlist("x" * (12 * 1024 * 1024 + 1))


def test_oversized_hashlist_request_body_is_a_413(tmp_path: Path) -> None:
    settings = Settings(
        db_path=tmp_path / "dowflow.db",
        sources_db_path=tmp_path / "sources.db",
        secret=b"a41-body-secret",
        config_path=tmp_path / "config.json",
    )
    app = create_app(settings, config_path=tmp_path / "config.json")
    with TestClient(app) as client:
        response = client.post(
            "/api/sources/hashlist",
            content=b"{" + b" " * (16 * 1024 * 1024 + 1),
            headers={"content-type": "application/json"},
        )
    assert response.status_code == 413


# ── 3. SQLite import and persistence ────────────────────────────────────


def test_store_uses_wal_and_a_bounded_busy_timeout(tmp_path: Path) -> None:
    store = SourceStore(tmp_path / "sources.db")
    with store._connect() as connection:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 10000


def test_import_is_idempotent_and_survives_a_new_store(tmp_path: Path) -> None:
    db = tmp_path / "sources.db"
    manager = SourceManager(db, SourcesConfig(enabled=True))
    first = manager.import_hashlist(COMPRESSED)
    assert first["parsed"] == 2
    assert first["imported"] == 2
    assert manager.store.stats()["hashlist_items"] == 2

    second = manager.import_hashlist(json.dumps(payload()))
    assert second["duplicates"] == 2
    assert manager.store.stats()["sources"] == 2
    assert manager.store.stats()["files"] == 2

    found = manager.search_hashlist(info_hash=HASH_A.upper())
    assert len(found) == 1
    assert found[0]["filename"] == "Big.Buck.Bunny.2008.1080p.mkv"
    assert found[0]["list_title"] == TITLE

    reopened = SourceManager(db, SourcesConfig(enabled=True))
    assert len(reopened.search_hashlist(info_hash=HASH_A)) == 1
    assert reopened.store.stats()["hashlist_items"] == 2


def test_reimport_modified_list_removes_stale_entries(tmp_path: Path) -> None:
    manager = SourceManager(tmp_path / "sources.db", SourcesConfig(enabled=True))
    first = json.dumps(payload())
    modified = json.dumps(
        {
            "title": TITLE,
            "torrents": [payload()["torrents"][0]],
        }
    )
    before = manager.import_hashlist(
        first, source_url="https://debridmediamanager.com/hashlist#v1"
    )
    after = manager.import_hashlist(
        modified, source_url="https://debridmediamanager.com/hashlist#v2"
    )
    assert before["list_key"] == after["list_key"]
    assert after["removed"] == 1
    assert manager.search_hashlist(info_hash=HASH_A)
    assert manager.search_hashlist(info_hash=HASH_B) == []
    assert manager.store.stats()["hashlist_items"] == 1
    assert manager.store.stats()["sources"] == 1


def test_deleting_a_list_removes_entries_after_restart(tmp_path: Path) -> None:
    db = tmp_path / "sources.db"
    manager = SourceManager(db, SourcesConfig(enabled=True))
    first = manager.import_hashlist(
        COMPRESSED, source_url="https://debridmediamanager.com/hashlist#one"
    )
    second = manager.import_hashlist(
        json.dumps(
            {
                "title": "Second",
                "torrents": [
                    {"filename": "other.mkv", "hash": HASH_C, "bytes": 1}
                ],
            }
        ),
        source_url="https://debridmediamanager.com/other#one",
    )
    assert len(manager.list_hashlists()) == 2
    deleted = manager.delete_hashlist(list_key=first["list_key"])
    assert deleted["deleted"] == 2
    reopened = SourceManager(db, SourcesConfig(enabled=True))
    assert reopened.search_hashlist(info_hash=HASH_A) == []
    assert reopened.search_hashlist(info_hash=HASH_B) == []
    assert reopened.search_hashlist(info_hash=HASH_C)
    assert reopened.list_hashlists() == [
        {
            "list_key": second["list_key"],
            "title": "Second",
            "source_url": "https://debridmediamanager.com/other",
            "count": 1,
        }
    ]


def test_old_a4_database_is_backfilled_with_list_memberships(tmp_path: Path) -> None:
    db = tmp_path / "sources.db"
    with closing(sqlite3.connect(db)) as connection:
        connection.execute(
            """
            CREATE TABLE dmm_hashlist (
                infohash TEXT PRIMARY KEY,
                filename TEXT NOT NULL DEFAULT '',
                bytes INTEGER NOT NULL DEFAULT 0,
                list_title TEXT NOT NULL DEFAULT '',
                source_url TEXT NOT NULL DEFAULT '',
                imdb_id TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                year INTEGER,
                season INTEGER,
                episode INTEGER,
                added_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        for info_hash, filename in ((HASH_A, "a.mkv"), (HASH_B, "b.mkv")):
            connection.execute(
                """
                INSERT INTO dmm_hashlist(
                    infohash, filename, bytes, list_title, source_url,
                    imdb_id, title, year, season, episode, added_at, updated_at
                ) VALUES (?, ?, 1, ?, ?, '', '', NULL, NULL, NULL, ?, ?)
                """,
                (
                    info_hash,
                    filename,
                    TITLE,
                    "",
                    time.time(),
                    time.time(),
                ),
            )
        connection.commit()

    manager = SourceManager(db, SourcesConfig(enabled=True))
    assert manager.store.list_hashlists()[0]["count"] == 2
    backups = list(tmp_path.glob("sources.db.bak-a41-*"))
    assert len(backups) == 1
    with closing(sqlite3.connect(backups[0])) as copy:
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert copy.execute("SELECT COUNT(*) FROM dmm_hashlist").fetchone()[0] == 2
    result = manager.import_hashlist(
        json.dumps(
            {
                "title": TITLE,
                "torrents": [
                    {"filename": "a.mkv", "hash": HASH_A, "bytes": 1}
                ],
            }
        ),
        source_url="https://debridmediamanager.com/hashlist#new",
    )
    assert result["removed"] == 1
    assert manager.search_hashlist(info_hash=HASH_A)
    assert manager.search_hashlist(info_hash=HASH_B) == []


def test_list_imported_with_a_url_can_be_deleted_by_title(tmp_path: Path) -> None:
    manager = SourceManager(tmp_path / "sources.db", SourcesConfig(enabled=True))
    manager.import_hashlist(
        COMPRESSED, source_url="https://debridmediamanager.com/hashlist#title"
    )
    result = manager.delete_hashlist(title=TITLE)
    assert result["deleted"] == 2
    assert manager.search_hashlist(info_hash=HASH_A) == []


def test_shared_hash_survives_until_its_last_list_is_deleted(tmp_path: Path) -> None:
    manager = SourceManager(tmp_path / "sources.db", SourcesConfig(enabled=True))
    first = manager.import_hashlist(
        json.dumps(
            {
                "title": "First",
                "torrents": [
                    {"filename": "a.mkv", "hash": HASH_A, "bytes": 1},
                    {"filename": "b.mkv", "hash": HASH_B, "bytes": 1},
                ],
            }
        ),
        source_url="https://example.test/first",
    )
    second = manager.import_hashlist(
        json.dumps(
            {
                "title": "Second",
                "torrents": [
                    {"filename": "a-copy.mkv", "hash": HASH_A, "bytes": 2},
                    {"filename": "c.mkv", "hash": HASH_C, "bytes": 1},
                ],
            }
        ),
        source_url="https://example.test/second",
    )
    manager.delete_hashlist(list_key=first["list_key"])
    assert manager.search_hashlist(info_hash=HASH_A)
    assert manager.search_hashlist(info_hash=HASH_B) == []
    manager.delete_hashlist(list_key=second["list_key"])
    assert manager.search_hashlist(info_hash=HASH_A) == []


def test_deleting_a_source_removes_its_hashlist_index(tmp_path: Path) -> None:
    manager = SourceManager(tmp_path / "sources.db", SourcesConfig(enabled=True))
    manager.import_hashlist(COMPRESSED)
    source = manager.list_sources(query="Big.Buck")[0]
    assert manager.delete_source(source["id"]) is True
    assert manager.search_hashlist(info_hash=HASH_A) == []


def test_imdb_lookup_is_available_after_an_identity_is_stored(tmp_path: Path) -> None:
    manager = SourceManager(
        tmp_path / "sources.db", SourcesConfig(enabled=True)
    )
    manager.import_hashlist(COMPRESSED)
    assert manager.search_hashlist(info_hash=HASH_A)[0]["imdb_id"] == ""
    assert manager.search_hashlist(imdb_id="tt1254207") == []

    assert manager.store.set_dmm_identity(
        HASH_A, "tt1254207", title="Big Buck Bunny", year=2008
    )
    found = manager.search_hashlist(imdb_id="tt1254207")
    assert len(found) == 1
    assert found[0]["infohash"] == HASH_A
    assert manager.store.stats()["hashlist_mapped"] == 1


def test_optional_dmm_identify_maps_hashes_and_never_exposes_the_key(
    tmp_path: Path,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.path == "/api/torrents/identify"
        assert request.headers["x-api-key"] == "dmm-secret"
        return httpx.Response(
            200,
            json={
                "identities": {
                    HASH_A: {
                        "imdbId": "tt1254207",
                        "title": "Big Buck Bunny",
                        "year": 2008,
                    }
                }
            },
        )

    manager = SourceManager(
        tmp_path / "sources.db",
        SourcesConfig(enabled=True, dmm_api_key="dmm-secret"),
    )
    manager.import_hashlist(COMPRESSED)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = manager.identify_hashlist(client=client)
    assert result["requested"] == 2
    assert result["identified"] == 1
    assert manager.search_hashlist(imdb_id="tt1254207")[0]["infohash"] == HASH_A
    assert "dmm-secret" not in json.dumps(manager.status())


def test_identify_errors_are_distinct_and_do_not_lose_imported_hashes(
    tmp_path: Path,
) -> None:
    manager = SourceManager(
        tmp_path / "sources.db",
        SourcesConfig(enabled=True, dmm_api_key="dmm-secret"),
    )
    manager.import_hashlist(COMPRESSED)

    cases = [
        (httpx.Response(401), "auth", 401),
        (httpx.Response(429), "rate_limit", 429),
        (httpx.Response(500), "http_error", 500),
        (httpx.Response(200, text="<html>"), "invalid_response", None),
        (httpx.Response(200, json={"wrong": []}), "invalid_response", None),
    ]
    for response, kind, status in cases:
        client = httpx.Client(
            transport=httpx.MockTransport(lambda request, value=response: value)
        )
        with pytest.raises(HashlistIdentifyError) as caught:
            manager.identify_hashlist(client=client)
        assert caught.value.kind == kind
        assert caught.value.status == status
        client.close()

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client = httpx.Client(transport=httpx.MockTransport(timeout))
    with pytest.raises(HashlistIdentifyError) as caught:
        manager.identify_hashlist(client=client)
    assert caught.value.kind == "timeout"
    client.close()
    assert manager.store.stats()["hashlist_items"] == 2


def test_parse_cache_expires_after_ttl(tmp_path: Path) -> None:
    manager = SourceManager(tmp_path / "sources.db", SourcesConfig(enabled=True))
    with patch(
        "dowflow_extension.sources.manager.parse_hashlist",
        wraps=parse_hashlist,
    ) as parser:
        manager.import_hashlist(COMPRESSED)
        manager.import_hashlist(COMPRESSED)
        assert parser.call_count == 1
        manager.HASHLIST_CACHE_TTL = 0.01
        manager.clear_hashlist_cache()
        manager.import_hashlist(COMPRESSED)
        assert parser.call_count == 2
        time.sleep(0.03)
        manager.import_hashlist(COMPRESSED)
        assert parser.call_count == 3


# ── 3. Engine and real worker ───────────────────────────────────────────


def _database(tmp_path: Path) -> tuple[Path, SourceStore]:
    db = tmp_path / "sources.db"
    store = SourceStore(db)
    store.import_hashlist_items(
        payload()["torrents"], list_title=TITLE
    )
    return db, store


@pytest.mark.skipif(BINARY is None, reason="binaire release mediafusion-worker absent")
def test_real_worker_reads_during_a_hashlist_write_transaction(tmp_path: Path) -> None:
    db, _store = _database(tmp_path)
    started = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []

    def writer() -> None:
        connection = sqlite3.connect(str(db), timeout=10)
        try:
            connection.execute("PRAGMA busy_timeout = 10000")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO dmm_hashlist(
                    infohash, filename, bytes, list_title, source_url, imdb_id,
                    title, year, season, episode, added_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, '', '', NULL, NULL, NULL, ?, ?)
                """,
                ("b" * 40, "pending.mkv", 1, TITLE, "", time.time(), time.time()),
            )
            started.set()
            release.wait(5)
            connection.rollback()
        except BaseException as exc:  # pragma: no cover - fails the assertion
            errors.append(exc)
        finally:
            connection.close()

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    assert started.wait(5)

    async def scenario():
        broker = SourceBroker(binary=BINARY, request_timeout=10)
        try:
            return await broker.request(
                {
                    "op": "search",
                    "source": "dmm_hashlist",
                    "db_path": str(db),
                    "info_hash": HASH_A,
                    "media_type": "movie",
                },
                timeout=5,
            )
        finally:
            await broker.aclose()

    try:
        result = run(scenario())
    finally:
        release.set()
        thread.join(timeout=5)
    assert errors == []
    assert result["ok"] is True
    assert len(result["streams"]) == 1


@pytest.mark.skipif(BINARY is None, reason="binaire release mediafusion-worker absent")
def test_real_worker_finds_hash_and_returns_empty_for_absent_hash(
    tmp_path: Path,
) -> None:
    db, _store = _database(tmp_path)

    async def scenario():
        broker = SourceBroker(binary=BINARY, request_timeout=10)
        engine = LocalSourceEngine(
            LocalSourcesConfig(enabled=True, dmm_hashlist_enabled=True),
            broker=broker,
            metadata_resolver=resolver,
            dmm_db_path=db,
        )
        try:
            found = await engine.fetch_streams("movie", f"hash:{HASH_A}")
            absent = await engine.fetch_streams(
                "movie", "hash:" + "a" * 40
            )
            return found, absent, dict(engine.source_statuses)
        finally:
            await engine.aclose()

    found, absent, statuses = run(scenario())
    assert len(found) == 1
    assert found[0]["infoHash"] == HASH_A
    assert found[0]["title"].startswith("Big.Buck.Bunny")
    assert absent == []
    assert statuses["dmm_hashlist"]["kind"] in {"ok", "empty"}


@pytest.mark.skipif(BINARY is None, reason="binaire release mediafusion-worker absent")
def test_real_worker_searches_by_imdb_and_rejects_an_invalid_hash(
    tmp_path: Path,
) -> None:
    db, store = _database(tmp_path)
    store.set_dmm_identity(HASH_A, "tt1254207", title="Big Buck Bunny", year=2008)

    async def scenario():
        broker = SourceBroker(binary=BINARY, request_timeout=10)
        engine = LocalSourceEngine(
            LocalSourcesConfig(enabled=True, dmm_hashlist_enabled=True),
            broker=broker,
            metadata_resolver=resolver,
            dmm_db_path=db,
        )
        try:
            found = await engine.fetch_streams("movie", "tt1254207")
            with pytest.raises(EngineError) as invalid:
                await engine.fetch_streams("movie", "hash:not-a-hash")
            return found, invalid.value.kind
        finally:
            await engine.aclose()

    found, invalid_kind = run(scenario())
    assert len(found) == 1
    assert found[0]["infoHash"] == HASH_A
    assert invalid_kind == "unsupported_id"


@pytest.mark.skipif(BINARY is None, reason="binaire release mediafusion-worker absent")
def test_real_worker_missing_database_is_distinct_from_empty(tmp_path: Path) -> None:
    async def scenario():
        broker = SourceBroker(binary=BINARY, request_timeout=10)
        engine = LocalSourceEngine(
            LocalSourcesConfig(enabled=True, dmm_hashlist_enabled=True),
            broker=broker,
            metadata_resolver=resolver,
            dmm_db_path=tmp_path / "absent.db",
        )
        try:
            with pytest.raises(EngineError) as caught:
                await engine.fetch_streams("movie", f"hash:{HASH_A}")
            return caught.value.kind
        finally:
            await engine.aclose()

    assert run(scenario()) == "missing_config"


@pytest.mark.skipif(BINARY is None, reason="binaire release mediafusion-worker absent")
def test_real_worker_corrupt_database_is_an_error_not_an_empty_result(
    tmp_path: Path,
) -> None:
    db = tmp_path / "sources.db"
    db.write_text("this is not sqlite", encoding="utf-8")

    async def scenario():
        broker = SourceBroker(binary=BINARY, request_timeout=10)
        engine = LocalSourceEngine(
            LocalSourcesConfig(enabled=True, dmm_hashlist_enabled=True),
            broker=broker,
            metadata_resolver=resolver,
            dmm_db_path=db,
        )
        try:
            with pytest.raises(EngineError) as caught:
                await engine.fetch_streams("movie", f"hash:{HASH_A}")
            return caught.value.kind
        finally:
            await engine.aclose()

    assert run(scenario()) in {"invalid_response", "missing_config"}


def test_disabled_dmm_never_starts_the_worker() -> None:
    broker = FakeBroker()
    engine = LocalSourceEngine(
        LocalSourcesConfig(enabled=True, dmm_hashlist_enabled=False),
        broker=broker,
    )
    with pytest.raises(EngineError) as caught:
        run(engine.fetch_streams("movie", f"hash:{HASH_A}"))
    assert caught.value.kind == "disabled"
    assert broker.calls == []


def test_dmm_failure_does_not_block_torrentio() -> None:
    broker = FakeBroker(
        {
            "dmm_hashlist": SourceBrokerError("délai dépassé", kind="timeout"),
            "torrentio": [stream(HASH_B, "other.mkv")],
        }
    )
    engine = LocalSourceEngine(
        LocalSourcesConfig(
            enabled=True,
            torrentio_enabled=True,
            dmm_hashlist_enabled=True,
        ),
        broker=broker,
        metadata_resolver=resolver,
    )
    streams = run(engine.fetch_streams("movie", "tt1254207"))
    assert [item["infoHash"] for item in streams] == [HASH_B]
    assert engine.source_statuses["dmm_hashlist"]["kind"] == "timeout"
    assert engine.source_statuses["torrentio"]["kind"] == "ok"


def test_same_hash_from_dmm_and_torrentio_is_deduplicated() -> None:
    broker = FakeBroker(
        {
            "dmm_hashlist": [stream(HASH_A, "same.mkv")],
            "torrentio": [stream(HASH_A, "same.mkv")],
        }
    )
    engine = LocalSourceEngine(
        LocalSourcesConfig(
            enabled=True,
            torrentio_enabled=True,
            dmm_hashlist_enabled=True,
        ),
        broker=broker,
        metadata_resolver=resolver,
    )
    streams = run(engine.fetch_streams("movie", "tt1254207"))
    assert len(streams) == 1
    assert streams[0]["infoHash"] == HASH_A


def test_hash_lookup_goes_through_unified_search() -> None:
    class Local(FakeBroker):
        pass

    broker = Local({"dmm_hashlist": [stream(HASH_A, "hash.mkv")]})
    engine = LocalSourceEngine(
        LocalSourcesConfig(enabled=True, dmm_hashlist_enabled=True),
        broker=broker,
    )
    registry = EngineRegistry({"local_sources": engine})
    result = run(
        UnifiedSearch(
            registry,
            PreferencesConfig(cache_enabled=False, overall_timeout=5.0),
        ).search("movie", f"hash:{HASH_A}")
    )
    assert len(result["streams"]) == 1
    assert result["streams"][0]["infoHash"] == HASH_A
    assert result["meta"]["sources"]["dmm_hashlist"]["kind"] == "ok"


# ── 5. Local API and UI ─────────────────────────────────────────────────


def test_api_lists_and_deletes_an_imported_hashlist(tmp_path: Path) -> None:
    settings = Settings(
        db_path=tmp_path / "dowflow.db",
        sources_db_path=tmp_path / "sources.db",
        secret=b"a41-list-secret",
        config_path=tmp_path / "config.json",
    )
    app = create_app(settings, config_path=tmp_path / "config.json")
    with TestClient(app) as client:
        configured = client.post(
            "/api/config",
            json={"sources": {"enabled": True}},
        )
        assert configured.status_code == 200
        imported = client.post(
            "/api/sources/hashlist",
            json={
                "text": COMPRESSED,
                "source_url": "https://debridmediamanager.com/hashlist#test",
            },
        )
        assert imported.status_code == 200, imported.text
        key = imported.json()["list_key"]
        assert key == "url:https://debridmediamanager.com/hashlist"

        listed = client.get("/api/sources/hashlist/lists")
        assert listed.status_code == 200
        assert listed.json()["lists"][0]["count"] == 2
        assert listed.json()["lists"][0]["list_key"] == key

        deleted = client.request(
            "DELETE", "/api/sources/hashlist", json={"list_key": key}
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] == 2
        assert client.get(f"/api/sources/hashlist/search?hash={HASH_A}").json()[
            "count"
        ] == 0


def test_dmm_key_is_not_exposed_by_config_status_errors_or_ui(tmp_path: Path) -> None:
    settings = Settings(
        db_path=tmp_path / "dowflow.db",
        sources_db_path=tmp_path / "sources.db",
        secret=b"a41-key-secret",
        config_path=tmp_path / "config.json",
    )
    app = create_app(settings, config_path=tmp_path / "config.json")
    with TestClient(app) as client:
        configured = client.post(
            "/api/config",
            json={
                "sources": {
                    "enabled": True,
                    "dmm_api_key": "dmm-secret",
                }
            },
        )
        assert configured.status_code == 200
        config = client.get("/api/config")
        status = client.get("/api/sources/status")
        page = client.get("/sources")
        identify = client.post(
            "/api/sources/hashlist/identify", json={"hashes": []}
        )
    for response in (configured, config, status, page, identify):
        assert response.status_code < 500
        assert "dmm-secret" not in response.text
    assert config.json()["sources"]["dmm_configured"] is True
    assert status.json()["dmm_configured"] is True


def test_config_and_backup_are_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config = ExtensionConfig(
        sources=SourcesConfig(enabled=True, dmm_api_key="dmm-secret")
    )
    save_extension_config(config, path)
    backup = save_extension_config(config, path)
    assert backup is not None
    assert backup.is_file()

    if os.name == "nt":
        for candidate in (path, backup):
            acl = subprocess.run(
                ["icacls", str(candidate)], capture_output=True, timeout=10
            ).stdout.decode("utf-8", "replace")
            assert "(I)" not in acl
    else:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600


def test_api_imports_searches_and_keeps_dmm_optional(tmp_path: Path) -> None:
    settings = Settings(
        db_path=tmp_path / "dowflow.db",
        sources_db_path=tmp_path / "sources.db",
        secret=b"a4-test-secret",
        config_path=tmp_path / "config.json",
    )
    app = create_app(settings, config_path=tmp_path / "config.json")
    with TestClient(app) as client:
        configured = client.post(
            "/api/config",
            json={
                "sources": {"enabled": True},
                "engines": {"local_sources": {"dmm_hashlist_enabled": True}},
            },
        )
        assert configured.status_code == 200
        assert configured.json()["engines"]["local_sources"][
            "dmm_hashlist_enabled"
        ] is True

        imported = client.post(
            "/api/sources/hashlist", json={"text": COMPRESSED}
        )
        assert imported.status_code == 200, imported.text
        assert imported.json()["imported"] == 2

        found = client.get(
            f"/api/sources/hashlist/search?hash={HASH_A}"
        )
        assert found.status_code == 200
        assert found.json()["count"] == 1
        assert found.json()["results"][0]["filename"].startswith("Big.Buck")

        # Without a DMM key the optional enrichment is a precise 400, not a
        # failed import and not a blocked hash lookup.
        identify = client.post("/api/sources/hashlist/identify", json={})
        assert identify.status_code == 400
        assert "clé API DMM" in identify.text

        page = client.get("/sources")
        assert page.status_code == 200
        assert "Hash lists DMM" in page.text
        assert "/api/sources/hashlist" in page.text
        assert "hashlist-lists" in page.text
        assert "Listes importées" in page.text

        # The existing user database is still never touched by A4.
        assert not (tmp_path / "dowflow.db").exists()
