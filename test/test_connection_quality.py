"""The stream list must fit the measured connection, not just its quality."""

from __future__ import annotations

from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.core.ranking import (
    order_streams_for_connection,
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


def test_fast_line_keeps_4k_first() -> None:
    ordered = order_streams_for_connection(
        [_stream(720), _stream(1080), _stream(2160)], 20
    )

    assert _titles(ordered) == ["Film 2160p", "Film 1080p", "Film 720p"]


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
