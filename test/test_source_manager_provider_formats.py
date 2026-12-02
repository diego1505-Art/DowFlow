"""Lock the Real-Debrid and AllDebrid request formats.

TorBox needs ``multipart/form-data``; Real-Debrid and AllDebrid use regular
``application/x-www-form-urlencoded`` forms.  These tests make sure the TorBox
fix did not change the other two providers.
"""

import unittest
from urllib.parse import parse_qs

import httpx

from dowflow_extension.sources.providers import (
    AllDebridProvider,
    RealDebridProvider,
)


HEX = "0123456789abcdef0123456789abcdef01234567"
MAGNET = f"magnet:?xt=urn:btih:{HEX.upper()}&dn=Contract+Test"


class ProviderRequestFormatTests(unittest.TestCase):
    def test_realdebrid_keeps_urlencoded_forms(self):
        seen = {}

        def handler(request):
            if request.url.path.endswith("/torrents/addMagnet"):
                seen["content_type"] = request.headers.get("content-type", "")
                seen["body"] = request.read().decode("utf-8", "replace")
                return httpx.Response(201, json={"id": "T1"})
            if "/torrents/selectFiles/" in request.url.path:
                return httpx.Response(204)
            if "/torrents/info/" in request.url.path:
                return httpx.Response(
                    200,
                    json={
                        "status": "downloaded",
                        "files": [
                            {"id": 1, "path": "/Movie.mkv", "bytes": 9, "selected": 1}
                        ],
                        "links": ["https://real-debrid.com/d/X"],
                    },
                )
            if request.url.path.endswith("/unrestrict/link"):
                return httpx.Response(
                    200,
                    json={
                        "download": "https://cdn.test/m.mkv",
                        "filename": "Movie.mkv",
                        "filesize": 9,
                    },
                )
            return httpx.Response(404)

        provider = RealDebridProvider(
            "token", client=httpx.Client(transport=httpx.MockTransport(handler))
        )
        result = provider.resolve(MAGNET)

        self.assertEqual(result.files[0].url, "https://cdn.test/m.mkv")
        self.assertTrue(
            seen["content_type"].startswith("application/x-www-form-urlencoded")
        )
        self.assertEqual(
            parse_qs(seen["body"])["magnet"][0],
            f"magnet:?xt=urn:btih:{HEX}&dn=Contract+Test",
        )

    def test_alldebrid_keeps_urlencoded_forms(self):
        seen = {}

        def handler(request):
            if request.url.path.endswith("/magnet/upload"):
                seen["content_type"] = request.headers.get("content-type", "")
                seen["body"] = request.read().decode("utf-8", "replace")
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
                                "files": [{"n": "Movie.mkv", "s": 9, "l": "https://ad.test/f/1"}],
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
                            "filesize": 9,
                        },
                    },
                )
            return httpx.Response(404)

        provider = AllDebridProvider(
            "token", client=httpx.Client(transport=httpx.MockTransport(handler))
        )
        result = provider.resolve(MAGNET)

        self.assertEqual(result.files[0].url, "https://cdn.test/ad.mkv")
        self.assertTrue(
            seen["content_type"].startswith("application/x-www-form-urlencoded")
        )
        self.assertEqual(
            parse_qs(seen["body"])["magnets[]"][0],
            f"magnet:?xt=urn:btih:{HEX}&dn=Contract+Test",
        )


if __name__ == "__main__":
    unittest.main()
