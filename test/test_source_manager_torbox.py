"""Contract tests for the TorBox endpoints DowFlow relies on.

The field names and envelope follow the official TorBox API documentation:
``POST /v1/api/torrents/createtorrent`` is ``multipart/form-data`` with a
``magnet`` field, ``GET /v1/api/torrents/mylist`` takes ``id`` and
``bypass_cache``, and ``GET /v1/api/torrents/requestdl`` takes the key as the
``token`` query parameter.  These tests use ``httpx.MockTransport``: they prove
the request shape, not that a real TorBox account accepts it.
"""

import unittest
from urllib.parse import parse_qs

import httpx

from dowflow_extension.sources.providers import (
    DebridError,
    DebridPending,
    TorBoxProvider,
)


HEX = "0123456789abcdef0123456789abcdef01234567"
MAGNET = f"magnet:?xt=urn:btih:{HEX.upper()}&dn=Contract+Test"


class TorBoxContractTests(unittest.TestCase):
    def test_createtorrent_uses_multipart_form_data(self):
        seen = {}

        def handler(request):
            if request.url.path.endswith("/torrents/createtorrent"):
                seen["content_type"] = request.headers.get("content-type", "")
                seen["authorization"] = request.headers.get("authorization", "")
                seen["body"] = request.read().decode("utf-8", "replace")
                return httpx.Response(
                    200, json={"success": True, "data": {"torrent_id": 9}}
                )
            if request.url.path.endswith("/torrents/mylist"):
                seen["mylist"] = dict(request.url.params)
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "id": 9,
                            "download_state": "completed",
                            "files": [{"id": 5, "name": "Movie.mkv", "size": 10}],
                        },
                    },
                )
            if request.url.path.endswith("/torrents/requestdl"):
                seen["requestdl"] = dict(request.url.params)
                return httpx.Response(
                    200, json={"success": True, "data": "https://cdn.test/tb.mkv"}
                )
            return httpx.Response(404)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        result = TorBoxProvider("secret-token", client=client).resolve(MAGNET)

        self.assertEqual(result.files[0].url, "https://cdn.test/tb.mkv")
        self.assertEqual(result.files[0].size_bytes, 10)
        self.assertTrue(seen["content_type"].startswith("multipart/form-data"))
        self.assertIn("boundary=", seen["content_type"])
        self.assertEqual(seen["authorization"], "Bearer secret-token")
        self.assertIn('name="magnet"', seen["body"])
        self.assertIn("urn:btih:", seen["body"])
        self.assertNotIn("secret-token", seen["body"])
        self.assertEqual(seen["mylist"].get("id"), "9")
        self.assertEqual(seen["mylist"].get("bypass_cache"), "true")
        self.assertEqual(seen["requestdl"].get("token"), "secret-token")
        self.assertEqual(seen["requestdl"].get("torrent_id"), "9")
        self.assertEqual(seen["requestdl"].get("file_id"), "5")

    def test_error_string_is_reported_without_leaking_the_token(self):
        def handler(request):
            return httpx.Response(
                200, json={"success": False, "error": "Invalid token supplied"}
            )

        provider = TorBoxProvider(
            "secret-token", client=httpx.Client(transport=httpx.MockTransport(handler))
        )
        with self.assertRaises(DebridError) as raised:
            provider.resolve(MAGNET)

        self.assertEqual(raised.exception.kind, "auth")
        self.assertIn("Invalid token supplied", str(raised.exception))
        self.assertNotIn("secret-token", str(raised.exception))

    def test_error_list_is_reported_as_a_provider_error(self):
        def handler(request):
            return httpx.Response(
                200, json={"success": False, "error": ["first", "second"]}
            )

        provider = TorBoxProvider(
            "secret-token", client=httpx.Client(transport=httpx.MockTransport(handler))
        )
        with self.assertRaises(DebridError) as raised:
            provider.resolve(MAGNET)

        self.assertEqual(raised.exception.kind, "provider")
        self.assertIn("first", str(raised.exception))
        self.assertIn("second", str(raised.exception))

    def test_empty_file_list_is_pending_not_a_failure(self):
        def handler(request):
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
                            "download_state": "downloading",
                            "files": [],
                        },
                    },
                )
            return httpx.Response(404)

        provider = TorBoxProvider(
            "secret-token", client=httpx.Client(transport=httpx.MockTransport(handler))
        )
        with self.assertRaises(DebridPending) as raised:
            provider.resolve(MAGNET)

        self.assertEqual(raised.exception.retry_after, 5)
        self.assertIn("downloading", str(raised.exception))

    def test_createtorrent_accepts_the_documented_cached_shape(self):
        """The documented success envelope carries hash, torrent_id and auth_id."""

        def handler(request):
            if request.url.path.endswith("/torrents/createtorrent"):
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "error": None,
                        "detail": "Torrent Added Successfully",
                        "data": {
                            "hash": HEX,
                            "torrent_id": 9,
                            "auth_id": "auth",
                        },
                    },
                )
            if request.url.path.endswith("/torrents/mylist"):
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "id": 9,
                            "download_state": "cached",
                            "files": [{"id": 5, "name": "Movie.mkv", "size": 10}],
                        },
                    },
                )
            if request.url.path.endswith("/torrents/requestdl"):
                return httpx.Response(
                    200, json={"success": True, "data": "https://cdn.test/tb.mkv"}
                )
            return httpx.Response(404)

        provider = TorBoxProvider(
            "secret-token", client=httpx.Client(transport=httpx.MockTransport(handler))
        )
        result = provider.resolve(MAGNET)

        self.assertEqual(result.provider_id, "9")
        self.assertEqual(result.files[0].path, "Movie.mkv")


if __name__ == "__main__":
    unittest.main()
