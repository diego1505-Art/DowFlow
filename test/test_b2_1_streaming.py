"""B2.1a.3/B2.1a.4: Debrid URLs in LocalSourceEngine and HTTP playback.

The HTTP server below is a local test double.  It verifies the contract a
Stremio player relies on (Range/206, redirects, headers, 403/404/410); it is
not a Stremio runtime, and the report says so explicitly.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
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
from dowflow_extension.engines.local_sources import LocalSourceEngine
from dowflow_extension.settings import Settings
from dowflow_extension.sources import SourceManager
from dowflow_extension.sources.providers import (
    STATE_DOWNLOADED,
    STATE_READY,
    ProviderFile,
    ProviderSnapshot,
    ResolvedFile,
)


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


def _torrent(files, *, name: str = "B2.1a.Stream") -> bytes:
    info = {
        "name": name,
        "piece length": 16384,
        "pieces": b"\x00" * 20,
        "files": [{"length": size, "path": path.split("/")} for size, path in files],
    }
    return _bencode({"announce": "http://127.0.0.1:9/announce", "info": info})


class FakeProvider:
    stepwise = True
    name = "realdebrid"

    def __init__(self, url: str = "https://cdn.test/film.mkv") -> None:
        self.url = url
        self.calls: list[str] = []

    def add_magnet(self, magnet: str) -> str:
        self.calls.append("add")
        return "T1"

    def snapshot(self, provider_id: str) -> ProviderSnapshot:
        self.calls.append("snapshot")
        return ProviderSnapshot(
            STATE_DOWNLOADED,
            provider_id,
            (ProviderFile("rd-1", "/B2.1a.Stream/Film.mkv", 1000, True),),
        )

    def select_files(self, provider_id: str) -> None:
        self.calls.append("select")

    def unlock(self, snapshot: ProviderSnapshot) -> tuple[ResolvedFile, ...]:
        self.calls.append("unlock")
        return (
            ResolvedFile(
                0,
                "/B2.1a.Stream/Film.mkv",
                1000,
                self.url,
                "rd-1",
            ),
        )

    def close(self) -> None:
        self.calls.append("close")


def _manager(tmp_path: Path, **overrides) -> SourceManager:
    return SourceManager(
        tmp_path / "sources.db",
        SourcesConfig(
            enabled=True,
            provider="realdebrid",
            realdebrid_token="rd-token",
            **overrides,
        ),
    )


def _resolve(manager: SourceManager, source_id: int, provider: FakeProvider):
    with patch(
        "dowflow_extension.sources.debrid.build_provider", return_value=provider
    ):
        return manager.resolve(source_id)


def _engine() -> LocalSourceEngine:
    return LocalSourceEngine(
        LocalSourcesConfig(enabled=True, dmm_hashlist_enabled=False)
    )


def test_mapped_link_becomes_a_url_only_stream(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    manager.select_file(source["id"], 0)
    _resolve(manager, source["id"], FakeProvider())
    selection = manager.selection_for_hash(source["infohash"])

    assert selection["debrid"]["valid"] is True
    assert selection["debrid"]["file_index"] == 0
    stream = _engine()._stream_from_selection(selection)

    assert stream is not None
    assert stream["url"] == "https://cdn.test/film.mkv"
    # Never both: a URL stream must not carry a torrent identifier.
    assert "infoHash" not in stream
    assert "fileIdx" not in stream
    assert stream["behaviorHints"]["dowflowDebrid"] is True
    assert stream["behaviorHints"]["dowflowDebridProvider"] == "realdebrid"
    assert stream["behaviorHints"]["dowflowFileIdx"] == 0
    assert stream["behaviorHints"]["filename"] == "Film.mkv"
    assert "débridé" in stream["name"]


def test_without_a_link_the_torrent_stream_is_kept(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    manager.select_file(source["id"], 0)
    selection = manager.selection_for_hash(source["infohash"])

    assert selection["debrid"] is None
    stream = _engine()._stream_from_selection(selection)
    assert stream is not None
    assert stream["infoHash"] == source["infohash"]
    assert stream["fileIdx"] == 0
    assert "url" not in stream


def test_an_expired_link_falls_back_to_the_torrent(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    manager.select_file(source["id"], 0)
    manager.store.save_links(
        source["id"],
        "realdebrid",
        [
            {
                "index": 0,
                "url": "https://cdn.test/expired.mkv",
                "size_bytes": 1000,
                "expires_at": 1,
            }
        ],
    )

    selection = manager.selection_for_hash(source["infohash"])
    assert selection["debrid"] is None
    stream = _engine()._stream_from_selection(selection)
    assert stream["infoHash"] == source["infohash"]
    assert "url" not in stream


def test_a_link_is_never_used_for_another_bep3_index(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv"), (2000, "Other.mkv")]))
    manager.select_file(source["id"], 0)
    _resolve(manager, source["id"], FakeProvider())
    selection = manager.selection_for_hash(source["infohash"])
    assert selection["debrid"]["file_index"] == 0

    item = {
        "info_hash": source["infohash"],
        "name": "B2.1a.Stream",
        "files": [{"file_index": 0}],
    }
    stream = _engine()._to_stream(
        item, source="dmm_hashlist", season=None, episode=None, selection=selection
    )
    # The worker chose index 0, the link targets index 0: URL stream.
    assert stream["url"] == "https://cdn.test/film.mkv"
    assert "infoHash" not in stream

    # Without an explicit choice the worker's index wins; the URL belongs to
    # index 0 and must not be reused for the worker's index 1.
    automatic = {**selection, "explicit": False}
    item_1 = {**item, "files": [{"file_index": 1}]}
    stream = _engine()._to_stream(
        item_1, source="dmm_hashlist", season=None, episode=None, selection=automatic
    )
    assert stream["infoHash"] == source["infohash"]
    assert stream["fileIdx"] == 1
    assert "url" not in stream


def test_a_token_bearing_url_is_never_served_or_exposed(tmp_path: Path):
    manager = _manager(tmp_path, torbox_token="torbox-secret")
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    manager.select_file(source["id"], 0)
    manager.store.save_links(
        source["id"],
        "torbox",
        [
            {
                "index": 0,
                "url": "https://cdn.test/film.mkv?token=torbox-secret",
                "size_bytes": 1000,
            }
        ],
    )

    selection = manager.selection_for_hash(source["infohash"])
    assert selection["debrid"]["valid"] is False
    stream = _engine()._stream_from_selection(selection)
    assert stream["infoHash"] == source["infohash"]
    assert "url" not in stream

    links = manager.links(source["id"])
    assert links[0]["redacted"] is True
    assert "torbox-secret" not in links[0]["url"]
    provider_file = manager.get_source(source["id"])["provider_files"][0]
    assert provider_file["redacted"] is True
    assert "torbox-secret" not in provider_file["url"]


def _app(tmp_path: Path):
    save_extension_config(
        ExtensionConfig(
            sources=SourcesConfig(
                enabled=True,
                provider="realdebrid",
                realdebrid_token="rd-token",
            ),
            engines=EnginesConfig(
                comet=EngineConfig(enabled=False),
                keyless=EngineConfig(enabled=False),
                local_sources=LocalSourcesConfig(
                    enabled=True, dmm_hashlist_enabled=False
                ),
            ),
        ),
        tmp_path / "config.json",
    )
    return create_app(
        Settings(
            db_path=tmp_path / "dowflow.db",
            sources_db_path=tmp_path / "sources.db",
            secret=b"b21-stream-secret",
            config_path=tmp_path / "config.json",
        ),
        config_path=tmp_path / "config.json",
    )


def test_addon_stream_returns_the_debrid_url_then_falls_back(tmp_path: Path):
    app = _app(tmp_path)
    with TestClient(app) as client:
        imported = client.post(
            "/api/sources/torrent", content=_torrent([(1000, "Film.mkv")])
        )
        assert imported.status_code == 200
        source = imported.json()
        assert client.post(
            f"/api/sources/{source['id']}/select", json={"file_index": 0}
        ).status_code == 200

        provider = FakeProvider()
        with patch(
            "dowflow_extension.sources.debrid.build_provider",
            return_value=provider,
        ):
            resolved = client.post(f"/api/sources/{source['id']}/resolve", json={})
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["state"] == STATE_READY

        streams = client.get(
            f"/stream/movie/hash:{source['infohash']}.json"
        ).json()["streams"]
        debrid = [stream for stream in streams if stream.get("url")]
        assert len(debrid) == 1
        assert debrid[0]["url"] == "https://cdn.test/film.mkv"
        assert "infoHash" not in debrid[0]
        assert "fileIdx" not in debrid[0]

        # Losing the link must bring the original torrent stream back.
        app.state.sources.store.save_provider_files(
            source["id"], "realdebrid", [], replace=True
        )
        app.state.unified.clear_cache()
        fallback = client.get(
            f"/stream/movie/hash:{source['infohash']}.json"
        ).json()["streams"]
        assert fallback[0]["infoHash"] == source["infohash"]
        assert fallback[0]["fileIdx"] == 0
        assert "url" not in fallback[0]


# ── local HTTP playback contract (B2.1a.4) ────────────────────────────
PAYLOAD = bytes(range(256)) * 4096  # exactly 1 MiB


class _MediaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    payload = PAYLOAD
    content_type = "video/x-matroska"

    def log_message(self, *args):  # keep the test output readable
        return

    def _send(self, status: int, *, body: bytes = b"", headers=None, send_body=True):
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if send_body and body:
            self.wfile.write(body)

    def _query(self, send_body: bool):
        path = urlsplit(self.path).path
        if path == "/redirect.mkv":
            self._send(302, headers={"Location": "/media.mkv"}, send_body=False)
            return
        if path == "/forbidden":
            self._send(403, body=b"forbidden", send_body=send_body)
            return
        if path == "/gone":
            self._send(410, body=b"gone", send_body=send_body)
            return
        if path not in {"/media.mkv", "/clip.mp4"}:
            self._send(404, body=b"missing", send_body=send_body)
            return

        payload = self.payload
        range_header = self.headers.get("Range", "")
        if range_header.startswith("bytes="):
            spec = range_header[len("bytes=") :].split(",", 1)[0].strip()
            start_text, _, end_text = spec.partition("-")
            try:
                start = int(start_text or 0)
                end = int(end_text) if end_text else len(payload) - 1
            except ValueError:
                start, end = -1, -1
            if start < 0 or start >= len(payload) or end < start:
                self._send(
                    416,
                    headers={"Content-Range": f"bytes */{len(payload)}"},
                    send_body=False,
                )
                return
            end = min(end, len(payload) - 1)
            chunk = payload[start : end + 1]
            self._send(
                206,
                body=chunk,
                headers={
                    "Content-Type": self.content_type,
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes {start}-{end}/{len(payload)}",
                },
                send_body=send_body,
            )
            return

        self._send(
            200,
            body=payload,
            headers={
                "Content-Type": self.content_type,
                "Accept-Ranges": "bytes",
            },
            send_body=send_body,
        )

    def do_GET(self):
        self._query(True)

    def do_HEAD(self):
        self._query(False)


@pytest.fixture()
def media_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MediaHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_the_stream_url_supports_the_http_contract_a_player_needs(
    tmp_path: Path, media_server: str
):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(len(PAYLOAD), "Film.mkv")]))
    manager.select_file(source["id"], 0)
    manager.store.save_links(
        source["id"],
        "realdebrid",
        [
            {
                "index": 0,
                "url": f"{media_server}/media.mkv",
                "size_bytes": len(PAYLOAD),
            }
        ],
    )
    selection = manager.selection_for_hash(source["infohash"])
    engine = _engine()
    stream = engine._stream_from_selection(selection)
    assert stream["url"] == f"{media_server}/media.mkv"
    assert "infoHash" not in stream

    with httpx.Client(timeout=5.0, follow_redirects=True) as client:
        full = client.get(stream["url"])
        assert full.status_code == 200
        assert full.headers["accept-ranges"] == "bytes"
        assert full.headers["content-type"] == "video/x-matroska"
        assert full.content == PAYLOAD

        partial = client.get(
            stream["url"], headers={"Range": "bytes=100-199"}
        )
        assert partial.status_code == 206
        assert partial.headers["content-range"] == f"bytes 100-199/{len(PAYLOAD)}"
        assert partial.content == PAYLOAD[100:200]

        tail = client.get(stream["url"], headers={"Range": "bytes=1048000-"})
        assert tail.status_code == 206
        assert tail.content == PAYLOAD[1048000:]

        head = client.head(stream["url"])
        assert head.status_code == 200
        assert head.headers["accept-ranges"] == "bytes"

        redirected = client.get(f"{media_server}/redirect.mkv")
        assert redirected.status_code == 200
        assert redirected.content == PAYLOAD

        assert client.get(f"{media_server}/forbidden").status_code == 403
        assert client.get(f"{media_server}/missing").status_code == 404
        assert client.get(f"{media_server}/gone").status_code == 410

        unsatisfiable = client.get(
            stream["url"], headers={"Range": "bytes=2097152-"}
        )
        assert unsatisfiable.status_code == 416


@pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe absents : décodage réel non vérifiable ici",
)
def test_a_real_media_pipeline_decodes_the_served_url(tmp_path: Path):
    """A real decoder opens the same URL through the same HTTP contract.

    This is deliberately stronger than a status-code assertion: ffmpeg parses
    the container, seeks and decodes.  It still is not Stremio itself.
    """
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    clip = tmp_path / "clip.mp4"
    generated = subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=160x120:rate=15",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440",
            "-t",
            "0.8",
            "-c:v",
            "mpeg4",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(clip),
        ],
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert generated.returncode == 0, generated.stderr
    assert clip.stat().st_size > 0

    class _ClipHandler(_MediaHandler):
        payload = clip.read_bytes()
        content_type = "video/mp4"

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ClipHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/clip.mp4"
    try:
        probe = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "json",
                url,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert probe.returncode == 0, probe.stderr
        streams = json.loads(probe.stdout)["streams"]
        assert "video" in {stream["codec_type"] for stream in streams}

        decoded = subprocess.run(
            [ffmpeg, "-v", "error", "-i", url, "-t", "0.3", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert decoded.returncode == 0, decoded.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_an_expired_link_is_not_offered_even_if_the_host_still_answers(
    tmp_path: Path, media_server: str
):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    manager.select_file(source["id"], 0)
    manager.store.save_links(
        source["id"],
        "realdebrid",
        [
            {
                "index": 0,
                "url": f"{media_server}/gone",
                "size_bytes": 1000,
                "expires_at": 1,
            }
        ],
    )
    selection = manager.selection_for_hash(source["infohash"])
    assert selection["debrid"] is None
    stream = _engine()._stream_from_selection(selection)
    assert stream["infoHash"] == source["infohash"]
    assert "url" not in stream
    with httpx.Client(timeout=5.0) as client:
        assert client.get(f"{media_server}/gone").status_code == 410
