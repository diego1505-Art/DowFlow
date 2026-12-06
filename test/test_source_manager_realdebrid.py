import json
import unittest

import httpx

from dowflow_extension.sources.providers import DebridPending, RealDebridProvider

HEX = "0123456789abcdef0123456789abcdef01234567"
MAGNET = f"magnet:?xt=urn:btih:{HEX.upper()}&dn=Contract+Test"


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


class RealDebridContractTests(unittest.TestCase):
    def test_already_selected_files_returning_202_are_accepted(self):
        def handler(request):
            if request.url.path.endswith("/torrents/addMagnet"):
                return httpx.Response(201, json={"id": "T1"})
            if "/torrents/selectFiles/" in request.url.path:
                return httpx.Response(202)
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
                                "selected": 1,
                            }
                        ],
                        "links": ["https://real-debrid.test/d/ABC"],
                    },
                )
            if request.url.path.endswith("/unrestrict/link"):
                return httpx.Response(
                    200,
                    json={
                        "download": "https://cdn.test/movie.mkv",
                        "filesize": 10,
                    },
                )
            return httpx.Response(404)

        result = RealDebridProvider(
            "secret-token", client=_client(handler)
        ).resolve(MAGNET)
        self.assertEqual(result.files[0].url, "https://cdn.test/movie.mkv")

    def test_malformed_links_are_reported_as_pending_not_resolved(self):
        def handler(request):
            if request.url.path.endswith("/torrents/addMagnet"):
                return httpx.Response(201, json={"id": "T1"})
            if "/torrents/selectFiles/" in request.url.path:
                return httpx.Response(204)
            if "/torrents/info/" in request.url.path:
                return httpx.Response(
                    200,
                    json={
                        "status": "downloaded",
                        "files": [
                            {"id": 7, "path": "/Movie.mkv", "selected": 1}
                        ],
                        "links": "not-a-list",
                    },
                )
            return httpx.Response(200, json={"download": "https://cdn.test/x.mkv"})

        with self.assertRaises(DebridPending):
            RealDebridProvider("secret-token", client=_client(handler)).resolve(MAGNET)

    def test_account_validation_is_read_only_and_never_returns_the_token(self):
        seen = []

        def handler(request):
            seen.append((request.method, request.url.path))
            if request.url.path.endswith("/user"):
                return httpx.Response(
                    200,
                    json={
                        "username": "tester",
                        "email": "private@example.test",
                        "premium": 86400,
                        "expiration": "2026-12-31T00:00:00Z",
                        "type": "premium",
                    },
                )
            return httpx.Response(500)

        account = RealDebridProvider(
            "secret-token", client=_client(handler)
        ).account()

        self.assertEqual(seen, [("GET", "/rest/1.0/user")])
        self.assertEqual(account["provider"], "realdebrid")
        self.assertTrue(account["premium"])
        self.assertEqual(account["account_type"], "premium")
        payload = json.dumps(account)
        self.assertNotIn("secret-token", payload)
        self.assertNotIn("private@example.test", payload)

    def test_malformed_file_id_does_not_crash(self):
        def handler(request):
            if request.url.path.endswith("/torrents/addMagnet"):
                return httpx.Response(201, json={"id": "T1"})
            if "/torrents/selectFiles/" in request.url.path:
                return httpx.Response(204)
            if "/torrents/info/" in request.url.path:
                return httpx.Response(
                    200,
                    json={
                        "status": "downloaded",
                        "files": [
                            {
                                "id": "not-an-int",
                                "path": "/Movie.mkv",
                                "selected": 1,
                            }
                        ],
                        "links": ["https://real-debrid.test/d/ABC"],
                    },
                )
            if request.url.path.endswith("/unrestrict/link"):
                return httpx.Response(
                    200, json={"download": "https://cdn.test/x.mkv"}
                )
            return httpx.Response(404)

        result = RealDebridProvider(
            "secret-token", client=_client(handler)
        ).resolve(MAGNET)
        self.assertEqual(result.files[0].index, 0)


if __name__ == "__main__":
    unittest.main()
