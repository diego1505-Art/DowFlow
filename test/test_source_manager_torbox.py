import unittest

import httpx

from dowflow_extension.sources.providers import TorBoxProvider


HEX = "0123456789abcdef0123456789abcdef01234567"
MAGNET = f"magnet:?xt=urn:btih:{HEX.upper()}&dn=Contract+Test"


class TorBoxContractTests(unittest.TestCase):
    def test_createtorrent_uses_multipart_form_data(self):
        seen = {}

        def handler(request):
            if request.url.path.endswith("/torrents/createtorrent"):
                seen["content_type"] = request.headers.get("content-type", "")
                seen["body"] = request.read().decode("utf-8", "replace")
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
                            "files": [{"id": 5, "name": "Movie.mkv", "size": 10}],
                        },
                    },
                )
            if request.url.path.endswith("/torrents/requestdl"):
                return httpx.Response(
                    200, json={"success": True, "data": "https://cdn.test/tb.mkv"}
                )
            return httpx.Response(404)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        result = TorBoxProvider("secret-token", client=client).resolve(MAGNET)

        self.assertEqual(result.files[0].url, "https://cdn.test/tb.mkv")
        self.assertTrue(seen["content_type"].startswith("multipart/form-data"))
        self.assertIn('name="magnet"', seen["body"])
        self.assertIn("urn:btih:", seen["body"])


if __name__ == "__main__":
    unittest.main()
