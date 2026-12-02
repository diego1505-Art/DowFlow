import unittest

import httpx

from dowflow_extension.sources.providers import (
    DebridError,
    RealDebridProvider,
    TorBoxProvider,
)


HEX = "0123456789abcdef0123456789abcdef01234567"
MAGNET = f"magnet:?xt=urn:btih:{HEX.upper()}&dn=Contract+Test"


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


class ProviderFailureContractTests(unittest.TestCase):
    def test_timeout_is_reported_as_a_network_error(self):
        def handler(request):
            raise httpx.ReadTimeout("simulated timeout", request=request)

        provider = RealDebridProvider("secret-token", client=_client(handler))
        with self.assertRaises(DebridError) as raised:
            provider.resolve(MAGNET)
        self.assertEqual(raised.exception.kind, "network")

    def test_expired_token_is_reported_as_authentication_error(self):
        provider = RealDebridProvider(
            "secret-token", client=_client(lambda request: httpx.Response(401))
        )
        with self.assertRaises(DebridError) as raised:
            provider.resolve(MAGNET)
        self.assertEqual(raised.exception.kind, "auth")
        self.assertEqual(raised.exception.status_code, 401)

    def test_rate_limit_preserves_retry_after(self):
        provider = TorBoxProvider(
            "secret-token",
            client=_client(
                lambda request: httpx.Response(429, headers={"Retry-After": "12"})
            ),
        )
        with self.assertRaises(DebridError) as raised:
            provider.resolve(MAGNET)
        self.assertEqual(raised.exception.kind, "rate_limit")
        self.assertEqual(raised.exception.retry_after, 12)

    def test_non_json_response_is_rejected_cleanly(self):
        provider = RealDebridProvider(
            "secret-token",
            client=_client(
                lambda request: httpx.Response(201, text="<html>bad</html>")
            ),
        )
        with self.assertRaises(DebridError) as raised:
            provider.resolve(MAGNET)
        self.assertIn("non JSON", str(raised.exception))

    def test_non_object_json_response_is_rejected_cleanly(self):
        provider = RealDebridProvider(
            "secret-token",
            client=_client(lambda request: httpx.Response(201, json=[])),
        )
        with self.assertRaises(DebridError) as raised:
            provider.resolve(MAGNET)
        self.assertIn("invalide", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
