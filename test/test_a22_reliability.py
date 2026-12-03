"""A2.2: per-source statuses, deduplication and metadata merge."""

from __future__ import annotations

import asyncio
import copy

import pytest

from dowflow_extension.core.ranking import rank_streams
from dowflow_extension.core.unified import UnifiedSearch
from dowflow_extension.delivery.config import LocalSourcesConfig, PreferencesConfig
from dowflow_extension.engines.base import EngineError
from dowflow_extension.engines.local_sources import LocalSourceEngine
from dowflow_extension.engines.normalize import dedup_key

HASH_A = "a" * 40
HASH_B = "b" * 40


def run(coroutine):
    return asyncio.run(coroutine)


async def resolver(media_type: str, imdb_id: str) -> dict:
    return {"title": "Big Buck Bunny", "year": 2008}


def item(info_hash: str = HASH_A, name: str = "movie.mkv", **overrides) -> dict:
    payload = {
        "info_hash": info_hash,
        "name": name,
        "source": "torrentio",
        "seeders": 12,
        "size": 2 * 1024**3,
        "resolution": "1080p",
        "quality": "WEB-DL",
        "codec": "h264",
        "languages": ["en"],
        "hdr": [],
        "seasons": [],
        "episodes": [],
        "is_cached": False,
        "files": [],
    }
    payload.update(overrides)
    return payload


class FakeBroker:
    """Answer like the Rust worker: ``ok``/``streams``/``error``/``outcome``."""

    def __init__(self, answers: dict[str, dict] | None = None):
        self.answers = answers or {}
        self.calls: list[dict] = []
        self.closed = False
        self.available = True

    async def request(self, payload, *, timeout=None):
        self.calls.append(dict(payload))
        answer = self.answers.get(payload["source"], {"ok": True, "streams": []})
        if isinstance(answer, list):
            answer = {"ok": True, "streams": answer}
        return dict(answer)

    async def aclose(self):
        self.closed = True

    def status(self):
        return {"state": "running", "pid": 4242}


def engine(config: LocalSourcesConfig, broker: FakeBroker) -> LocalSourceEngine:
    return LocalSourceEngine(
        config, broker=broker, metadata_resolver=resolver
    )


def all_sources() -> LocalSourcesConfig:
    return LocalSourcesConfig(
        enabled=True,
        torrentio_enabled=True,
        zilean_enabled=True,
        torznab_enabled=True,
        torznab_url="http://127.0.0.1:9696/1/api",
    )


def empty_answer() -> dict:
    return {
        "ok": True,
        "streams": [],
        "outcome": {"kind": "empty", "message": ""},
    }


def error_answer(kind: str, status: int | None = None) -> dict:
    message = f"HTTP {status}" if status else kind
    return {
        "ok": False,
        "error": {"code": kind, "message": message},
        "outcome": {
            "kind": kind,
            "http_status": status,
            "message": message,
        },
    }


# ── 3. HTTP / source statuses ──────────────────────────────────────────


def test_source_statuses_distinguish_each_outcome() -> None:
    broker = FakeBroker(
        {
            "torrentio": empty_answer(),
            "zilean": error_answer("http_error", 404),
            "torznab": {"ok": True, "streams": [item(HASH_B, "release.mkv")]},
        }
    )
    local = engine(all_sources(), broker)

    streams = run(local.fetch_streams("movie", "tt1254207"))

    assert [stream["infoHash"] for stream in streams] == [HASH_B]
    statuses = local.source_statuses
    assert statuses["torrentio"]["kind"] == "empty"
    assert statuses["zilean"]["kind"] == "http_error"
    assert statuses["zilean"]["http_status"] == 404
    assert statuses["torznab"]["kind"] == "ok"
    assert statuses["torznab"]["count"] == 1
    assert local.source_errors == [
        {"source": "zilean", "kind": "http_error", "message": "HTTP 404"}
    ]
    assert local.last_count == 1


def test_unavailable_source_is_never_a_successful_empty_search() -> None:
    broker = FakeBroker(
        {
            "torrentio": error_answer("http_error", 500),
            "zilean": error_answer("timeout"),
            "torznab": error_answer("network_error"),
        }
    )
    local = engine(all_sources(), broker)

    with pytest.raises(EngineError) as caught:
        run(local.fetch_streams("movie", "tt1254207"))

    assert caught.value.kind == "http_error"
    assert caught.value.status == 500
    message = str(caught.value)
    assert "HTTP 500" in message
    assert "délai dépassé" in message
    assert "erreur réseau" in message
    assert local.last_count is None
    assert all(
        status["kind"] not in {"ok", "empty"}
        for status in local.source_statuses.values()
    )


def test_valid_search_without_results_is_not_a_failure() -> None:
    broker = FakeBroker(
        {
            "torrentio": empty_answer(),
            "zilean": empty_answer(),
            "torznab": empty_answer(),
        }
    )
    local = engine(all_sources(), broker)

    streams = run(local.fetch_streams("movie", "tt1254207"))

    assert streams == []
    assert local.last_count == 0
    assert local.last_error_kind == ""
    assert {status["kind"] for status in local.source_statuses.values()} == {"empty"}


def test_disabled_source_exposes_a_disabled_status() -> None:
    broker = FakeBroker({"torrentio": empty_answer()})
    local = engine(
        LocalSourcesConfig(enabled=True, torrentio_enabled=True), broker
    )

    run(local.fetch_streams("movie", "tt1254207"))

    assert local.source_statuses["torznab"]["kind"] == "disabled"
    assert local.source_statuses["zilean"]["kind"] == "disabled"
    health = run(local.health())
    assert health["source_statuses"]["torznab"]["kind"] == "disabled"
    assert health["source_statuses"]["torrentio"]["kind"] == "empty"


def test_unified_search_surfaces_source_statuses() -> None:
    broker = FakeBroker(
        {
            "torrentio": empty_answer(),
            "zilean": error_answer("http_error", 404),
            "torznab": {"ok": True, "streams": [item(HASH_B, "release.mkv")]},
        }
    )
    local = engine(all_sources(), broker)

    class Registry:
        def __iter__(self):
            return iter([local])

        def priorities(self):
            return {"local_sources": 65}

        async def status_all(self):
            return [await local.health()]

    preferences = PreferencesConfig(max_concurrent_searches=1)
    unified = UnifiedSearch(Registry(), preferences)
    result = run(unified.search("movie", "tt1254207"))

    assert result["streams"][0]["infoHash"] == HASH_B
    sources = result["meta"]["sources"]
    assert sources["zilean"]["kind"] == "http_error"
    assert sources["zilean"]["http_status"] == 404
    assert sources["torrentio"]["kind"] == "empty"
    assert result["meta"]["partial"] is True


# ── 4. Deduplication ───────────────────────────────────────────────────


def test_dedup_merges_same_file_with_different_display_names() -> None:
    stream = {
        "name": "Torrentio · 1080p · Movie.mkv",
        "title": "Movie.mkv",
        "infoHash": HASH_A,
        "fileIdx": 2,
        "behaviorHints": {"filename": "Movie.mkv"},
    }
    renamed = dict(
        stream,
        name="Zilean · 1080p · MOVIE.mkv",
        title="MOVIE.mkv",
        behaviorHints={"filename": "movie.MKV"},
    )
    assert dedup_key(stream) == dedup_key(renamed)


def test_dedup_keeps_distinct_files_of_the_same_torrent() -> None:
    first = {"infoHash": HASH_A, "fileIdx": 1, "name": "a.mkv"}
    second = {"infoHash": HASH_A, "fileIdx": 2, "name": "b.mkv"}
    assert dedup_key(first) != dedup_key(second)


def test_dedup_falls_back_to_the_file_name_without_file_index() -> None:
    first = {"infoHash": HASH_A, "name": "a.mkv"}
    second = {"infoHash": HASH_A, "name": "a.mkv"}
    other = {"infoHash": HASH_A, "name": "b.mkv"}
    assert dedup_key(first) == dedup_key(second)
    assert dedup_key(first) != dedup_key(other)


def test_engine_returns_distinct_files_from_the_same_torrent() -> None:
    first_episode = [
        {"file_index": 1, "season_number": 1, "episode_number": 1}
    ]
    second_episode = [
        {"file_index": 2, "season_number": 1, "episode_number": 1}
    ]
    broker = FakeBroker(
        {
            "torrentio": [
                item(HASH_A, "a.mkv", files=first_episode),
                item(HASH_A, "a.mkv", files=second_episode),
            ],
            "zilean": [],
        }
    )
    local = engine(
        LocalSourcesConfig(
            enabled=True, torrentio_enabled=True, zilean_enabled=True
        ),
        broker,
    )

    streams = run(local.fetch_streams("series", "tt1254207:1:1"))
    assert len(streams) == 2
    assert {stream["fileIdx"] for stream in streams} == {1, 2}


def test_engine_merges_the_same_file_reported_by_two_sources() -> None:
    broker = FakeBroker(
        {
            "torrentio": [item(HASH_A, "same.mkv")],
            "zilean": [item(HASH_A, "same.mkv")],
        }
    )
    local = engine(
        LocalSourcesConfig(
            enabled=True, torrentio_enabled=True, zilean_enabled=True
        ),
        broker,
    )

    streams = run(local.fetch_streams("movie", "tt1254207"))
    assert len(streams) == 1
    assert streams[0]["behaviorHints"]["dowflowEngines"] == [
        "local_sources"
    ]


# ── 5. Metadata merge, order independent ────────────────────────────────


def stream(name: str, title: str, engine: str, **hints) -> dict:
    return {
        "name": name,
        "title": title,
        "infoHash": HASH_A,
        "fileIdx": 3,
        "behaviorHints": {"dowflowEngine": engine, **hints},
    }


def test_merge_is_identical_from_zilean_then_torznab_and_reverse() -> None:
    zilean = stream(
        "Zilean · 1080p",
        "Movie.2024.1080p.VFF.HDR.x264",
        "zilean",
    )
    torznab = stream(
        "Torznab · 2160p",
        "Movie.2024.2160p.MULTI.VO.HEVC",
        "torznab",
        filename="Movie.2024.2160p.mkv",
        videoSize=13 * 1024**3,
    )
    preferences = PreferencesConfig()

    first = rank_streams([copy.deepcopy(zilean), copy.deepcopy(torznab)], preferences)
    second = rank_streams(
        [copy.deepcopy(torznab), copy.deepcopy(zilean)], preferences
    )

    assert len(first) == len(second) == 1
    assert first == second
    hints = first[0]["behaviorHints"]
    assert hints["dowflowEngines"] == ["torznab", "zilean"]
    assert hints["dowflowDuplicateCount"] == 2
    assert hints["filename"] == "Movie.2024.2160p.mkv"
    assert hints["videoSize"] == 13 * 1024**3
    assert hints["dowflowResolution"] == 2160
    assert hints["dowflowAudioLanguages"] == ["en", "fr", "multi"]
    assert hints["dowflowCodecs"] == ["h264", "hevc"]
    assert first[0]["infoHash"] == HASH_A
    assert first[0]["fileIdx"] == 3


def test_merge_keeps_the_known_file_index() -> None:
    with_index = stream("Zilean · 1080p", "Movie.1080p", "zilean")
    without_index = stream("Torznab · 1080p", "Movie.1080p", "torznab")
    del without_index["fileIdx"]

    merged = rank_streams(
        [with_index, without_index], PreferencesConfig()
    )
    assert merged[0]["fileIdx"] == 3
