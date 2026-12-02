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
