import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from dowflow_extension.app import create_app
from dowflow_extension.delivery import (
    ExtensionConfig,
    SourcesConfig,
    load_extension_config,
    save_extension_config,
)
from dowflow_extension.settings import Settings
from dowflow_extension.sources import SourceManager, SourceStore
from dowflow_extension.sources.providers import (
    AllDebridProvider,
    DebridError,
    DebridPending,
    RealDebridProvider,
    TorBoxProvider,
)
from dowflow_extension.sources.torrents import (
    extract_hashes,
    extract_torrent_inputs,
    to_magnet_uri,
)

HEX = "0123456789abcdef0123456789abcdef01234567"
HEX2 = "89abcdef0123456789abcdef0123456789abcdef"
BASE32 = base64.b32encode(bytes.fromhex(HEX2)).decode("ascii").rstrip("=")
MAGNET = (
    f"magnet:?xt=urn:btih:{HEX.upper()}&dn=The+Movie+2026&tr=https%3A%2F%2Ftracker.test"
)


def _client_with(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


class TorrentInputTests(unittest.TestCase):
    def test_extracts_hex_base32_and_deduplicates(self):
        text = f"{MAGNET}\n{HEX}\nmagnet:?xt=urn:btih:{BASE32}&dn=Second"
        parsed = extract_torrent_inputs(text)

        self.assertEqual([item.hash for item in parsed], [HEX, HEX2])
        self.assertEqual(parsed[0].display_name, "The Movie 2026")
        self.assertEqual(parsed[0].trackers, ("https://tracker.test",))
        self.assertEqual(parsed[1].kind, "magnet")

    def test_magnet_rewrite_keeps_extra_parameters(self):
        source = f"magnet:?xt=urn:btih:{HEX.upper()}&dn=Film&tr=https%3A%2F%2Fa&x=1"
        rewritten = to_magnet_uri(source)

        self.assertIn(f"xt=urn:btih:{HEX}", rewritten)
        self.assertIn("dn=Film", rewritten)
        self.assertIn("tr=https%3A%2F%2Fa", rewritten)
        self.assertIn("x=1", rewritten)

    def test_rejects_non_torrent_text(self):
        self.assertEqual(extract_hashes("not a source"), [])


class SourceStoreTests(unittest.TestCase):
    def test_deduplicates_collections_and_cascades(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SourceStore(Path(tmp) / "sources.db")
            first, created = store.add_source(HEX, MAGNET, display_name="Film")
            self.assertTrue(created)
            second, created = store.add_source(
                HEX.upper(), MAGNET, display_name="Another name"
            )
            self.assertFalse(created)
            self.assertEqual(first.id, second.id)
            self.assertEqual(second.display_name, "Film")

            self.assertEqual(store.replace_files(first.id, [
                {"index": 1, "path": "Film.mkv", "size_bytes": 42},
                {"index": 2, "path": "notes.txt", "size_bytes": 3},
            ]), 2)
            self.assertEqual(len(store.get_files(first.id)), 2)

            collection, created = store.create_collection("Watchlist")
            self.assertTrue(created)
            self.assertTrue(store.add_to_collection(collection["id"], first.id))
            self.assertFalse(store.add_to_collection(collection["id"], first.id))
            self.assertEqual(store.list_collections()[0]["source_count"], 1)

            self.assertEqual(store.stats()["sources"], 1)
            self.assertTrue(store.delete_source(first.id))
            self.assertEqual(store.stats()["files"], 0)
            self.assertEqual(store.stats()["collections"], 1)


class FakeDebridTests(unittest.TestCase):
    def test_realdebrid_request_flow(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, request.url.path))
            if request.url.path.endswith("/torrents/addMagnet"):
                return httpx.Response(201, json={"id": "TORRENT1"})
            if request.url.path.endswith("/torrents/selectFiles/TORRENT1"):
                return httpx.Response(204)
            if request.url.path.endswith("/torrents/info/TORRENT1"):
                return httpx.Response(
                    200,
                    json={
                        "status": "downloaded",
                        "files": [
                            {"id": 7, "path": "/Movie.mkv", "bytes": 123, "selected": 1}
                        ],
                        "links": ["https://real-debrid.com/d/ABC"],
                    },
                )
            if request.url.path.endswith("/unrestrict/link"):
                return httpx.Response(
                    200,
                    json={
                        "download": "https://cdn.test/movie.mkv",
                        "filename": "Movie.mkv",
                        "filesize": 123,
                    },
                )
            return httpx.Response(404)

        provider = RealDebridProvider("token", client=_client_with(handler))
        result = provider.resolve(MAGNET)
        self.assertEqual(result.provider, "realdebrid")
        self.assertEqual(result.files[0].url, "https://cdn.test/movie.mkv")
        self.assertIn(("POST", "/rest/1.0/torrents/addMagnet"), seen)

    def test_alldebrid_request_flow(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/magnet/upload"):
                return httpx.Response(
                    200, json={"status": "success", "data": {"magnets": [{"id": 42}]}}
                )
            if request.url.path.endswith("/magnet/status"):
                return httpx.Response(
                    200,
                    json={
                        "status": "success",
                        "data": {
                            "magnets": {
                                "id": 42,
                                "status": "Ready",
                                "statusCode": 4,
                                "files": [
                                    {"n": "Movie.mkv", "s": 123, "l": "https://ad.test/f/1"}
                                ],
                            }
                        },
                    },
                )
            if request.url.path.endswith("/link/unlock"):
                return httpx.Response(
                    200,
                    json={
                        "status": "success",
                        "data": {
                            "link": "https://cdn.test/ad.mkv",
                            "filename": "Movie.mkv",
                            "filesize": 123,
                        },
                    },
                )
            return httpx.Response(404)

        result = AllDebridProvider("token", client=_client_with(handler)).resolve(MAGNET)
        self.assertEqual(result.files[0].url, "https://cdn.test/ad.mkv")

    def test_torbox_request_flow(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/torrents/createtorrent"):
                return httpx.Response(
                    200, json={"success": True, "data": {"torrent_id": 9}}
                )
            if request.url.path.endswith("/torrents/mylist"):
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "id": 9,
                            "download_state": "completed",
                            "files": [{"id": 5, "name": "Movie.mkv", "size": 123}],
                        },
                    },
                )
            if request.url.path.endswith("/torrents/requestdl"):
                return httpx.Response(
                    200, json={"success": True, "data": "https://cdn.test/tb.mkv"}
                )
            return httpx.Response(404)

        result = TorBoxProvider("token", client=_client_with(handler)).resolve(MAGNET)
        self.assertEqual(result.files[0].url, "https://cdn.test/tb.mkv")


class SourceManagerTests(unittest.TestCase):
    def test_resolve_stores_files_and_links(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/torrents/addMagnet"):
                return httpx.Response(201, json={"id": "T1"})
            if "/torrents/selectFiles/" in request.url.path:
                return httpx.Response(204)
            if "/torrents/info/" in request.url.path:
                return httpx.Response(
                    200,
                    json={
                        "status": "downloaded",
                        "files": [{"id": 1, "path": "/Movie.mkv", "bytes": 9, "selected": 1}],
                        "links": ["https://real-debrid.com/d/X"],
                    },
                )
            if request.url.path.endswith("/unrestrict/link"):
                return httpx.Response(
                    200,
                    json={"download": "https://cdn.test/m.mkv", "filename": "Movie.mkv"},
                )
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as tmp:
            manager = SourceManager(
                Path(tmp) / "sources.db",
                SourcesConfig(
                    enabled=True,
                    provider="realdebrid",
                    realdebrid_token="test-token",
                ),
            )
            added = manager.add_text(MAGNET)
            self.assertEqual(added["parsed"], 1)
            self.assertEqual(
                added["added"][0]["metadata"]["trackers"], ["https://tracker.test"]
            )
            source_id = added["added"][0]["id"]
            # B2.1a: the BEP-3 list must exist and stay authoritative; a magnet
            # alone has no file index a provider link could be mapped to.
            manager.store.apply_metadata(
                source_id,
                name="Movie",
                total_size=9,
                files=[{"index": 0, "path": "Movie.mkv", "size_bytes": 9}],
                metadata={"metadata_source": "bep9"},
            )
            provider = RealDebridProvider("test-token", client=_client_with(handler))
            with patch("dowflow_extension.sources.debrid.build_provider", return_value=provider):
                resolved = manager.resolve(source_id)
            self.assertEqual(resolved["files"][0]["path"], "Movie.mkv")
            self.assertEqual(len(manager.links(source_id)), 1)
            self.assertEqual(manager.status()["stats"]["sources"], 1)


class SourceApiTests(unittest.TestCase):
    def test_provider_validation_is_read_only_and_same_origin_only(self):
        class FakeAccountProvider:
            def account(self):
                return {
                    "provider": "realdebrid",
                    "username": "tester",
                    "account_type": "premium",
                    "premium": True,
                    "premium_seconds": 3600,
                    "expiration": "2026-12-31T00:00:00Z",
                }

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(
                Settings(
                    db_path=root / "dowflow.db",
                    sources_db_path=root / "sources.db",
                    secret=b"test-secret",
                    config_path=root / "config.json",
                ),
                config_path=root / "config.json",
            )
            client = TestClient(app)
            configured = client.post(
                "/api/config",
                json={
                    "sources": {
                        "enabled": True,
                        "provider": "realdebrid",
                        "realdebrid_token": "secret-token",
                    }
                },
            )
            self.assertEqual(configured.status_code, 200)

            denied = client.get(
                "/api/sources/providers/realdebrid/validate",
                headers={"Origin": "https://malicious.example"},
            )
            self.assertEqual(denied.status_code, 403)

            with patch(
                "dowflow_extension.sources.manager.build_provider",
                return_value=FakeAccountProvider(),
            ):
                validated = client.get(
                    "/api/sources/providers/realdebrid/validate"
                )
            self.assertEqual(validated.status_code, 200, validated.text)
            self.assertTrue(validated.json()["ok"])
            self.assertTrue(validated.json()["premium"])
            self.assertNotIn("secret-token", validated.text.lower())
            # The read-only check must not create the source database or a job.
            self.assertFalse((root / "sources.db").exists())

    def test_config_roundtrip_and_import_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = ExtensionConfig(
                sources=SourcesConfig(
                    enabled=True,
                    provider="realdebrid",
                    realdebrid_token="secret-token",
                )
            )
            save_extension_config(config, root / "config.json")
            loaded = load_extension_config(root / "config.json")
            self.assertEqual(loaded.sources.provider, "realdebrid")
            self.assertTrue(loaded.sources.realdebrid_token)
            self.assertNotIn("secret-token", json.dumps(loaded.public_dict()))
            self.assertTrue((root / "config.json").is_file())

    def test_source_api_lists_and_reuses_the_local_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = Settings(
                db_path=root / "dowflow.db",
                sources_db_path=root / "sources.db",
                secret=b"test-secret",
                config_path=root / "config.json",
            )
            (root / "dowflow.db").write_bytes(b"existing-user-database")
            app = create_app(settings, config_path=root / "config.json")
            client = TestClient(app)

            disabled = client.post("/api/sources", json={"text": MAGNET})
            self.assertEqual(disabled.status_code, 400)

            configured = client.post(
                "/api/config",
                json={
                    "sources": {
                        "enabled": True,
                        "provider": "realdebrid",
                        "realdebrid_token": "secret-token",
                    }
                },
            )
            self.assertEqual(configured.status_code, 200)
            self.assertTrue(configured.json()["sources"]["realdebrid_configured"])
            self.assertNotIn("secret-token", configured.text)

            first = client.post("/api/sources", json={"text": MAGNET})
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json()["parsed"], 1)
            second = client.post("/api/sources", json={"text": MAGNET + "\n" + HEX})
            self.assertEqual(second.status_code, 200)
            self.assertEqual(second.json()["duplicates"], 1)

            listed = client.get("/api/sources")
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(len(listed.json()["sources"]), 1)

            collection = client.post(
                "/api/collections", json={"name": "Later", "description": "Queue"}
            )
            self.assertEqual(collection.status_code, 200)
            collection_id = collection.json()["collection"]["id"]
            source_id = listed.json()["sources"][0]["id"]
            added = client.post(
                f"/api/collections/{collection_id}/sources",
                json={"source_id": source_id},
            )
            self.assertEqual(added.status_code, 200)
            filtered = client.get(f"/api/sources?collection_id={collection_id}")
            self.assertEqual(len(filtered.json()["sources"]), 1)

            # The existing DowFlow database is never migrated or rewritten.
            self.assertEqual((root / "dowflow.db").read_bytes(), b"existing-user-database")

            page = client.get("/sources")
            self.assertEqual(page.status_code, 200)
            self.assertIn("Source Manager", page.text)
            config_page = client.get("/dowflow/config")
            self.assertEqual(config_page.status_code, 200)
            self.assertIn("Source Manager", config_page.text)
            self.assertIn('href="/sources"', config_page.text)

            denied = client.get(
                "/api/sources", headers={"Origin": "https://malicious.example"}
            )
            self.assertEqual(denied.status_code, 403)

            # A new app instance must read the same additive database.
            reopened = TestClient(create_app(settings, config_path=root / "config.json"))
            self.assertEqual(len(reopened.get("/api/sources").json()["sources"]), 1)

    def test_resolve_maps_provider_failures_without_blocking_other_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = create_app(
                Settings(
                    db_path=root / "dowflow.db",
                    sources_db_path=root / "sources.db",
                    secret=b"test-secret",
                    config_path=root / "config.json",
                ),
                config_path=root / "config.json",
            )
            client = TestClient(app)
            manager = client.app.state.sources

            cases = [
                (DebridError("clé refusée", kind="auth"), 403, None),
                (DebridError("quota", kind="rate_limit", retry_after=7), 429, "7"),
                (DebridError("réseau", kind="network"), 503, None),
                (DebridError("amont", kind="upstream"), 502, None),
                (DebridError("association requise", kind="mapping"), 422, None),
                (DebridPending("préparation", retry_after=3), 409, "3"),
            ]
            for exc, expected, retry_after in cases:
                with self.subTest(exc=type(exc).__name__, status=expected):
                    with patch.object(manager, "resolve", side_effect=exc):
                        response = client.post("/api/sources/1/resolve", json={})
                    self.assertEqual(response.status_code, expected)
                    self.assertNotIn("secret-token", response.text.lower())
                    if retry_after:
                        self.assertEqual(response.headers.get("Retry-After"), retry_after)

            # The failure is local to the resolve request; health remains usable.
            self.assertEqual(client.get("/health").status_code, 200)


if __name__ == "__main__":
    unittest.main()
