"""M4 checks that do not require a Debrid account or Docker."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.delivery import ExtensionConfig, SourcesConfig, save_extension_config
from dowflow_extension.settings import Settings
from dowflow_extension.sources import SourceManager
from dowflow_extension.sources.torrents import (
    TorrentParseError,
    parse_torrent_bytes,
)


def _bencode(value) -> bytes:
    if isinstance(value, bool):
        raise TypeError("bool is not a bencode value")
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
            encoded_key = key.encode("utf-8") if isinstance(key, str) else key
            entries.append(_bencode(encoded_key) + _bencode(value[key]))
        return b"d" + b"".join(entries) + b"e"
    raise TypeError(type(value))


def _torrent() -> tuple[bytes, dict]:
    info = {
        "name": "The.Kid.1921.1080p.mkv",
        "piece length": 16384,
        "pieces": b"\x00" * 20,
        "length": 123456,
    }
    payload = {
        "announce": "https://tracker.example/announce",
        "announce-list": [["https://tracker.example/announce"]],
        "info": info,
    }
    return _bencode(payload), info


def test_parse_torrent_bytes_hashes_the_exact_info_dictionary() -> None:
    data, info = _torrent()
    parsed = parse_torrent_bytes(data)
    assert parsed.hash == hashlib.sha1(_bencode(info)).hexdigest()
    assert parsed.display_name == "The.Kid.1921.1080p.mkv"
    assert parsed.trackers == ("https://tracker.example/announce",)
    assert parsed.source.startswith("magnet:?xt=urn:btih:")
    assert "dn=The.Kid.1921.1080p.mkv" in parsed.source


def test_parse_torrent_rejects_truncated_and_non_dict_input() -> None:
    data, _ = _torrent()
    with pytest.raises(TorrentParseError):
        parse_torrent_bytes(data[:20])
    with pytest.raises(TorrentParseError):
        parse_torrent_bytes(b"not-a-torrent")


def test_torrent_import_deduplicates_and_searches_file_names() -> None:
    data, _ = _torrent()
    with tempfile.TemporaryDirectory() as tmp:
        manager = SourceManager(
            Path(tmp) / "sources.db",
            SourcesConfig(enabled=True),
        )
        first = manager.add_torrent(data)
        second = manager.add_torrent(data)
        assert first["created"] is True
        assert second["created"] is False
        assert first["id"] == second["id"]
        assert manager.store.stats()["sources"] == 1

        manager.store.replace_files(
            first["id"],
            [{"index": 0, "path": "Season 1/The.Kid.mkv", "size_bytes": 1}],
        )
        assert manager.list_sources(query="Season 1")[0]["id"] == first["id"]
        assert manager.list_sources(query="Kid.mkv")[0]["id"] == first["id"]


def test_torrent_upload_api_and_source_page_expose_the_file_input() -> None:
    data, _ = _torrent()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        save_extension_config(
            ExtensionConfig(sources=SourcesConfig(enabled=True)),
            root / "config.json",
        )
        settings = Settings(
            db_path=root / "dowflow.db",
            sources_db_path=root / "sources.db",
            secret=b"test-secret",
            config_path=root / "config.json",
        )
        client = TestClient(create_app(settings, config_path=root / "config.json"))
        first = client.post(
            "/api/sources/torrent",
            content=data,
            headers={"Content-Type": "application/x-bittorrent"},
        )
        assert first.status_code == 200
        assert first.json()["created"] is True
        second = client.post(
            "/api/sources/torrent",
            content=data,
            headers={"Content-Type": "application/x-bittorrent"},
        )
        assert second.status_code == 200
        assert second.json()["created"] is False
        page = client.get("/sources")
        assert page.status_code == 200
        assert 'id="import-file"' in page.text
