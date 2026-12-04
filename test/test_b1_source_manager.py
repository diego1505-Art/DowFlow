"""B1: Source Manager coherence, persistence and shared hash lifecycle."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.delivery import ExtensionConfig, SourcesConfig, save_extension_config
from dowflow_extension.settings import Settings
from dowflow_extension.sources import SourceManager, SourceNotFound, SourceStore


HASH_A = "0123456789abcdef0123456789abcdef01234567"
HASH_B = "89abcdef0123456789abcdef0123456789abcdef"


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


def _multi_torrent() -> bytes:
    info = {
        "name": "Show.S01.1080p",
        "piece length": 16384,
        "pieces": b"\x00" * 20,
        "files": [
            {"length": 100, "path": ["Show.S01E01.mkv"]},
            {"length": 200, "path": ["Show.S01E02.mkv"]},
            {"length": 50, "path": ["notes.txt"]},
        ],
    }
    return _bencode({"announce": "https://tracker.test/announce", "info": info})


def _settings(root: Path) -> Settings:
    return Settings(
        db_path=root / "dowflow.db",
        sources_db_path=root / "sources.db",
        secret=b"b1-secret",
        config_path=root / "config.json",
    )


def _enabled_config(root: Path) -> None:
    save_extension_config(
        ExtensionConfig(sources=SourcesConfig(enabled=True)), root / "config.json"
    )


def test_source_detail_exposes_files_selected_and_collections(tmp_path: Path) -> None:
    manager = SourceManager(tmp_path / "sources.db", SourcesConfig(enabled=True))
    source = manager.add_torrent(_multi_torrent())
    collection, _ = manager.create_collection("Watchlist")
    assert manager.add_to_collection(collection["id"], source["id"])

    detail = manager.get_source(source["id"])
    assert [file["index"] for file in detail["files"]] == [0, 1, 2]
    assert detail["selected"]["index"] == 1
    assert detail["selected"]["reason"] == "largest_video"
    assert [item["name"] for item in detail["collections"]] == ["Watchlist"]


def test_api_combines_search_and_collection_and_page_has_controls(
    tmp_path: Path,
) -> None:
    _enabled_config(tmp_path)
    app = create_app(_settings(tmp_path), config_path=tmp_path / "config.json")
    client = TestClient(app)
    alpha = client.post(
        "/api/sources", json={"text": f"magnet:?xt=urn:btih:{HASH_A}&dn=Alpha+Film"}
    )
    beta = client.post(
        "/api/sources", json={"text": f"magnet:?xt=urn:btih:{HASH_B}&dn=Beta+Film"}
    )
    assert alpha.status_code == 200 and beta.status_code == 200
    alpha_id = alpha.json()["added"][0]["id"]

    collection = client.post("/api/collections", json={"name": "Queue"})
    collection_id = collection.json()["collection"]["id"]
    assert client.post(
        f"/api/collections/{collection_id}/sources", json={"source_id": alpha_id}
    ).status_code == 200

    combined = client.get(
        "/api/sources", params={"q": "Alpha", "collection_id": collection_id}
    )
    assert combined.status_code == 200
    assert [item["id"] for item in combined.json()["sources"]] == [alpha_id]
    assert client.get("/api/sources", params={"collection_id": collection_id}).json()[
        "sources"
    ][0]["display_name"] == "Alpha Film"

    detail = client.get(f"/api/sources/{alpha_id}")
    assert detail.status_code == 200
    assert detail.json()["collections"][0]["id"] == collection_id
    page = client.get("/sources")
    assert page.status_code == 200
    for marker in ('id="source-search"', 'id="collection-target"', 'data-action="details"', 'data-action="metadata"'):
        assert marker in page.text


def test_deleting_a_source_removes_a_shared_hashlist_index(tmp_path: Path) -> None:
    manager = SourceManager(tmp_path / "sources.db", SourcesConfig(enabled=True))
    manager.add_text(f"magnet:?xt=urn:btih:{HASH_A}&dn=Shared")
    manager.import_hashlist(
        json.dumps(
            {
                "title": "Shared list",
                "torrents": [{"filename": "shared.mkv", "hash": HASH_A, "bytes": 1}],
            }
        )
    )
    source = manager.list_sources(query="Shared")[0]
    assert manager.search_hashlist(info_hash=HASH_A)
    assert manager.delete_source(source["id"])
    assert manager.search_hashlist(info_hash=HASH_A) == []


def test_files_collections_and_links_survive_an_app_restart(tmp_path: Path) -> None:
    _enabled_config(tmp_path)
    settings = _settings(tmp_path)
    first = create_app(settings, config_path=tmp_path / "config.json")
    with TestClient(first) as client:
        imported = client.post(
            "/api/sources/torrent",
            content=_multi_torrent(),
            headers={"Content-Type": "application/x-bittorrent"},
        )
        assert imported.status_code == 200
        source_id = imported.json()["id"]
        collection = client.post("/api/collections", json={"name": "Persistent"})
        collection_id = collection.json()["collection"]["id"]
        assert client.post(
            f"/api/collections/{collection_id}/sources",
            json={"source_id": source_id},
        ).status_code == 200
        client.app.state.sources.store.save_links(
            source_id,
            "realdebrid",
            [{"index": 1, "url": "https://cdn.test/show.mkv", "size_bytes": 200}],
        )

    second = create_app(settings, config_path=tmp_path / "config.json")
    with TestClient(second) as client:
        detail = client.get(f"/api/sources/{source_id}").json()
    assert len(detail["files"]) == 3
    assert detail["selected"]["index"] == 1
    assert detail["collections"][0]["name"] == "Persistent"
    assert detail["links"][0]["url"] == "https://cdn.test/show.mkv"


def test_explicit_file_selection_is_bep3_bound_and_survives_restart(
    tmp_path: Path,
) -> None:
    _enabled_config(tmp_path)
    settings = _settings(tmp_path)
    first = create_app(settings, config_path=tmp_path / "config.json")
    with TestClient(first) as client:
        imported = client.post(
            "/api/sources/torrent",
            content=_multi_torrent(),
            headers={"Content-Type": "application/x-bittorrent"},
        )
        assert imported.status_code == 200
        source_id = imported.json()["id"]
        selected = client.post(
            f"/api/sources/{source_id}/select", json={"file_index": 0}
        )
        assert selected.status_code == 200
        assert selected.json()["selected"]["index"] == 0
        assert selected.json()["selected"]["reason"] == "requested"
        non_video = client.post(
            f"/api/sources/{source_id}/select", json={"file_index": 2}
        )
        assert non_video.status_code == 400
        missing = client.post(
            f"/api/sources/{source_id}/select", json={"file_index": 99}
        )
        assert missing.status_code == 400

    second = create_app(settings, config_path=tmp_path / "config.json")
    with TestClient(second) as client:
        detail = client.get(f"/api/sources/{source_id}").json()
    assert detail["selected"]["index"] == 0
    assert detail["selected"]["path"] == "Show.S01E01.mkv"
    assert detail["metadata"]["selected_file_index"] == 0


def test_missing_explicit_selection_does_not_silently_switch_episode(
    tmp_path: Path,
) -> None:
    manager = SourceManager(tmp_path / "sources.db", SourcesConfig(enabled=True))
    source = manager.add_torrent(_multi_torrent())
    manager.select_file(source["id"], 0)
    remaining = [
        file for file in manager.store.get_files(source["id"]) if file["index"] != 0
    ]
    manager.store.replace_files(source["id"], remaining, prune=True)
    detail = manager.get_source(source["id"])
    assert detail["selected"] is None
    assert detail["metadata"]["selected_file_index"] == 0


def test_collection_write_after_source_delete_is_not_a_foreign_key_error(
    tmp_path: Path,
) -> None:
    store = SourceStore(tmp_path / "sources.db")
    source, _ = store.add_source(HASH_A, f"magnet:?xt=urn:btih:{HASH_A}")
    collection, _ = store.create_collection("After delete")
    assert store.delete_source(source.id)
    with pytest.raises(SourceNotFound):
        store.add_to_collection(collection["id"], source.id)

    with sqlite3.connect(tmp_path / "sources.db") as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
