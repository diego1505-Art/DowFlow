"""B2.1a: BEP-3 / provider separation and the bounded Real-Debrid job.

Every provider interaction here goes through ``httpx``-free fakes or
``httpx.MockTransport``: no Debrid account and no paid call is involved.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.delivery import ExtensionConfig, SourcesConfig, save_extension_config
from dowflow_extension.settings import Settings
from dowflow_extension.sources import SourceManager
from dowflow_extension.sources import debrid as debrid_module
from dowflow_extension.sources.mapping import (
    MATCH_AMBIGUOUS,
    MATCH_SUFFIX_SIZE,
    MATCH_UNMATCHED,
    map_provider_files,
)
from dowflow_extension.sources.providers import (
    STATE_ADDING,
    STATE_CANCELLED,
    STATE_DOWNLOADED,
    STATE_DOWNLOADING,
    STATE_FAILED,
    STATE_MAGNET_CONVERSION,
    STATE_READY,
    STATE_RESOLVING_LINKS,
    STATE_SELECTING,
    STATE_WAITING_FILES_SELECTION,
    DebridError,
    DebridPending,
    DebridResolution,
    ProviderFile,
    ProviderSnapshot,
    RealDebridProvider,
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


def _torrent(files, *, name: str = "B2.1a.Pack") -> bytes:
    info = {
        "name": name,
        "piece length": 16384,
        "pieces": b"\x00" * 20,
        "files": [{"length": size, "path": path.split("/")} for size, path in files],
    }
    return _bencode({"announce": "http://127.0.0.1:9/announce", "info": info})


def _manager(tmp_path: Path, **overrides) -> SourceManager:
    config = SourcesConfig(
        enabled=True,
        provider="realdebrid",
        realdebrid_token="rd-token",
        **overrides,
    )
    return SourceManager(tmp_path / "sources.db", config)


class FakeProvider:
    """Scripted stepwise provider used by the job tests."""

    stepwise = True

    def __init__(
        self,
        snapshots: list[ProviderSnapshot] | None = None,
        *,
        name: str = "realdebrid",
        provider_id: str = "T1",
        add_error: Exception | None = None,
        snapshot_error: Exception | None = None,
        unlock_error: Exception | None = None,
        urls: bool = True,
    ) -> None:
        self.name = name
        self.provider_id = provider_id
        self.snapshots = snapshots or []
        self.cursor = 0
        self.add_error = add_error
        self.snapshot_error = snapshot_error
        self.unlock_error = unlock_error
        self.urls = urls
        self.calls: list[str] = []

    def add_magnet(self, magnet: str) -> str:
        self.calls.append("add")
        if self.add_error is not None:
            raise self.add_error
        return self.provider_id

    def snapshot(self, provider_id: str) -> ProviderSnapshot:
        self.calls.append("snapshot")
        if self.snapshot_error is not None:
            raise self.snapshot_error
        if not self.snapshots:
            return ProviderSnapshot(
                STATE_DOWNLOADED,
                provider_id,
                (ProviderFile("p1", "/B2.1a.Pack/Film.mkv", 1000, True),),
                "downloaded",
            )
        item = self.snapshots[min(self.cursor, len(self.snapshots) - 1)]
        self.cursor += 1
        return item

    def select_files(self, provider_id: str) -> None:
        self.calls.append("select")

    def unlock(self, snapshot: ProviderSnapshot) -> tuple[ResolvedFile, ...]:
        self.calls.append("unlock")
        if self.unlock_error is not None:
            raise self.unlock_error
        if not self.urls:
            return ()
        files: list[ResolvedFile] = []
        for position, file in enumerate(snapshot.files):
            if not (file.selected and file.is_video):
                continue
            files.append(
                ResolvedFile(
                    index=position,
                    provider_file_id=file.provider_file_id,
                    path=file.path,
                    size_bytes=file.size_bytes,
                    url=f"https://cdn.test/{file.provider_file_id or position}.mkv",
                )
            )
        return tuple(files)

    def resolve(self, magnet: str, *, max_files: int = 100) -> DebridResolution:
        self.calls.append("resolve")
        return DebridResolution(
            self.name,
            self.provider_id,
            (
                ResolvedFile(
                    0,
                    "/B2.1a.Pack/Film.mkv",
                    1000,
                    "https://cdn.test/alldebrid.mkv",
                    "ad-1",
                ),
            ),
        )

    def close(self) -> None:
        self.calls.append("close")


def _patched(provider):
    return patch(
        "dowflow_extension.sources.debrid.build_provider", return_value=provider
    )


def _clear_wait(manager: SourceManager, source_id: int, provider: str = "realdebrid"):
    job = manager.debrid.current(source_id, provider)
    assert job is not None
    return manager.store.save_job({**job, "wait_until": 0})


def test_a_non_stepwise_provider_keeps_its_one_shot_flow(tmp_path: Path):
    config = SourcesConfig(
        enabled=True, provider="alldebrid", alldebrid_token="ad-token"
    )
    manager = SourceManager(tmp_path / "sources.db", config)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    provider = FakeProvider(name="alldebrid", provider_id="ad-1")
    provider.stepwise = False
    with _patched(provider):
        result = manager.resolve(source["id"])
    assert result["state"] == STATE_READY
    assert result["provider"] == "alldebrid"
    assert result["links"][0]["index"] == 0
    assert "add" not in provider.calls
    assert provider.calls.count("resolve") == 1


# ── mapping (B2.1a.1) ─────────────────────────────────────────────────
def test_mapping_uses_path_and_size_and_never_the_provider_order():
    bep3 = [
        {"index": 0, "path": "notes.txt", "size_bytes": 100},
        {"index": 1, "path": "S01E01.mkv", "size_bytes": 1000},
        {"index": 2, "path": "S01E02.mkv", "size_bytes": 2000},
    ]
    provider = [
        {"provider_file_id": "9001", "path": "/Pack/S01E02.mkv", "size_bytes": 2000},
        {"provider_file_id": "9002", "path": "/Pack/notes.txt", "size_bytes": 100},
        {"provider_file_id": "9003", "path": "/Pack/S01E01.mkv", "size_bytes": 1000},
    ]
    mappings = map_provider_files(bep3, provider)
    assert [item.bep3_index for item in mappings] == [2, 0, 1]
    # Provider paths carry the torrent name; the suffix rule is the exact one.
    assert all(item.kind == MATCH_SUFFIX_SIZE for item in mappings)
    assert [item.provider_file_id for item in mappings] == ["9001", "9002", "9003"]


def test_mapping_is_ambiguous_for_two_candidates():
    bep3 = [
        {"index": 0, "path": "A/Movie.mkv", "size_bytes": 100},
        {"index": 1, "path": "B/Movie.mkv", "size_bytes": 100},
    ]
    mappings = map_provider_files(
        bep3, [{"provider_file_id": "1", "path": "Movie.mkv", "size_bytes": 100}]
    )
    assert mappings[0].bep3_index is None
    assert mappings[0].kind == MATCH_AMBIGUOUS


def test_mapping_rejects_a_size_mismatch_and_an_unknown_file():
    bep3 = [{"index": 0, "path": "Movie.mkv", "size_bytes": 100}]
    mappings = map_provider_files(
        bep3,
        [
            {"provider_file_id": "size", "path": "Movie.mkv", "size_bytes": 7},
            {"provider_file_id": "other", "path": "Other.mkv", "size_bytes": 100},
        ],
    )
    assert mappings[0].kind == MATCH_UNMATCHED
    assert mappings[1].kind == MATCH_UNMATCHED
    assert all(item.bep3_index is None for item in mappings)


# ── persistence and BEP-3 stability (B2.1a.1) ─────────────────────────
def test_resolve_never_writes_provider_ids_into_source_files(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(
        _torrent(
            [
                (100, "notes.txt"),
                (1000, "S01E01.mkv"),
                (2000, "S01E02.mkv"),
            ]
        )
    )
    before = manager.store.get_files(source["id"])
    snapshot = ProviderSnapshot(
        STATE_DOWNLOADED,
        "T1",
        (
            ProviderFile("9001", "/B2.1a.Pack/S01E02.mkv", 2000, True),
            ProviderFile("9002", "/B2.1a.Pack/notes.txt", 100, False),
            ProviderFile("9003", "/B2.1a.Pack/S01E01.mkv", 1000, True),
        ),
    )
    provider = FakeProvider([snapshot, snapshot])
    with _patched(provider):
        result = manager.resolve(source["id"])

    assert result["state"] == STATE_READY
    assert manager.store.get_files(source["id"]) == before
    assert [file["index"] for file in result["files"]] == [0, 1, 2]
    # The links are indexed by BEP-3, never by a provider id.
    assert sorted(link["index"] for link in result["links"]) == [1, 2]
    assert {file["provider_file_id"] for file in result["provider_files"]} == {
        "9001",
        "9002",
        "9003",
    }
    assert manager.store.best_debrid_link(source["id"], 2)["url"].endswith("9001.mkv")
    assert manager.store.best_debrid_link(source["id"], 0) is None


def test_repeated_resolves_and_provider_switch_keep_bep3_indexes(tmp_path: Path):
    manager = _manager(
        tmp_path,
        alldebrid_token="ad-token",
    )
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    before = manager.store.get_files(source["id"])
    snapshot = ProviderSnapshot(
        STATE_DOWNLOADED,
        "T1",
        (ProviderFile("rd-1", "/B2.1a.Pack/Film.mkv", 1000, True),),
    )
    provider = FakeProvider([snapshot, snapshot])
    with _patched(provider):
        first = manager.resolve(source["id"])
        calls = len(provider.calls)
        second = manager.resolve(source["id"])

    # A ready job with a usable link is reused without another provider call.
    assert len(provider.calls) == calls
    assert first["job_id"] == second["job_id"]
    assert manager.store.get_files(source["id"]) == before

    with _patched(FakeProvider(name="alldebrid")):
        switched = manager.resolve(source["id"], provider="alldebrid")

    assert switched["state"] == STATE_READY
    assert manager.store.get_files(source["id"]) == before
    indexes = {
        (link["provider"], link["index"]) for link in manager.links(source["id"])
    }
    assert ("realdebrid", 0) in indexes
    assert ("alldebrid", 0) in indexes


def test_unmapped_provider_files_are_reported_and_never_served(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    snapshot = ProviderSnapshot(
        STATE_DOWNLOADED,
        "T1",
        (ProviderFile("1", "/Other.mkv", 1000, True),),
    )
    with _patched(FakeProvider([snapshot])):
        with pytest.raises(DebridError) as raised:
            manager.resolve(source["id"])
    assert raised.value.kind == "mapping"
    job = manager.debrid.current(source["id"], "realdebrid")
    assert job["state"] == STATE_FAILED
    assert [
        link for link in manager.links(source["id"]) if link["index"] is not None
    ] == []
    files = manager.store.get_provider_files(source["id"])
    assert files[0]["mapping"] == MATCH_UNMATCHED
    assert files[0]["file_index"] is None


def test_ambiguous_provider_file_requires_an_explicit_mapping(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(
        _torrent([(100, "A/Movie.mkv"), (100, "B/Movie.mkv")])
    )
    snapshot = ProviderSnapshot(
        STATE_DOWNLOADED,
        "T1",
        (ProviderFile("amb-1", "Movie.mkv", 100, True),),
    )
    with _patched(FakeProvider([snapshot])):
        with pytest.raises(DebridError) as raised:
            manager.resolve(source["id"])
    assert raised.value.kind == "mapping"
    provider_file = manager.store.get_provider_files(source["id"])[0]
    assert provider_file["mapping"] == MATCH_AMBIGUOUS
    assert provider_file["file_index"] is None

    mapped = manager.map_provider_file(
        source["id"],
        provider="realdebrid",
        provider_file_id="amb-1",
        file_index=1,
    )
    assert mapped["file"]["file_index"] == 1
    assert mapped["file"]["mapping"] == "explicit"
    assert manager.store.best_debrid_link(source["id"], 1) is not None
    assert manager.store.best_debrid_link(source["id"], 0) is None


# ── state machine (B2.1a.2) ───────────────────────────────────────────
def test_state_machine_conversion_then_selection_then_download(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    conversion = ProviderSnapshot(
        STATE_MAGNET_CONVERSION, "T1", (), "magnet_conversion", 5
    )
    waiting = ProviderSnapshot(
        STATE_WAITING_FILES_SELECTION,
        "T1",
        (ProviderFile("p1", "/B2.1a.Pack/Film.mkv", 1000, True),),
        "waiting_files_selection",
    )
    downloaded = ProviderSnapshot(
        STATE_DOWNLOADED,
        "T1",
        (ProviderFile("p1", "/B2.1a.Pack/Film.mkv", 1000, True),),
        "downloaded",
    )
    provider = FakeProvider([conversion, waiting, downloaded, downloaded])
    with _patched(provider):
        with pytest.raises(DebridPending) as pending:
            manager.resolve(source["id"])
        assert pending.value.state == STATE_MAGNET_CONVERSION
        # No selection while the provider is still converting the magnet.
        assert provider.calls.count("select") == 0

        _clear_wait(manager, source["id"])
        with pytest.raises(DebridPending) as pending:
            manager.resolve(source["id"])
        assert pending.value.state == STATE_SELECTING
        assert provider.calls.count("select") == 1

        _clear_wait(manager, source["id"])
        result = manager.resolve(source["id"])

    assert result["state"] == STATE_READY
    assert provider.calls.count("select") == 1
    assert provider.calls.count("add") == 1
    assert [link["index"] for link in result["links"]] == [0]


def test_downloading_to_downloaded_to_ready(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    downloading = ProviderSnapshot(
        STATE_DOWNLOADING,
        "T1",
        (ProviderFile("p1", "/B2.1a.Pack/Film.mkv", 1000, True),),
        "downloading",
        5,
    )
    downloaded = ProviderSnapshot(
        STATE_DOWNLOADED,
        "T1",
        (ProviderFile("p1", "/B2.1a.Pack/Film.mkv", 1000, True),),
        "downloaded",
    )
    provider = FakeProvider([downloading, downloaded, downloaded])
    with _patched(provider):
        with pytest.raises(DebridPending) as pending:
            manager.resolve(source["id"])
        assert pending.value.state == STATE_DOWNLOADING
        _clear_wait(manager, source["id"])
        result = manager.resolve(source["id"])
    assert result["state"] == STATE_READY
    assert result["links"][0]["index"] == 0


def test_temporary_states_are_409_not_502_and_do_not_add_twice(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    downloading = ProviderSnapshot(
        STATE_DOWNLOADING,
        "T1",
        (ProviderFile("p1", "/B2.1a.Pack/Film.mkv", 1000, True),),
        "downloading",
        5,
    )
    provider = FakeProvider([downloading])
    with _patched(provider):
        with pytest.raises(DebridPending):
            manager.resolve(source["id"])
        first_job = manager.debrid.current(source["id"], "realdebrid")
        assert first_job["state"] == STATE_DOWNLOADING
        assert first_job["retry_after"] >= 1
        _clear_wait(manager, source["id"])
        with pytest.raises(DebridPending):
            manager.resolve(source["id"])
        second_job = manager.debrid.current(source["id"], "realdebrid")

    assert first_job["id"] == second_job["id"]
    assert provider.calls.count("add") == 1


def test_rate_limit_keeps_retry_after_and_the_job(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    provider = FakeProvider(
        add_error=DebridError("quota", kind="rate_limit", retry_after=12)
    )
    with _patched(provider):
        with pytest.raises(DebridError) as raised:
            manager.resolve(source["id"])
    assert raised.value.kind == "rate_limit"
    assert raised.value.retry_after == 12
    job = manager.debrid.current(source["id"], "realdebrid")
    assert job["state"] == STATE_ADDING
    assert job["retry_after"] >= 11


def test_auth_failure_is_terminal(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    provider = FakeProvider(add_error=DebridError("clé refusée", kind="auth"))
    with _patched(provider):
        with pytest.raises(DebridError) as raised:
            manager.resolve(source["id"])
    assert raised.value.kind == "auth"
    job = manager.debrid.current(source["id"], "realdebrid")
    assert job["state"] == STATE_FAILED
    assert job["error_kind"] == "auth"


@pytest.mark.parametrize("status", [401, 403])
def test_realdebrid_auth_statuses_are_terminal_and_never_leak_the_token(status: int):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": "bad_token", "error_code": 8})

    provider = RealDebridProvider(
        "secret-token",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(DebridError) as raised:
        provider.add_magnet(f"magnet:?xt=urn:btih:{'b' * 40}")

    assert raised.value.kind == "auth"
    assert "secret-token" not in str(raised.value)


def test_network_errors_are_retried_then_failed(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(debrid_module, "MAX_ATTEMPTS", 2)
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    provider = FakeProvider(add_error=DebridError("réseau", kind="network"))
    with _patched(provider):
        with pytest.raises(DebridPending):
            manager.resolve(source["id"])
        _clear_wait(manager, source["id"])
        with pytest.raises(DebridError) as raised:
            manager.resolve(source["id"])
    assert raised.value.kind == "network"
    job = manager.debrid.current(source["id"], "realdebrid")
    assert job["state"] == STATE_FAILED


def test_resolving_links_is_persisted_before_any_unlock(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    downloaded = ProviderSnapshot(
        STATE_DOWNLOADED,
        "T1",
        (ProviderFile("p1", "/B2.1a.Pack/Film.mkv", 1000, True),),
    )
    job = manager.store.save_job(
        {
            "id": "unlock-job",
            "source_id": source["id"],
            "provider": "realdebrid",
            "provider_id": "T1",
            "state": STATE_DOWNLOADED,
            "attempts": 0,
            "wait_until": 0,
            "message": "",
            "error_kind": "",
        }
    )
    provider = FakeProvider([downloaded, downloaded])
    with _patched(provider):
        resolving = manager.debrid.advance(job["id"])
        assert resolving["state"] == STATE_RESOLVING_LINKS
        assert "unlock" not in provider.calls
        final = manager.debrid.advance(job["id"])
    assert final["state"] == STATE_READY
    assert provider.calls.count("unlock") == 1


def test_a_stuck_conversion_is_bounded(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(debrid_module, "MAX_ATTEMPTS", 3)
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    conversion = ProviderSnapshot(
        STATE_MAGNET_CONVERSION, "T1", (), "magnet_conversion", 5
    )
    provider = FakeProvider([conversion])  # the same state forever
    terminal: DebridError | None = None
    with _patched(provider):
        with pytest.raises(DebridPending):
            manager.resolve(source["id"])
        for _ in range(6):
            _clear_wait(manager, source["id"])
            try:
                manager.resolve(source["id"])
            except DebridPending:
                continue
            except DebridError as exc:
                terminal = exc
                break
    assert terminal is not None and terminal.kind == "timeout"
    assert manager.debrid.current(source["id"], "realdebrid")["state"] == STATE_FAILED


def test_job_age_timeout_is_terminal(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(debrid_module, "MAX_JOB_AGE", -1.0)
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    provider = FakeProvider()
    with _patched(provider):
        with pytest.raises(DebridError) as raised:
            manager.resolve(source["id"])
    assert raised.value.kind == "timeout"
    assert manager.debrid.current(source["id"], "realdebrid")["state"] == STATE_FAILED


def test_a_leased_job_is_not_advanced_by_a_second_request(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    job = manager.store.save_job(
        {
            "id": "lease-job",
            "source_id": source["id"],
            "provider": "realdebrid",
            "provider_id": "",
            "state": STATE_ADDING,
            "attempts": 0,
            "wait_until": 0,
            "message": "",
            "error_kind": "",
        }
    )
    claimed = manager.store.claim_job(job["id"])
    assert claimed is not None
    assert claimed["wait_until"] > time.time()

    provider = FakeProvider()
    with _patched(provider):
        blocked = manager.debrid.advance(job["id"])
    assert blocked["state"] == STATE_ADDING
    assert provider.calls == []

    # Once the lease expires the same job resumes, without a second magnet.
    manager.store.save_job(
        {**manager.store.get_job(job["id"]), "wait_until": 0}
    )
    with _patched(provider):
        advanced = manager.debrid.advance(job["id"])
    assert "add" in provider.calls
    assert advanced["state"] == STATE_MAGNET_CONVERSION


def test_realdebrid_404_is_a_temporary_conversion_state():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("/torrents/addMagnet"):
            return httpx.Response(201, json={"id": "T1"})
        if "/torrents/info/" in request.url.path:
            return httpx.Response(
                404, json={"error": "parameter_missing", "error_code": 1}
            )
        return httpx.Response(404)

    provider = RealDebridProvider(
        "secret-token",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    provider_id = provider.add_magnet(f"magnet:?xt=urn:btih:{'a' * 40}")
    snapshot = provider.snapshot(provider_id)

    assert snapshot.state == STATE_MAGNET_CONVERSION
    assert snapshot.retry_after == 5
    assert not any("selectFiles" in path for path in seen)


def test_realdebrid_downloaded_without_selection_still_asks_for_select_files():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/torrents/addMagnet"):
            return httpx.Response(201, json={"id": "T1"})
        if "/torrents/info/" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "status": "downloaded",
                    "files": [
                        {
                            "id": 7,
                            "path": "/Movie.mkv",
                            "bytes": 10,
                            "selected": 0,
                        }
                    ],
                    "links": [],
                },
            )
        return httpx.Response(404)

    provider = RealDebridProvider(
        "secret-token",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    provider_id = provider.add_magnet(f"magnet:?xt=urn:btih:{'a' * 40}")
    snapshot = provider.snapshot(provider_id)

    assert snapshot.state == STATE_WAITING_FILES_SELECTION
    assert snapshot.files[0].selected is False


def test_cancel_stops_the_job_without_another_provider_call(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    downloading = ProviderSnapshot(
        STATE_DOWNLOADING,
        "T1",
        (ProviderFile("p1", "/B2.1a.Pack/Film.mkv", 1000, True),),
        "downloading",
        5,
    )
    provider = FakeProvider([downloading])
    with _patched(provider):
        with pytest.raises(DebridPending):
            manager.resolve(source["id"])
        calls = len(provider.calls)
        job = manager.debrid.cancel(source["id"], "realdebrid")
        assert job["state"] == STATE_CANCELLED
        advanced = manager.debrid.advance(job["id"])
    assert advanced["state"] == STATE_CANCELLED
    assert len(provider.calls) == calls


def test_deleting_the_source_invalidates_its_job(tmp_path: Path):
    manager = _manager(tmp_path)
    source = manager.add_torrent(_torrent([(1000, "Film.mkv")]))
    downloading = ProviderSnapshot(
        STATE_DOWNLOADING,
        "T1",
        (ProviderFile("p1", "/B2.1a.Pack/Film.mkv", 1000, True),),
        "downloading",
        5,
    )
    provider = FakeProvider([downloading])
    with _patched(provider):
        with pytest.raises(DebridPending):
            manager.resolve(source["id"])
        job = manager.debrid.current(source["id"], "realdebrid")
        assert manager.delete_source(source["id"]) is True
        calls = len(provider.calls)
        result = manager.debrid.advance(job["id"])

    assert result["state"] == STATE_CANCELLED
    assert manager.store.get_job(job["id"]) is None
    assert len(provider.calls) == calls


def test_restart_resumes_the_persisted_provider_torrent(tmp_path: Path):
    first = _manager(tmp_path)
    source = first.add_torrent(_torrent([(1000, "Film.mkv")]))
    first.store.save_job(
        {
            "id": "resumed-job",
            "source_id": source["id"],
            "provider": "realdebrid",
            "provider_id": "T1",
            "state": STATE_DOWNLOADING,
            "attempts": 1,
            "wait_until": 0,
            "message": "interrompu",
            "error_kind": "",
        }
    )

    second = _manager(tmp_path)
    downloaded = ProviderSnapshot(
        STATE_DOWNLOADED,
        "T1",
        (ProviderFile("p1", "/B2.1a.Pack/Film.mkv", 1000, True),),
    )
    provider = FakeProvider([downloaded, downloaded])
    with _patched(provider):
        result = second.resolve(source["id"])

    assert result["state"] == STATE_READY
    assert result["job_id"] == "resumed-job"
    assert "add" not in provider.calls
    assert provider.calls.count("snapshot") >= 1


# ── schema migration ──────────────────────────────────────────────────
def test_schema_v4_is_additive_and_backed_up(tmp_path: Path):
    path = tmp_path / "sources.db"
    store = SourceManager(path, SourcesConfig(enabled=True)).store
    source, _ = store.add_source("a" * 40, f"magnet:?xt=urn:btih:{'a' * 40}")
    store.replace_files(
        source.id, [{"index": 0, "path": "Film.mkv", "size_bytes": 10}]
    )

    # Simulate an older database that predates the B2.1a tables.
    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE debrid_files")
        connection.execute("DROP TABLE debrid_jobs")

    reopened = SourceManager(path, SourcesConfig(enabled=True))
    reopened.store  # opening the store runs the additive migration
    backups = list(tmp_path.glob("sources.db.bak-b21a-*"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert reopened.store.get_files(source.id) == [
        {"index": 0, "path": "Film.mkv", "size_bytes": 10, "is_video": True}
    ]


# ── API surface ───────────────────────────────────────────────────────
def test_api_409_exposes_the_job_state_and_retry_after(tmp_path: Path):
    root = tmp_path
    save_extension_config(
        ExtensionConfig(
            sources=SourcesConfig(
                enabled=True,
                provider="realdebrid",
                realdebrid_token="secret-token",
            )
        ),
        root / "config.json",
    )
    app = create_app(
        Settings(
            db_path=root / "dowflow.db",
            sources_db_path=root / "sources.db",
            secret=b"b21-secret",
            config_path=root / "config.json",
        ),
        config_path=root / "config.json",
    )
    client = TestClient(app)
    manager = client.app.state.sources
    with patch.object(
        manager,
        "resolve",
        side_effect=DebridPending(
            "téléchargement", retry_after=4, state=STATE_DOWNLOADING, job_id="job-1"
        ),
    ):
        response = client.post("/api/sources/1/resolve", json={})

    assert response.status_code == 409
    assert response.headers["Retry-After"] == "4"
    detail = response.json()["detail"]
    assert detail["state"] == STATE_DOWNLOADING
    assert detail["job_id"] == "job-1"
    assert "secret-token" not in response.text

