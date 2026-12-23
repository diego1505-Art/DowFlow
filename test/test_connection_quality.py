"""The stream list must fit the measured connection, not just its quality."""

from __future__ import annotations

from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.core.ranking import (
    extract_features,
    order_streams_for_connection,
    rank_streams,
    resolution_for_speed,
)
from dowflow_extension.delivery import PreferencesConfig
from dowflow_extension.settings import Settings


def _stream(resolution: int | None = None, title: str | None = None) -> dict:
    if title is None:
        title = "Film" if resolution is None else f"Film {resolution}p"
    return {
        "name": "DowFlow",
        "title": title,
        "url": "http://127.0.0.1:8765/stream",
    }


def _titles(streams: list[dict]) -> list[str]:
    return [stream["title"] for stream in streams]


def test_resolution_for_speed_keeps_a_margin() -> None:
    assert resolution_for_speed(0) is None
    assert resolution_for_speed(0.4) == 360
    assert resolution_for_speed(1.5) == 480
    assert resolution_for_speed(3.49) == 720
    assert resolution_for_speed(8) == 1080
    assert resolution_for_speed(20) == 2160


def test_slow_line_removes_sources_above_720p() -> None:
    streams = [
        _stream(2160),
        _stream(1080),
        _stream(720),
        _stream(480),
    ]

    ordered = order_streams_for_connection(streams, 3.49)

    assert _titles(ordered) == ["Film 720p", "Film 480p"]


def test_fast_line_keeps_the_ranked_order() -> None:
    ordered = order_streams_for_connection(
        [_stream(720), _stream(1080), _stream(2160)], 20
    )

    # The ranking already put the preferred language, codec and seeders in
    # order: sorting by resolution again brought the 4K English release back
    # above the French 1080p one.
    assert _titles(ordered) == ["Film 720p", "Film 1080p", "Film 2160p"]


def test_unknown_sources_are_removed_when_stable_exists() -> None:
    ordered = order_streams_for_connection(
        [_stream(1080), _stream(None, "Lien direct"), _stream(720)], 3.49
    )

    assert _titles(ordered) == ["Film 720p"]


def test_unknown_sources_stay_when_no_stable_source_exists() -> None:
    ordered = order_streams_for_connection(
        [_stream(1080), _stream(None, "Lien direct")], 3.49
    )

    assert _titles(ordered) == ["Lien direct", "Film 1080p\n⚠ connexion lente"]


def test_high_resolution_only_keeps_the_lightest_one() -> None:
    ordered = order_streams_for_connection([_stream(2160), _stream(1080)], 3.49)

    assert _titles(ordered) == ["Film 1080p\n⚠ connexion lente"]


def test_hevc_720p_is_dropped_when_an_h264_720p_exists() -> None:
    ordered = order_streams_for_connection(
        [
            _stream(720, "Film.2026.720p.10bit.x265.HEVC"),
            _stream(720, "Film.2026.720p.WEBRip-LAMA"),
        ],
        3.49,
    )

    assert _titles(ordered) == ["Film.2026.720p.WEBRip-LAMA"]


def test_explicit_quality_is_never_overridden() -> None:
    streams = [_stream(2160), _stream(720)]

    ordered = order_streams_for_connection(
        streams, 3.49, preferred_quality="2160p"
    )

    assert ordered == streams
    assert "connexion lente" not in ordered[0]["title"]


def test_cyrillic_p_is_read_as_a_resolution() -> None:
    ordered = order_streams_for_connection(
        [_stream(None, "Clayface 2026 Rus 1080р WEBRip")], 3.49
    )

    assert ordered[0]["title"].endswith("⚠ connexion lente")


def test_description_only_stream_is_still_labelled() -> None:
    stream = {
        "name": "DowFlow",
        "description": "Clayface.2026.1080p.WEB-DL",
    }

    ordered = order_streams_for_connection([stream], 3.49)

    assert ordered[0]["title"] == "Clayface.2026.1080p.WEB-DL\n⚠ connexion lente"


def _ranked(names: list[tuple[str, str]], preferences: PreferencesConfig | None = None) -> list[str]:
    streams = [
        {
            "name": name,
            "url": f"https://cdn.example/{index}.mkv",
            "behaviorHints": {"filename": filename, "videoSize": 4 * 1024**3},
        }
        for index, (name, filename) in enumerate(names)
    ]
    return [stream["name"] for stream in rank_streams(streams, preferences or PreferencesConfig())]


def test_codec_detection_accepts_spaces_and_dashes() -> None:
    for title in ("Movie.2026.1080p.H 264", "Movie.2026.H-264", "Movie.H264"):
        assert extract_features({"title": title}).codec == "h264"
    for title in ("Movie.2026.1080p.H 265", "Movie.2026.H-265", "Movie.HEVC"):
        assert extract_features({"title": title}).codec == "hevc"


def test_h264_outranks_hevc_10bit_for_web_playback() -> None:
    names = [
        ("HEVC", "Fate.Zero.S01E01.VOSTFR.1080p.10bits.x265.AAC.mkv"),
        ("H264", "Fate.Zero.S01E01.VOSTFR.1080p.H 264.AAC.mkv"),
    ]

    assert _ranked(names)[0] == "H264"
    # A stored prefer_hevc=true must not push the slow software transcode back
    # on top: the WebView cannot decode HEVC at all.
    assert _ranked(names, PreferencesConfig(prefer_hevc=True))[0] == "H264"


def test_4k_hdr_hevc_does_not_outrank_1080p_h264() -> None:
    names = [
        ("4K", "Movie.2026.2160p.DV.HDR.10bit.HEVC.mkv"),
        ("1080p", "Movie.2026.1080p.H 264.mkv"),
    ]

    assert _ranked(names)[0] == "1080p"


def test_preferred_french_audio_outranks_english_4k() -> None:
    streams = [
        {
            "name": "EN 4K",
            "title": "Movie.2026.2160p.WEB-DL.H.264.Atmos",
            "url": "https://cdn.example/en.mp4",
            "behaviorHints": {
                "filename": "Movie.2026.2160p.H264.mkv",
                "videoSize": 20 * 1024**3,
            },
        },
        {
            "name": "FR 1080p",
            "title": "Movie.2026.1080p.WEB-DL.H.264.TRUEFRENCH",
            "url": "https://cdn.example/fr.mp4",
            "behaviorHints": {
                "filename": "Movie.2026.1080p.H264.TRUEFRENCH.mkv",
                "videoSize": 8 * 1024**3,
            },
        },
    ]
    ranked = rank_streams(
        streams, PreferencesConfig(preferred_audio_languages=("fr",))
    )
    assert ranked[0]["name"] == "FR 1080p"
    # The connection filter must not undo that order on a fast line.
    ordered = order_streams_for_connection(ranked, 34.4)
    assert ordered[0]["name"] == "FR 1080p"


def test_dead_and_weak_torrents_go_below_seeded_ones() -> None:
    def torrent(name: str, seeders: int) -> dict:
        return {
            "name": name,
            "title": f"Movie.2026.1080p.WEB-DL.H.264 👤 {seeders} 💾 8 GB",
            "infoHash": name.lower().ljust(40, "a"),
            "behaviorHints": {
                "filename": f"Movie.{name}.1080p.mkv",
                "videoSize": 8 * 1024**3,
            },
        }

    ranked = rank_streams(
        [torrent("DEAD", 0), torrent("ONE", 1), torrent("ALIVE", 250)],
        PreferencesConfig(),
    )
    assert [stream["name"] for stream in ranked] == ["ALIVE", "ONE", "DEAD"]


def test_subfrench_marks_french_subtitles_not_french_audio() -> None:
    features = extract_features(
        {"name": "Film.2026.1080p.SUBFRENCH.WEB-DL"}
    )
    assert "fr" in features.subtitle_languages
    assert "fr" not in features.audio_languages


class _Search:
    def __init__(self, streams: list[dict], quality: str = "auto") -> None:
        self._streams = streams
        self.preferences = PreferencesConfig(preferred_quality=quality)

    async def search(
        self, media_type: str, item_id: str, *, bypass_cache: bool = False
    ):
        return {"streams": self._streams, "meta": {"partial": False}}


def _client(
    tmp_path,
    monkeypatch,
    streams: list[dict],
    *,
    quality: str = "auto",
) -> TestClient:
    monkeypatch.setattr(
        "dowflow_extension.app._measured_connection_speed", lambda: 3.49
    )
    settings = Settings(
        db_path=tmp_path / "dowflow.db",
        secret=b"test-secret",
        comet_url="http://127.0.0.1:9",
        comet_timeout=1.0,
        token_ttl=60,
    )
    app = create_app(settings)
    app.state.unified = _Search(streams, quality)
    return TestClient(app)


def test_stream_route_filters_heavy_and_hevc_sources(
    tmp_path, monkeypatch
) -> None:
    client = _client(
        tmp_path,
        monkeypatch,
        [
            _stream(1080),
            _stream(720, "Film.2026.720p.10bit.x265.HEVC"),
            _stream(720, "Film.2026.720p.WEBRip-LAMA"),
            _stream(None, "Lien direct"),
        ],
    )

    response = client.get("/stream/movie/tt1234567.json")

    assert response.status_code == 200
    assert _titles(response.json()["streams"]) == [
        "Film.2026.720p.WEBRip-LAMA"
    ]


def test_stream_route_respects_an_explicit_quality(tmp_path, monkeypatch) -> None:
    streams = [
        _stream(1080),
        _stream(720),
    ]
    client = _client(tmp_path, monkeypatch, streams, quality="1080p")

    response = client.get("/stream/movie/tt1234567.json")

    assert response.status_code == 200
    assert _titles(response.json()["streams"]) == ["Film 1080p", "Film 720p"]
