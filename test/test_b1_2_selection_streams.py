"""B1.2: Source Manager selection -> LocalSourceEngine -> stream -> player.

The tests here are deliberately split:

* pure store/manager tests prove the persisted selection rules;
* engine tests prove the ``fileIdx`` precedence without any network;
* app tests exercise the real addon route (``/stream/...``) end to end with a
  temporary SQLite database and no remote engine.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.delivery import (
    EngineConfig,
    EnginesConfig,
    ExtensionConfig,
    SourcesConfig,
    save_extension_config,
)
from dowflow_extension.delivery.config import LocalSourcesConfig
from dowflow_extension.engines.local_sources import (
    FILE_IDX_DEFAULT,
    FILE_IDX_EPISODE,
    FILE_IDX_EXPLICIT,
    LocalSourceEngine,
)
from dowflow_extension.settings import Settings
from dowflow_extension.sources import SourceManager, SourceStore


def _bencode(value) -> bytes:
    if isinstance(value, bool):
        raise TypeError("bool is not bencode")
    if isinstance(value, int):
        return b"i" + str(value).encode("ascii") + b"e"
    if isinstance(value, str):
        value = value.encode("utf-8")
    if isinstance(value, bytes):
        return str(len(value)).encode("ascii") + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(_bencode(item) for item in value) + b"e"
    if isinstance(value, dict):
        entries = []
        for key in sorted(value):
            encoded = key.encode("utf-8") if isinstance(key, str) else key
            entries.append(_bencode(encoded) + _bencode(value[key]))
        return b"d" + b"".join(entries) + b"e"
    raise TypeError(type(value))


def _torrent(files: list[tuple[int, str]], *, name: str = "B1.2.Pack") -> bytes:
    info = {
        "name": name,
        "piece length": 16384,
        "pieces": b"\x00" * 20,
        "files": [{"length": size, "path": [path]} for size, path in files],
    }
    return _bencode({"announce": "http://127.0.0.1:51889/announce", "info": info})


PACK_FILES = [
    (512, "notes.txt"),
    (180000, "B1.2.Cible.S01E01.mp4"),
    (708, "B1.2.Cible.S01E01.srt"),
    (300000, "B1.2.Autre.S01E02.mp4"),
]


def _settings(root: Path) -> Settings:
    return Settings(
        db_path=root / "dowflow.db",
        sources_db_path=root / "sources.db",
        secret=b"b1-2-secret",
        config_path=root / "config.json",
    )


def _write_config(root: Path, *, dmm: bool = False) -> None:
    """Only the local engine is enabled: no Comet, no Keyless, no network."""
    save_extension_config(
        ExtensionConfig(
            sources=SourcesConfig(enabled=True),
            engines=EnginesConfig(
                comet=EngineConfig(enabled=False),
                keyless=EngineConfig(enabled=False),
                local_sources=LocalSourcesConfig(
                    enabled=True, dmm_hashlist_enabled=dmm
                ),
            ),
        ),
        root / "config.json",
    )


def _manager(tmp_path: Path) -> SourceManager:
    return SourceManager(tmp_path / "sources.db", SourcesConfig(enabled=True))


def test_selection_for_hash_prefers_explicit_then_automatic(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent(PACK_FILES))

    automatic = manager.selection_for_hash(source["infohash"])
    assert automatic is not None
    assert automatic["origin"] == "automatic"
    assert automatic["explicit"] is False
    # Largest video, exactly like the UI badge.
    assert automatic["file_index"] == 3
    assert automatic["selected"]["path"] == "B1.2.Autre.S01E02.mp4"
    assert automatic["metadata_source"] == "torrent"

    manager.select_file(source["id"], 1)
    explicit = manager.selection_for_hash(source["infohash"])
    assert explicit["origin"] == "explicit"
    assert explicit["explicit"] is True
    assert explicit["file_index"] == 1
    assert explicit["invalid"] is False
    assert explicit["selected"]["path"] == "B1.2.Cible.S01E01.mp4"

    # An unknown hash is simply absent, and an invalid one never raises.
    assert manager.selection_for_hash("f" * 40) is None
    assert manager.selection_for_hash("not-a-hash") is None


def test_selection_for_hash_reports_a_vanished_explicit_file(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent(PACK_FILES))
    manager.select_file(source["id"], 1)
    remaining = [
        file for file in manager.store.get_files(source["id"]) if file["index"] != 1
    ]
    manager.store.replace_files(source["id"], remaining, prune=True)

    selection = manager.selection_for_hash(source["infohash"])
    assert selection is not None
    assert selection["explicit"] is True
    assert selection["invalid"] is True
    assert selection["file_index"] is None
    assert selection["selected"] is None
    # The persisted choice is kept: it must not be rewritten by the refresh.
    assert manager.store.require_source(source["id"]).metadata["selected_file_index"] == 1


def _item(**overrides: Any) -> dict[str, Any]:
    item = {
        "info_hash": "a" * 40,
        "name": "B1.2.Pack",
        "files": [
            {"file_index": 0, "season_number": 1, "episode_number": 1},
            {"file_index": 3, "season_number": 1, "episode_number": 2},
        ],
    }
    item.update(overrides)
    return item


def _engine() -> LocalSourceEngine:
    return LocalSourceEngine(LocalSourcesConfig(enabled=True))


def test_engine_file_index_precedence_and_invalid_selection() -> None:
    engine = _engine()
    explicit = {"explicit": True, "file_index": 1, "invalid": False}
    season, episode = 1, 2

    # Explicit wins over the worker's episode match.
    assert engine._file_index(_item(), season, episode, explicit) == (1, FILE_IDX_EXPLICIT)
    # Without an explicit choice the worker's real episode index is kept.
    automatic = {"explicit": False, "file_index": 0, "invalid": False}
    assert engine._file_index(_item(), season, episode, automatic) == (3, FILE_IDX_EPISODE)
    # A worker whose files do not match the requested episode must not claim
    # an episode match for an unrelated index.
    assert engine._file_index(_item(), 2, 9, automatic) == (0, "worker:file")
    # A worker without files falls back to the Source Manager's automatic choice.
    assert engine._file_index({}, None, None, automatic) == (0, "source_manager:auto")
    # Historical behaviour is untouched when nothing is known.
    assert engine._file_index({}, None, None, None) == (0, FILE_IDX_DEFAULT)
    # A vanished explicit file must suppress the stream, never re-index it.
    vanished = {"explicit": True, "file_index": None, "invalid": True}
    assert engine._file_index(_item(), season, episode, vanished) is None
    assert engine._to_stream(
        _item(), source="dmm_hashlist", season=season, episode=episode, selection=vanished
    ) is None


def test_dmm_item_without_files_is_never_a_confirmed_video_index() -> None:
    engine = _engine()
    item = {"info_hash": "a" * 40, "name": "DMM legacy", "files": []}
    assert engine._file_index(item, None, None, None) == (0, FILE_IDX_DEFAULT)
    stream = engine._to_stream(
        item, source="dmm_hashlist", season=None, episode=None
    )
    assert stream is not None and stream["fileIdx"] == 0
    assert stream["behaviorHints"]["dowflowFileIdxConfirmed"] is False
    assert "non confirmé" in stream["title"]

    # Even a synthesized hash-list "file" row stays unconfirmed: index 0 is
    # not a real BEP-3 file, it is the only filename DMM stored.
    synthesized = {"info_hash": "a" * 40, "files": [{"file_index": 0}]}
    stream = engine._to_stream(
        synthesized, source="dmm_hashlist", season=None, episode=None
    )
    assert stream["behaviorHints"]["dowflowFileIdxConfirmed"] is False

    # A real index from a scraper's file list is confirmed.
    real = {"info_hash": "a" * 40, "files": [{"file_index": 4}]}
    stream = engine._to_stream(real, source="torrentio", season=None, episode=None)
    assert stream["fileIdx"] == 4
    assert stream["behaviorHints"]["dowflowFileIdxConfirmed"] is True

    # A Source Manager selection is confirmed by definition.
    selected = engine._to_stream(
        synthesized,
        source="dmm_hashlist",
        season=None,
        episode=None,
        selection={"explicit": True, "file_index": 4, "invalid": False},
    )
    assert selected["fileIdx"] == 4
    assert selected["behaviorHints"]["dowflowFileIdxConfirmed"] is True
    assert "non confirmé" not in selected["title"]


def test_a_failing_selection_lookup_never_breaks_a_search() -> None:
    engine = _engine()

    def broken(_info_hash: str):
        raise RuntimeError("source db unreadable")

    engine.set_selection_resolver(broken)
    lookup = engine._selection_lookup()
    assert lookup("a" * 40) is None
    stream = engine._to_stream(
        _item(), source="dmm_hashlist", season=None, episode=None,
        selection=lookup("a" * 40),
    )
    assert stream is not None and stream["fileIdx"] == 0


def test_engine_stream_keeps_info_hash_and_bep3_index() -> None:
    engine = _engine()
    selection = {"explicit": True, "file_index": 3, "invalid": False, "source_id": 7}
    stream = engine._to_stream(
        _item(), source="dmm_hashlist", season=1, episode=1, selection=selection
    )
    assert stream is not None
    assert stream["infoHash"] == "a" * 40
    assert stream["fileIdx"] == 3
    assert stream["behaviorHints"]["dowflowFileIdxSource"] == FILE_IDX_EXPLICIT
    assert stream["behaviorHints"]["dowflowFileIdxConfirmed"] is True
    assert stream["behaviorHints"]["dowflowSourceId"] == 7


def test_engine_serves_a_local_source_without_dmm_and_without_a_worker(
    tmp_path: Path,
) -> None:
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent(PACK_FILES))
    manager.select_file(source["id"], 1)
    engine = LocalSourceEngine(
        LocalSourcesConfig(enabled=True, dmm_hashlist_enabled=False)
    )
    engine.set_selection_resolver(manager.selection_for_hash)
    assert engine.enabled is True

    import asyncio

    streams = asyncio.run(engine.fetch_streams("movie", f"hash:{source['infohash']}"))
    assert len(streams) == 1
    stream = streams[0]
    assert stream["infoHash"] == source["infohash"]
    assert stream["fileIdx"] == 1
    assert stream["behaviorHints"]["dowflowFileIdxSource"] == FILE_IDX_EXPLICIT
    assert stream["behaviorHints"]["dowflowLocalSource"] is True
    assert stream["behaviorHints"]["dowflowFileIdxConfirmed"] is True
    assert engine.source_statuses["local_source"]["kind"] == "ok"


def _app(tmp_path: Path):
    _write_config(tmp_path)
    return create_app(_settings(tmp_path), config_path=tmp_path / "config.json")


def test_addon_stream_follows_the_persisted_selection(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        imported = client.post(
            "/api/sources/torrent", content=_torrent(PACK_FILES)
        )
        assert imported.status_code == 200
        source = imported.json()
        info_hash = source["infohash"]

        assert client.post(
            f"/api/sources/{source['id']}/select", json={"file_index": 1}
        ).status_code == 200

        first = client.get(f"/stream/movie/hash:{info_hash}.json")
        assert first.status_code == 200
        streams = first.json()["streams"]
        assert len(streams) == 1
        assert streams[0]["infoHash"] == info_hash
        assert streams[0]["fileIdx"] == 1
        assert streams[0]["behaviorHints"]["dowflowFileIdxSource"] == FILE_IDX_EXPLICIT

        # Changing the selection must change the next stream, cache included.
        assert client.post(
            f"/api/sources/{source['id']}/select", json={"file_index": 3}
        ).status_code == 200
        second = client.get(f"/stream/movie/hash:{info_hash}.json").json()["streams"]
        assert [stream["fileIdx"] for stream in second] == [3]

        # A selection whose file disappears produces no stream at all.
        remaining = [
            file
            for file in client.get(f"/api/sources/{source['id']}").json()["files"]
            if file["index"] != 3
        ]
        app.state.sources.store.replace_files(source["id"], remaining, prune=True)
        app.state.unified.clear_cache()
        third = client.get(f"/stream/movie/hash:{info_hash}.json").json()["streams"]
        assert third == []
        # And it did not silently fall back to another index.
        detail = client.get(f"/api/sources/{source['id']}").json()
        assert detail["selected"] is None


def test_second_import_of_the_same_hash_is_deduplicated(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    first = manager.add_torrent(_torrent(PACK_FILES))
    second = manager.add_torrent(_torrent(PACK_FILES))
    assert second["id"] == first["id"]
    assert second["created"] is False
    assert len(manager.store.get_files(first["id"])) == len(PACK_FILES)
    assert manager.hash_references(first["infohash"])["sources"] == 1


class _RecordingCache:
    def __init__(self) -> None:
        self.removed: list[str] = []

    def remove(self, infohash: str) -> dict[str, Any]:
        self.removed.append(infohash)
        return {"removed": True, "status": 200, "error": "", "url": ""}

    def close(self) -> None:
        pass


def test_delete_source_invalidates_the_engine_only_when_unreferenced(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path)
    cache = _RecordingCache()
    app.state.streaming_cache = cache
    with TestClient(app) as client:
        first = client.post("/api/sources/torrent", content=_torrent(PACK_FILES)).json()
        response = client.delete(f"/api/sources/{first['id']}")
        assert response.status_code == 200
        payload = response.json()
        assert payload["deleted"] is True
        assert payload["stream_cache"]["reason"] == "unreferenced"
        assert cache.removed == [first["infohash"]]

        # A hash that also belongs to an imported DMM list is removed from
        # that index with its source (B1 contract), so the engine may go too.
        second = client.post(
            "/api/sources/torrent", content=_torrent(PACK_FILES, name="B1.2.Keep")
        ).json()
        app.state.sources.store.import_hashlist_items(
            [
                {
                    "hash": second["infohash"],
                    "filename": "B1.2.Keep.mkv",
                    "bytes": 123,
                }
            ],
            list_title="B1.2 list",
            list_key="title:b1.2-list",
        )
        response = client.delete(f"/api/sources/{second['id']}")
        assert response.status_code == 200
        payload = response.json()
        assert payload["stream_cache"]["reason"] == "unreferenced"
        assert cache.removed == [first["infohash"], second["infohash"]]
        assert payload["stream_cache"]["references"] == {
            "sources": 0,
            "hashlist": 0,
            "hashlist_memberships": 0,
        }
        assert app.state.sources.search_hashlist(info_hash=second["infohash"]) == []


class _FakeManager:
    def __init__(self, references: dict[str, int]) -> None:
        self.references = references

    def hash_references(self, infohash: str) -> dict[str, int]:
        return dict(self.references)


def test_invalidation_guard_keeps_a_shared_engine(tmp_path: Path) -> None:
    from dowflow_extension.sources.streaming import invalidate_stream_engine

    cache = _RecordingCache()
    manager = _FakeManager({"sources": 1, "hashlist": 0, "hashlist_memberships": 0})
    result = invalidate_stream_engine(manager, cache, "c" * 40)
    assert result["removed"] is False
    assert result["reason"] == "still_referenced"
    assert cache.removed == []

    manager = _FakeManager({"sources": 0, "hashlist": 1, "hashlist_memberships": 1})
    result = invalidate_stream_engine(manager, cache, "c" * 40)
    assert result["reason"] == "still_referenced"
    assert cache.removed == []

    manager = _FakeManager({"sources": 0, "hashlist": 0, "hashlist_memberships": 0})
    result = invalidate_stream_engine(manager, cache, "c" * 40)
    assert result["removed"] is True
    assert cache.removed == ["c" * 40]


def test_streaming_cache_refuses_an_invalid_hash_and_an_offline_server() -> None:
    from dowflow_extension.sources.streaming import StreamingEngineCache

    cache = StreamingEngineCache("http://127.0.0.1:9", timeout=0.5)
    assert cache.remove("not-a-hash")["removed"] is False
    offline = cache.remove("d" * 40)
    assert offline["removed"] is False
    assert "injoignable" in offline["error"]
    cache.close()


def test_delete_unknown_source_is_a_clean_404(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        response = client.delete("/api/sources/999")
        assert response.status_code == 404
        assert response.json()["detail"] == "source introuvable"


def test_selection_resolver_is_attached_to_the_real_engine(tmp_path: Path) -> None:
    app = _app(tmp_path)
    engine = app.state.engines.get("local_sources")
    assert engine is not None
    assert engine.selection_configured is True


def test_config_save_keeps_the_selection_bridge(tmp_path: Path) -> None:
    app = _app(tmp_path)
    with TestClient(app) as client:
        before = app.state.engines.get("local_sources")
        assert before.selection_configured is True
        response = client.post(
            "/api/config", json={"engines": {"local_sources": {"enabled": True}}}
        )
        assert response.status_code == 200
        after = app.state.engines.get("local_sources")
        assert after is not before
        assert after.selection_configured is True


def test_store_reference_counts_include_hashlists(tmp_path: Path) -> None:
    store = SourceStore(tmp_path / "sources.db")
    source, _ = store.add_source(
        "b" * 40, f"magnet:?xt=urn:btih:{'b' * 40}"
    )
    assert store.hash_references(source.infohash) == {
        "sources": 1,
        "hashlist": 0,
        "hashlist_memberships": 0,
    }
    store.import_hashlist_items(
        [{"hash": source.infohash, "filename": "x.mkv", "bytes": 1}],
        list_title="List",
        list_key="title:list",
    )
    references = store.hash_references(source.infohash)
    assert references["hashlist_memberships"] == 1
    assert references["hashlist"] == 1


@pytest.mark.parametrize("index", [-1, 99, "x"])
def test_invalid_index_is_refused_without_touching_the_stream(
    tmp_path: Path, index
) -> None:
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent(PACK_FILES))
    with pytest.raises(Exception):
        manager.select_file(source["id"], index)
    selection = manager.selection_for_hash(source["infohash"])
    assert selection is not None and selection["invalid"] is False
    assert selection["file_index"] == 3
