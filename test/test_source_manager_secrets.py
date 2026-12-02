import unittest

import httpx

from dowflow_extension.sources.providers import DebridError, RealDebridProvider


HEX = "0123456789abcdef0123456789abcdef01234567"
MAGNET = f"magnet:?xt=urn:btih:{HEX.upper()}&dn=Contract+Test"


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


class ProviderSecretTests(unittest.TestCase):
    def test_provider_error_body_does_not_expose_the_token(self):
        provider = RealDebridProvider(
            "secret-token",
            client=_client(
                lambda request: httpx.Response(500, text="token=secret-token")
            ),
        )
        with self.assertRaises(DebridError) as raised:
            provider.resolve(MAGNET)
        self.assertNotIn("secret-token", str(raised.exception))
        self.assertIn("[redacted]", str(raised.exception))

    def test_expired_token_error_does_not_echo_the_token(self):
        provider = RealDebridProvider(
            "secret-token",
            client=_client(lambda request: httpx.Response(401)),
        )
        with self.assertRaises(DebridError) as raised:
            provider.resolve(MAGNET)
        self.assertNotIn("secret-token", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
