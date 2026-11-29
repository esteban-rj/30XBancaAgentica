import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from banking import belo_oauth as oauth


class PublicClientTest(unittest.TestCase):
    redirect = "http://127.0.0.1:8765/callback"

    def response(self, data, status=200):
        transport = MagicMock()
        response = transport.return_value.getresponse.return_value.__enter__.return_value
        response.read.return_value = json.dumps(data).encode()
        response.status = status
        return patch.object(oauth.http.client, "HTTPSConnection", transport)

    def test_pkce_uses_s256_and_read_scope(self):
        verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
        url = urlsplit(oauth.make_authorization("example", self.redirect, "marker", verifier))
        values = parse_qs(url.query)
        self.assertEqual("bifrost.belo.app", url.hostname)
        self.assertEqual(["account:read"], values["scope"])
        self.assertEqual(["E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"], values["code_challenge"])
        self.assertNotIn(verifier, url.query)

    def test_callback_rejects_unbound_or_duplicate_inputs(self):
        self.assertEqual("abc", oauth.read_callback("code=abc&state=ok", "ok"))
        self.assertIsNone(oauth.read_callback("code=abc&state=no", "ok"))
        self.assertIsNone(oauth.read_callback("code=abc&state=ok&state=ok", "ok"))
        with self.assertRaises(oauth.DiscoveryError):
            oauth.read_callback("error=access_denied&state=ok", "ok")

    def test_exchange_rejects_expanded_scope_and_redirects(self):
        data = dict(token_type="Bearer", scope="account:read payments:write", access_token="example")
        with self.response(data), self.assertRaises(oauth.DiscoveryError):
            oauth.exchange_code("client", self.redirect, "code", "verifier")
        with self.response({}, 302), self.assertRaises(oauth.DiscoveryError):
            oauth.exchange_code("client", self.redirect, "code", "verifier")

    def test_expanded_authorization_requests_the_published_scopes_on_loopback(self):
        url = oauth.make_authorization("client", self.redirect, "binding", "verifier", scopes=oauth.EXPANDED_SCOPES)
        fields = parse_qs(urlsplit(url).query)
        expected = (
            "account:read cards:read cards:write contacts:read deposits:read end-users:read end-users:write "
            "payments:read payments:write pix:read pix:write swaps:execute transactions:read transfers:initiate "
            "transfers:read vaults:read vaults:write"
        )
        self.assertEqual(fields["scope"], [expected])
        self.assertEqual(fields["redirect_uri"], [self.redirect])
        self.assertEqual(fields["code_challenge_method"], ["S256"])
        for remote in ("https://demo.example/belo/callback", "http://localhost:8765/callback",
                       "http://127.0.0.1:8765/callback?destination=remote"):
            with self.subTest(remote=remote), self.assertRaises(oauth.DiscoveryError):
                oauth.make_authorization("client", remote, "binding", "verifier", scopes=oauth.EXPANDED_SCOPES)
        with patch.object(oauth, "HTTPServer") as server, self.assertRaises(oauth.DiscoveryError):
            oauth.authorize_local("client", 8765, scopes=oauth.EXPANDED_SCOPES)
        server.assert_not_called()

    def test_expanded_token_requires_explicit_supported_scopes_and_keeps_the_granted_subset(self):
        token = {"token_type": "Bearer", "access_token": "synthetic-belo-grant"}
        subset = {**token, "scope": "transactions:read account:read end-users:read vaults:write"}
        with self.response(subset):
            result = oauth.exchange_code("client", self.redirect, "code", "verifier", scopes=oauth.EXPANDED_SCOPES)
        self.assertEqual(result, subset)
        for payload in (token, {**token, "scope": ""}, {**token, "scope": "transactions:read"},
                        {**token, "scope": "account:read cards:admin"}, {**token, "scope": ["account:read"]}):
            with self.subTest(payload=payload), self.response(payload), self.assertRaises(oauth.DiscoveryError):
                oauth.exchange_code("client", self.redirect, "code", "verifier", scopes=oauth.EXPANDED_SCOPES)
        with self.response(token):
            self.assertEqual(oauth.exchange_code("client", self.redirect, "code", "verifier"), token)
        with self.response(subset), self.assertRaises(oauth.DiscoveryError):
            oauth.exchange_code("client", self.redirect, "code", "verifier", scopes=("account:read", "transactions:read"))

    def test_scope_request_rejects_unverified_privileges_and_missing_base_scope(self):
        for scopes in (("transactions:read",), ("account:read", "cards:admin"), ("account:read", "account:read")):
            with self.subTest(scopes=scopes), patch.object(oauth.http.client, "HTTPSConnection") as connection:
                with self.assertRaises(oauth.DiscoveryError):
                    oauth.exchange_code("client", self.redirect, "code", "verifier", scopes=scopes)
                connection.assert_not_called()

    def test_registration_returns_public_id_only_for_exact_redirect(self):
        result = dict(client_id="sample", redirect_uris=[self.redirect])
        with self.response(result, 201):
            self.assertEqual("sample", oauth.register_client(self.redirect))
        with self.response(result, 201), self.assertRaises(oauth.DiscoveryError):
            oauth.register_client("https://example.test/belo/callback")
        with self.assertRaises(oauth.DiscoveryError):
            oauth.register_client("http://remote.test/callback")
