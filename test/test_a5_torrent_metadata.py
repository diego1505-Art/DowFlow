"""A5: local metainfo, BEP-9 persistence and file selection.

The BEP-9 wire path itself is exercised by the Rust integration test with a
loopback peer.  These tests cover the Python parser, the Source Manager
boundary and the local HTTP route with a structured fake worker answer.
"""

from __future__ import annotations

import hashlib
import socket
import tempfile
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.delivery import (
    EnginesConfig,
    ExtensionConfig,
    SourcesConfig,
    save_extension_config,
)
from dowflow_extension.delivery.config import LocalSourcesConfig
from dowflow_extension.settings import Settings
from dowflow_extension.sources import SourceManager, SourceValidationError
from dowflow_extension.sources.torrents import (
    TorrentFile,
    TorrentParseError,
    is_video_path,
    parse_torrent_metadata,
    select_torrent_file,
)
from dowflow_extension.worker.broker import SourceBroker, find_worker_binary

ROOT = Path(__file__).resolve().parent.parent
BINARY = find_worker_binary(ROOT)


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


def _multi_torrent() -> tuple[bytes, dict]:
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
    payload = {
        "announce": "https://tracker.example/announce",
        "announce-list": [
            ["https://tracker.example/announce"],
            ["udp://tracker.example:80/announce"],
        ],
        "info": info,
    }
    return _bencode(payload), info


def _fake_metadata(info_hash: str) -> dict:
    return {
        "ok": True,
        "source": "torrent_metadata",
        "metadata": {
            "info_hash": info_hash,
            "name": "Show.S01.1080p",
            "total_size": 350,
            "files": [
                {
                    "file_index": 0,
                    "path": "Show.S01E01.mkv",
                    "size": 100,
                    "is_video": True,
                },
                {
                    "file_index": 1,
                    "path": "Show.S01E02.mkv",
                    "size": 200,
                    "is_video": True,
                },
                {
                    "file_index": 2,
                    "path": "notes.txt",
                    "size": 50,
                    "is_video": False,
                },
            ],
            "selected": {"file_index": 1, "reason": "largest_video"},
        },
    }


def _read_message(stream: socket.socket) -> bytes:
    header = stream.recv(4)
    if len(header) != 4:
        raise EOFError("peer header")
    length = int.from_bytes(header, "big")
    body = bytearray()
    while len(body) < length:
        chunk = stream.recv(length - len(body))
        if not chunk:
            raise EOFError("peer body")
        body.extend(chunk)
    return bytes(body)


def _write_message(stream: socket.socket, payload: bytes) -> None:
    stream.sendall(len(payload).to_bytes(4, "big") + payload)


def _serve_bep9_peer(info: bytes, infohash: bytes) -> tuple[str, threading.Thread]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    address = f"127.0.0.1:{listener.getsockname()[1]}"

    def peer() -> None:
        try:
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(8)
                handshake = b""
                while len(handshake) < 68:
                    handshake += connection.recv(68 - len(handshake))
                assert handshake[28:48] == infohash
                response = bytearray(68)
                response[0] = 19
                response[1:20] = b"BitTorrent protocol"
                response[25] = 0x10
                response[28:48] = infohash
                response[48:68] = b"-DF-PY-FIXTURE-PEER\x00"[:20].ljust(20, b"\x00")
                connection.sendall(response)
                _read_message(connection)  # client extension handshake
                extension = _bencode(
                    {"m": {"ut_metadata": 1}, "metadata_size": len(info)}
                )
                _write_message(connection, b"\x14\x00" + extension)
                pieces = (len(info) + 16 * 1024 - 1) // (16 * 1024)
                for _ in range(pieces):
                    _read_message(connection)
                for piece in range(pieces):
                    start = piece * 16 * 1024
                    chunk = info[start : start + 16 * 1024]
                    header = _bencode(
                        {
                            "msg_type": 1,
                            "piece": piece,
                            "total_size": len(info),
                        }
                    )
                    _write_message(connection, b"\x14\x01" + header + chunk)
        finally:
            listener.close()

    thread = threading.Thread(target=peer, daemon=True)
    thread.start()
    return address, thread


def test_metainfo_keeps_original_indexes_paths_sizes_and_trackers() -> None:
    data, info = _multi_torrent()
    metadata = parse_torrent_metadata(data)
    assert metadata.infohash == hashlib.sha1(_bencode(info)).hexdigest()
    assert metadata.name == "Show.S01.1080p"
    assert metadata.total_size == 350
    assert [file.index for file in metadata.files] == [0, 1, 2]
    assert metadata.files[1].path == "Show.S01E02.mkv"
    assert metadata.files[1].size_bytes == 200
    assert metadata.files[1].is_video is True
    assert metadata.files[2].is_video is False
    assert metadata.trackers == (
        "https://tracker.example/announce",
        "udp://tracker.example:80/announce",
    )
    assert metadata.magnet_uri.startswith("magnet:?xt=urn:btih:")


def test_metainfo_rejects_trailing_duplicate_and_invalid_structures() -> None:
    data, _ = _multi_torrent()
    with pytest.raises(TorrentParseError):
        parse_torrent_metadata(data + b"x")

    info = _bencode({"length": 12, "name": "x.mkv"})
    with pytest.raises(TorrentParseError):
        parse_torrent_metadata(b"d4:info" + info + b"4:info" + info + b"e")

    with pytest.raises(TorrentParseError):
        parse_torrent_metadata(_bencode({"info": {"name": "x", "pieces": b""}}))
    with pytest.raises(TorrentParseError):
        parse_torrent_metadata(
            _bencode(
                {
                    "info": {
                        "name": "x",
                        "files": "not-a-list",
                        "pieces": b"",
                        "piece length": 1,
                    }
                }
            )
        )
    with pytest.raises(TorrentParseError):
        parse_torrent_metadata(b"d4:infod4:name1:xe4:name1:yee")


def test_selection_never_picks_a_subtitle_and_uses_original_index() -> None:
    files = [
        TorrentFile(0, "Pack/Show.S01E01.mkv", 100, is_video_path("a.mkv")),
        TorrentFile(1, "Pack/Show.S01E02.mkv", 200, is_video_path("a.mkv")),
        TorrentFile(2, "Pack/notes.nfo", 10_000, is_video_path("a.nfo")),
        TorrentFile(3, "Pack/Show.S01E02.srt", 5, is_video_path("a.srt")),
    ]
    episode = select_torrent_file(files, season=1, episode=2)
    assert episode is not None
    assert episode["index"] == 1
    assert episode["reason"] == "season_episode"

    explicit = select_torrent_file(files, file_index=0)
    assert explicit is not None and explicit["index"] == 0
    assert explicit["reason"] == "requested"

    fallback = select_torrent_file(files, file_index=99)
    assert fallback is not None and fallback["index"] == 1
    assert fallback["reason"] == "largest_video"

    assert select_torrent_file([TorrentFile(0, "readme.txt", 2, False)]) is None


def test_manager_persists_physical_files_and_metadata_is_atomic() -> None:
    data, _ = _multi_torrent()
    with tempfile.TemporaryDirectory() as tmp:
        manager = SourceManager(
            Path(tmp) / "sources.db", SourcesConfig(enabled=True)
        )
        source = manager.add_torrent(data)
        assert source["created"] is True
        assert len(source["files"]) == 3
        assert source["size_bytes"] == 350
        assert source["metadata"]["metadata_source"] == "torrent"

        before = manager.get_source(source["id"])
        with pytest.raises(SourceValidationError):
            manager.apply_metadata(
                source["id"],
                {
                    "ok": True,
                    "metadata": {
                        "info_hash": "f" * 40,
                        "files": before["files"],
                    },
                },
            )
        assert manager.get_source(source["id"])["files"] == before["files"]

        with pytest.raises(SourceValidationError):
            manager.apply_metadata(
                source["id"],
                {"ok": True, "metadata": {"files": []}},
            )
        assert manager.get_source(source["id"])["files"] == before["files"]


def test_metadata_route_uses_engine_answer_only_after_validation() -> None:
    data, _ = _multi_torrent()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        save_extension_config(
            ExtensionConfig(
                sources=SourcesConfig(enabled=True),
                engines=EnginesConfig(
                    local_sources=LocalSourcesConfig(enabled=True)
                ),
            ),
            root / "config.json",
        )
        settings = Settings(
            db_path=root / "dowflow.db",
            sources_db_path=root / "sources.db",
            secret=b"test-secret",
            config_path=root / "config.json",
        )
        app = create_app(settings, config_path=root / "config.json")
        client = TestClient(app)
        imported = client.post(
            "/api/sources/torrent",
            content=data,
            headers={"Content-Type": "application/x-bittorrent"},
        )
        assert imported.status_code == 200
        source_id = imported.json()["id"]
        page = client.get("/sources")
        assert page.status_code == 200
        assert 'data-action="metadata"' in page.text

        calls: list[dict] = []
        engine = app.state.engines.get("local_sources")

        async def fake_resolve(info_hash, **kwargs):
            calls.append({"info_hash": info_hash, **kwargs})
            return _fake_metadata(info_hash)

        engine.resolve_metadata = fake_resolve
        response = client.post(
            f"/api/sources/{source_id}/metadata",
            json={"season": 1, "episode": 2},
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["selected"]["index"] == 1
        assert len(payload["files"]) == 3
        assert calls == [
            {
                "info_hash": imported.json()["infohash"],
                "season": 1,
                "episode": 2,
                "filename": "",
                "file_index": None,
            }
        ]

        detail = client.get(f"/api/sources/{source_id}").json()
        assert detail["size_bytes"] == 350
        assert len(detail["files"]) == 3
        assert detail["files"][0]["path"] == "Show.S01E01.mkv"


@pytest.mark.skipif(BINARY is None, reason="binaire release mediafusion-worker absent")
def test_real_worker_bep9_fixture_over_the_broker_pipe() -> None:
    import asyncio

    info = _bencode(
        {
            "name": "Show.S01.1080p",
            "piece length": 16384,
            "pieces": b"\x00" * 20,
            "files": [
                {"length": 100, "path": ["Show.S01E01.mkv"]},
                {"length": 200, "path": ["Show.S01E02.mkv"]},
                {"length": 50, "path": ["notes.txt"]},
            ],
        }
    )
    infohash = hashlib.sha1(info).digest()
    address, thread = _serve_bep9_peer(info, infohash)

    async def scenario():
        broker = SourceBroker(binary=BINARY, request_timeout=15)
        try:
            return await broker.request(
                {
                    "op": "metadata",
                    "info_hash": infohash.hex(),
                    "peers": [address],
                    "season": 1,
                    "episode": 2,
                    "timeout_ms": 5_000,
                },
                timeout=10,
            )
        finally:
            await broker.aclose()

    answer = asyncio.run(scenario())
    thread.join(timeout=8)
    assert answer["ok"] is True, answer
    metadata = answer["metadata"]
    assert metadata["info_hash"] == infohash.hex()
    assert len(metadata["files"]) == 3
    assert metadata["files"][1]["file_index"] == 1
    assert metadata["files"][1]["size"] == 200
    assert metadata["selected"]["file_index"] == 1


def test_engine_metadata_request_is_independent_from_scrapers() -> None:
    import asyncio

    from dowflow_extension.engines.local_sources import LocalSourceEngine

    class Broker:
        def __init__(self) -> None:
            self.calls: list[dict] = []
            self.closed = False

        async def request(self, payload, *, timeout=None):
            self.calls.append({**payload, "_timeout": timeout})
            return {"ok": True, "metadata": {"files": []}}

        async def aclose(self):
            self.closed = True

    broker = Broker()
    engine = LocalSourceEngine(
        LocalSourcesConfig(enabled=True, timeout=12.0),
        broker=broker,
    )

    async def scenario():
        answer = await engine.resolve_metadata(
            "a" * 40,
            season=2,
            episode=4,
            filename="episode.mkv",
            file_index=3,
        )
        await engine.aclose()
        return answer

    answer = asyncio.run(scenario())
    assert answer["ok"] is True
    call = broker.calls[0]
    assert call["op"] == "metadata"
    assert call["info_hash"] == "a" * 40
    assert call["season"] == 2
    assert call["episode"] == 4
    assert call["filename"] == "episode.mkv"
    assert call["file_index"] == 3
    assert call["timeout_ms"] == 12_000
    assert broker.closed is True
