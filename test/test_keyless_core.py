"""Tests for the local keyless core (no network, no Docker, no keys).

Every provider is exercised through an injected transport, and the HTTP surface
is served on a real loopback port so the Stremio routes are covered end to end.
"""

from __future__ import annotations

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from keyless_core.config import Settings
from keyless_core.http import Handler
from keyless_core.providers.apibay import ApibayProvider
from keyless_core.providers.base import Provider, SearchQuery
from keyless_core.providers.bitmagnet import BitmagnetProvider
from keyless_core.providers.prowlarr import ProwlarrProvider
from keyless_core.providers.torrents_api import TorrentsApiProvider
from keyless_core.service import KeylessCore
from keyless_core.streams import (
    build_stream,
    dedupe_key,
    info_hash_from_magnet,
    parse_size,
    quality_from_title,
)

HASH_A = "0123456789abcdef0123456789abcdef01234567"
HASH_B = "89abcdef0123456789abcdef0123456789abcdef"


def fake_transport(payload, calls: list | None = None):
    def send(url, method, body, headers):
        if calls is not None:
            calls.append({"url": url, "method": method, "body": body, "headers": headers})
        return payload if isinstance(payload, (bytes, str)) else json.dumps(payload)

    return send


def query(media_type="movie", item_id="tt0133093", **kwargs) -> SearchQuery:
    return SearchQuery(media_type=media_type, item_id=item_id, **kwargs)


class StaticProvider(Provider):
    name = "static"
    label = "Static"
    pools = ("wa", "loo")

    def __init__(self, streams, *, pools=("wa", "loo"), error: Exception | None = None):
        super().__init__("http://127.0.0.1:1", transport=fake_transport({}))
        self.pools = pools
        self.streams = streams
        self.error = error
        self.calls = 0

    def search(self, _query: SearchQuery) -> list[dict]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return list(self.streams)


# ── streams ───────────────────────────────────────────────────────────────────


def test_info_hash_and_magnet_roundtrip() -> None:
    stream = build_stream(
        provider="torrents_api",
        provider_label="torrents-api",
        title="Inception.2010.1080p.BluRay.x264-GROUP",
        info_hash=HASH_A.upper(),
        size="8.1 GB",
        seeders=412,
    )
    assert stream is not None
    assert stream["infoHash"] == HASH_A
    assert stream["url"].startswith("magnet:?xt=urn:btih:" + HASH_A)
    assert "1080p" in stream["name"]
    assert "8.1 GB" in stream["title"]
    assert "412 seeders" in stream["title"]
    assert stream["behaviorHints"]["videoSize"] == int(8.1 * 1024 ** 3)
    assert stream["behaviorHints"]["dowflowProvider"] == "torrents_api"
    assert info_hash_from_magnet(stream["url"]) == HASH_A


def test_stream_without_playable_source_is_dropped() -> None:
    assert build_stream(provider="p", provider_label="P", title="rien") is None


def test_size_and_quality_helpers() -> None:
    assert parse_size("1.5 GB") == int(1.5 * 1024 ** 3)
    assert parse_size(2048) == 2048
    assert parse_size("n/a") == 0
    assert quality_from_title("Film.2019.4K.HDR.mkv") == "2160p"
    assert quality_from_title("Film.2019.720p.WEB") == "720p"
    assert quality_from_title("Film sans indication") == ""


def test_dedupe_key_prefers_info_hash() -> None:
    left = {"infoHash": HASH_A, "name": "a"}
    right = {"infoHash": HASH_A.upper(), "name": "b"}
    assert dedupe_key(left) == dedupe_key(right)


# ── providers ────────────────────────────────────────────────────────────────


def test_torrents_api_reads_tolerant_rows() -> None:
    payload = {
        "results": [
            {"Name": "Film A 1080p", "InfoHash": HASH_A, "Size": "2 GB", "Seeders": "50"},
            {"title": "Film A 1080p", "hash": HASH_A.upper(), "size": 2048, "seeders": 900},
            {"name": "Lien mort", "link": "https://example.test/info"},
        ]
    }
    provider = TorrentsApiProvider("http://127.0.0.1:3010", transport=fake_transport(payload))
    streams = provider.search(query(title="Film A", year="2020"))
    assert len(streams) == 2
    assert {stream["infoHash"] for stream in streams} == {HASH_A}
    assert provider.last_count == 2


def test_torrents_api_is_skipped_without_a_url() -> None:
    provider = TorrentsApiProvider("", transport=fake_transport({"results": []}))
    assert provider.enabled is False
    assert provider.search(query()) == []


def test_apibay_reads_public_json_rows_and_drops_the_empty_answer() -> None:
    payload = [
        {
            "id": "1",
            "name": "Inception (2010) 1080p BrRip x264 - YIFY",
            "info_hash": HASH_A.upper(),
            "size": "1991613584",
            "seeders": "913",
        },
        {"id": "2", "name": "Inception 2010 2160p", "info_hash": HASH_B, "size": "9.5 GB", "seeders": "12"},
        {"id": "0", "name": "No results returned", "info_hash": "0" * 40, "seeders": "0"},
    ]
    calls: list = []
    provider = ApibayProvider("https://apibay.org", transport=fake_transport(payload, calls))
    streams = provider.search(query(title="Inception", year="2010"))

    assert [stream["infoHash"] for stream in streams] == [HASH_A, HASH_B]
    assert provider.last_count == 2
    assert "Inception+2010" in calls[0]["url"]
    # A browser agent is required: the JSON endpoint answers 403 to urllib.
    assert "Mozilla" in calls[0]["headers"]["User-Agent"]


def test_apibay_builds_an_episode_query_and_retries_without_the_year() -> None:
    calls: list = []
    empty = [{"id": "0", "name": "No results returned", "info_hash": "0" * 40}]
    hits = [{"id": "3", "name": "Old Film 1994 720p", "info_hash": HASH_B, "seeders": "4"}]
    answers = iter([empty, hits])

    def send(url, method, body, headers):
        calls.append(url)
        return json.dumps(next(answers))

    provider = ApibayProvider("https://apibay.org", transport=send)
    assert len(provider.search(query(title="Old Film", year="1994"))) == 1
    assert "Old+Film+1994" in calls[0]
    assert calls[1].endswith("q=Old+Film")

    episode_calls: list = []
    provider = ApibayProvider("https://apibay.org", transport=fake_transport(hits, episode_calls))
    provider.search(query(media_type="series", item_id="tt0903747", title="Breaking Bad", season=1, episode=2))
    assert "Breaking+Bad+S01E02" in episode_calls[0]["url"]


def test_apibay_without_a_title_makes_no_request() -> None:
    calls: list = []
    provider = ApibayProvider("https://apibay.org", transport=fake_transport([], calls))
    assert provider.search(query(title="")) == []
    assert calls == []


def test_core_resolves_a_title_for_a_bare_imdb_id() -> None:
    class Recorder(Provider):
        name = "recorder"
        label = "Recorder"

        def __init__(self) -> None:
            super().__init__("http://127.0.0.1:1", transport=fake_transport({}))
            self.queries: list[SearchQuery] = []

        def search(self, request: SearchQuery) -> list[dict]:
            self.queries.append(request)
            return []

    class Resolver:
        def resolve(self, media_type: str, item_id: str):
            assert (media_type, item_id) == ("movie", "tt1375666")
            return "Inception", "2010"

    provider = Recorder()
    core = KeylessCore(Settings(cache_ttl=0), providers=[provider], resolver=Resolver())
    core.search("movie", "tt1375666")

    assert provider.queries[0].title == "Inception"
    assert provider.queries[0].year == "2010"
    assert provider.queries[0].search_text == "Inception 2010"


def test_series_id_splits_season_and_episode_before_the_lookup() -> None:
    class Recorder(Provider):
        name = "recorder"
        label = "Recorder"

        def __init__(self) -> None:
            super().__init__("http://127.0.0.1:1", transport=fake_transport({}))
            self.queries: list[SearchQuery] = []

        def search(self, request: SearchQuery) -> list[dict]:
            self.queries.append(request)
            return []

    class Resolver:
        def resolve(self, media_type: str, item_id: str):
            assert (media_type, item_id) == ("series", "tt0903747")
            return "Breaking Bad", "2008–2013"

    provider = Recorder()
    core = KeylessCore(Settings(cache_ttl=0), providers=[provider], resolver=Resolver())
    core.search("series", "tt0903747:1:2")

    sent = provider.queries[0]
    assert sent.item_id == "tt0903747"
    assert sent.imdb_id == "tt0903747"
    assert (sent.season, sent.episode) == (1, 2)
    # An episode query keeps the show's year out of the words.
    assert sent.search_text == "Breaking Bad"


def test_prowlarr_sends_local_api_key_and_uses_imdb() -> None:
    calls: list = []
    payload = [
        {"title": "Film B 2160p", "magnetUrl": f"magnet:?xt=urn:btih:{HASH_B}", "size": 10**10, "seeders": 12}
    ]
    provider = ProwlarrProvider(
        "http://127.0.0.1:9696",
        api_key="local-key",
        transport=fake_transport(payload, calls),
    )
    streams = provider.search(query(media_type="series", item_id="tt0944947", season=1, episode=2))
    assert len(streams) == 1
    assert streams[0]["infoHash"] == HASH_B
    assert calls[0]["headers"]["X-Api-Key"] == "local-key"
    assert "imdbId=tt0944947" in calls[0]["url"]
    assert "type=tvsearch" in calls[0]["url"]
    assert "seasonNumber=1" in calls[0]["url"]


def test_prowlarr_needs_its_key() -> None:
    provider = ProwlarrProvider("http://127.0.0.1:9696", api_key="")
    assert provider.enabled is False


def test_bitmagnet_walks_the_graphql_answer() -> None:
    payload = {
        "data": {
            "torrentContent": {
                "items": [
                    {"infoHash": HASH_A, "name": "Film C 720p", "size": 800, "seeders": 3},
                    {"infoHash": "", "name": "vide"},
                ]
            }
        }
    }
    provider = BitmagnetProvider("http://127.0.0.1:3333", transport=fake_transport(payload))
    streams = provider.search(query(title="Film C"))
    assert [stream["infoHash"] for stream in streams] == [HASH_A]
    assert BitmagnetProvider("").enabled is False


# ── service ──────────────────────────────────────────────────────────────────


def test_service_dedupes_across_providers_and_sorts_by_seeders() -> None:
    first = build_stream(
        provider="a", provider_label="A", title="Film 1080p", info_hash=HASH_A, size="2 GB", seeders=10
    )
    richer = build_stream(
        provider="b", provider_label="B", title="Film 1080p", info_hash=HASH_A, size="2 GB", seeders=800
    )
    other = build_stream(
        provider="b", provider_label="B", title="Film 2160p", info_hash=HASH_B, size="20 GB", seeders=5
    )
    private_a = StaticProvider([first], pools=("wa",))
    private_b = StaticProvider([richer, other], pools=("loo",))

    core = KeylessCore(Settings(), providers=[private_a, private_b])
    result = core.search("movie", "tt0133093", pool="all", limit=10)

    assert result["meta"]["counts"]["raw"] == 3
    assert result["meta"]["counts"]["returned"] == 2
    assert result["streams"][0]["infoHash"] == HASH_A
    assert "800 seeders" in result["streams"][0]["title"]
    assert result["meta"]["cache_hit"] is False


def test_pool_filtering_matches_provider_declaration() -> None:
    wa_only = StaticProvider(
        [build_stream(provider="a", provider_label="A", title="x 1080p", info_hash=HASH_A, seeders=1)],
        pools=("wa",),
    )
    both = StaticProvider(
        [build_stream(provider="b", provider_label="B", title="x 720p", info_hash=HASH_B, seeders=1)],
        pools=("wa", "loo"),
    )
    core = KeylessCore(Settings(cache_ttl=0), providers=[wa_only, both])

    assert [provider.name for provider in core.providers_for("wa")] == ["static", "static"]
    assert core.providers_for("loo") == [both]
    assert core.search("movie", "tt1", pool="loo")["meta"]["counts"]["providers_attempted"] == 1
    assert core.search("movie", "tt2", pool="inconnu")["meta"]["pool"] == "all"


def test_broken_provider_is_reported_and_does_not_block_others() -> None:
    broken = StaticProvider([], error=RuntimeError("brique hors ligne"))
    working = StaticProvider(
        [build_stream(provider="b", provider_label="B", title="x 1080p", info_hash=HASH_A, seeders=1)]
    )
    core = KeylessCore(Settings(cache_ttl=0), providers=[broken, working])
    result = core.search("movie", "tt0133093")

    assert len(result["streams"]) == 1
    assert result["meta"]["errors"][0]["provider"] == "static"
    assert "hors ligne" in result["meta"]["errors"][0]["message"]
    assert result["meta"]["counts"]["providers_answered"] == 1


def test_cache_avoids_a_second_fanout() -> None:
    provider = StaticProvider(
        [build_stream(provider="a", provider_label="A", title="x 1080p", info_hash=HASH_A, seeders=1)]
    )
    core = KeylessCore(Settings(cache_ttl=600), providers=[provider])

    first = core.search("movie", "tt0133093")
    second = core.search("movie", "tt0133093")

    assert provider.calls == 1
    assert second["meta"]["cache_hit"] is True
    assert second["streams"] == first["streams"]


def test_limit_is_capped_by_settings() -> None:
    streams = [
        build_stream(provider="a", provider_label="A", title=f"x {index} 1080p", info_hash=HASH_A, seeders=index)
        for index in range(1)
    ]
    assert streams
    core = KeylessCore(Settings(limit=1, cache_ttl=0), providers=[StaticProvider(streams)])
    assert core.search("movie", "tt1", limit=500)["meta"]["limit"] == 1


def test_health_lists_providers_and_hides_the_key() -> None:
    settings = Settings(prowlarr_url="http://127.0.0.1:9696", prowlarr_api_key="secret")
    core = KeylessCore(settings, providers=[ProwlarrProvider("", api_key="")])
    health = core.health()

    assert health["bind"] == "127.0.0.1:7010"
    assert health["providers"][0]["id"] == "prowlarr"
    assert "secret" not in json.dumps(health)


def test_non_loopback_bind_is_refused() -> None:
    assert Settings(host="0.0.0.0").validated().host == "127.0.0.1"


# ── HTTP surface ─────────────────────────────────────────────────────────────


@pytest.fixture()
def running_core():
    provider = StaticProvider(
        [build_stream(provider="a", provider_label="A", title="x 1080p", info_hash=HASH_A, seeders=7)]
    )
    core = KeylessCore(Settings(cache_ttl=0), providers=[provider])
    handler = type("TestHandler", (Handler,), {"core": core, "quiet": True})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield base, provider
    finally:
        server.shutdown()
        server.server_close()


def _get(url: str) -> dict:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def test_http_manifest_is_a_stream_addon(running_core) -> None:
    base, _provider = running_core
    manifest = _get(base + "/manifest.json")
    assert manifest["id"] == "org.dowflow.keyless.local"
    assert manifest["resources"] == ["stream"]
    assert set(manifest["types"]) == {"movie", "series"}


def test_http_stream_route_returns_stremio_streams(running_core) -> None:
    base, provider = running_core
    payload = _get(base + "/stream/movie/tt0133093.json?pool=wa&limit=5")
    assert len(payload["streams"]) == 1
    assert payload["streams"][0]["infoHash"] == HASH_A
    assert payload["meta"]["counts"]["returned"] == 1
    assert provider.calls == 1


def test_http_health_and_unknown_routes(running_core) -> None:
    base, _provider = running_core
    assert _get(base + "/health")["service"] == "DowFlow keyless core"
    with pytest.raises(urllib.error.HTTPError):
        _get(base + "/stream/book/tt1.json")
