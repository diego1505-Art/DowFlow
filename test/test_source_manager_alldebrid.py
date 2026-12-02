import unittest

import httpx

from dowflow_extension.sources.providers import (
    AllDebridProvider,
    DebridError,
    DebridPending,
)


HEX = "0123456789abcdef0123456789abcdef01234567"
MAGNET = f"magnet:?xt=urn:btih:{HEX.upper()}&dn=Contract+Test"


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


class AllDebridContractTests(unittest.TestCase):
    def test_status_five_is_an_error_not_a_pending_or_ready_magnet(self):
        def handler(request):
            if request.url.path.endswith("/magnet/upload"):
                return httpx.Response(
                    200,
                    json={"status": "success", "data": {"magnets": [{"id": 42}]}},
                )
            if request.url.path.endswith("/magnet/status"):
                return httpx.Response(
                    200,
                    json={
                        "status": "success",
                        "data": {
                            "magnets": {
                                "id": 42,
                                "status": "Error",
                                "statusCode": 5,
                                "files": [],
                            }
                        },
                    },
                )
            return httpx.Response(404)

        with self.assertRaises(DebridError) as raised:
            AllDebridProvider("secret-token", client=_client(handler)).resolve(MAGNET)
        self.assertNotIsInstance(raised.exception, DebridPending)
        self.assertIn("Error", str(raised.exception))

    def test_malformed_status_code_is_rejected_cleanly(self):
        def handler(request):
            if request.url.path.endswith("/magnet/upload"):
                return httpx.Response(
                    200,
                    json={"status": "success", "data": {"magnets": [{"id": 42}]}},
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
                                "statusCode": "bad",
                            }
                        },
                    },
                )
            return httpx.Response(404)

        with self.assertRaises(DebridError):
            AllDebridProvider("secret-token", client=_client(handler)).resolve(MAGNET)


if __name__ == "__main__":
    unittest.main()
