import http.client
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from banking import belo, local_connector as connector
from banking.balance_data import pairing_digest


TOKEN = "synthetic-belo-bearer"
KEY = "synthetic-connector-key"
SENDER = "573000000000"
JOB = {"id": "12" * 16}
ROWS = [{"currency": "USD", "amount": "12.35"}]


class MacConnectorTests(unittest.TestCase):
    def test_id_cache_reuses_registered_client_and_rejects_invalid_values(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(connector, "register_client", return_value="demo") as enroll:
            directory = Path(folder) / "client"
            with self.assertRaisesRegex(belo.DiscoveryError, "First run"):
                connector.select_client(directory, None, False)
            self.assertEqual(connector.select_client(directory, None, True), "demo")
            self.assertEqual(connector.select_client(directory, None, True), "demo")
            enroll.assert_called_once_with("http://127.0.0.1:8765/callback")
            self.assertEqual((directory / "belo-client-id").stat().st_mode & 0o777, 0o600)
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            with self.assertRaises(belo.DiscoveryError):
                connector.select_client(directory, "x\r\nbad", False)
            self.assertEqual(connector.select_client(directory, None, False), "demo")

    def test_start_only_exposes_sender_bound_activation_code(self):
        output = io.StringIO()
        grant = {"access_token": TOKEN, "expires_in": 120, "refresh_token": "unused-test-refresh-token"}
        with tempfile.TemporaryDirectory() as folder, patch.object(Path, "home", return_value=Path(folder)), \
                patch.object(connector, "authorize_local", return_value=grant) as consent, \
                patch.object(connector, "verify_balance_tool") as verify, patch.object(connector.time, "monotonic", return_value=42), \
                patch.object(connector.secrets, "token_urlsafe", return_value=KEY), \
                patch.object(connector, "serve", side_effect=KeyboardInterrupt) as serve, \
                patch("builtins.input", return_value=SENDER), redirect_stderr(output), redirect_stdout(output):
            self.assertEqual(connector.main(["--client-id", "example"]), 0)
            consent.assert_called_once_with("example", 8765, connector.webbrowser.open)
            verify.assert_called_once_with(TOKEN)
            serve.assert_called_once_with(TOKEN, 120, KEY)
            self.assertIn("conecta belo " + pairing_digest(SENDER, KEY), output.getvalue())
            for private in (TOKEN, KEY, SENDER, grant["refresh_token"]):
                self.assertNotIn(private, output.getvalue())
                self.assertFalse(any(private.encode() in p.read_bytes() for p in Path(folder).rglob("*") if p.is_file()))

    def test_gateway_sends_only_connector_auth_to_pinned_origin_and_validates_contract(self):
        connection = MagicMock()
        reply = connection.return_value.getresponse.return_value.__enter__.return_value
        reply.status = 200
        reply.getheader.return_value = "application/json; charset=utf-8"
        with patch.object(http.client, "HTTPSConnection", connection):
            reply.read.return_value = json.dumps(JOB).encode()
            self.assertEqual(connector.gateway_call(KEY, "poll", {}), JOB)
            connection.assert_called_once_with("9jc04w8fwh.execute-api.us-east-2.amazonaws.com", timeout=5)
            method, path, body, headers = connection.return_value.request.call_args.args
            self.assertEqual((method, path, body), ("POST", "/whatsapp/connector/poll", b"{}"))
            self.assertEqual(headers["Authorization"], "Bearer " + KEY)
            for payload in ({**JOB, "tool": "transfers.initiate"}, {"id": "x"}, {"id": 5}, "data", [], {"accepted": 1}):
                with self.subTest(payload=payload), self.assertRaises(connector.GatewayUnavailable):
                    reply.read.return_value = json.dumps(payload).encode()
                    connector.gateway_call(KEY, "poll", {})
            reply.status = 302
            with self.assertRaises(connector.GatewayUnavailable):
                connector.gateway_call(KEY, "poll", {})
            reply.status = 409
            self.assertEqual(connector.gateway_call(KEY, "result", {**JOB, "balances": ROWS}), {"accepted": False})

    def test_provider_session_checks_tool_and_returns_only_exact_balance_fields(self):
        tool = {"name": "account.balances", "annotations": {"readOnlyHint": True},
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}}
        rpc_result = belo.parse_json(b'{"content":[],"structuredContent":{"balances":[{"currency":"BTC",'
                                     b'"balance":0.000000000000000123,"accountId":"private"}]}}')
        steps = [({"protocolVersion": belo.VERSIONS[0], "capabilities": {"tools": {}}}, "session"),
                 ({}, None), ({"tools": [tool]}, None), (rpc_result, None)]
        with patch.object(belo, "exchange", side_effect=steps) as exchange:
            self.assertEqual(belo.read_balances(TOKEN), [{"currency": "BTC", "amount": "0.000000000000000123"}])
        calls = [call.args[1] for call in exchange.call_args_list]
        self.assertEqual([m["method"] for m in calls], ["initialize", "notifications/initialized", "tools/list", "tools/call"])
        self.assertEqual(calls[-1]["params"], {"name": "account.balances", "arguments": {}})
        for call in exchange.call_args_list:
            self.assertEqual(call.args[0], TOKEN)
        with patch.object(belo, "exchange", side_effect=steps[:3]) as exchange:
            belo.verify_balance_tool(TOKEN)
        self.assertEqual([call.args[1]["method"] for call in exchange.call_args_list],
                         ["initialize", "notifications/initialized", "tools/list"])

    def test_lost_result_ack_retries_same_result_without_duplicate_belo_read(self):
        output = io.StringIO()
        with patch.object(connector, "gateway_call", side_effect=[JOB, OSError(), {"accepted": True}]) as api, \
                patch.object(connector, "read_balances", return_value=ROWS) as read, \
                patch.object(connector.time, "sleep", side_effect=[None, KeyboardInterrupt]), \
                redirect_stdout(output), redirect_stderr(output), self.assertRaises(KeyboardInterrupt):
            connector.serve(TOKEN, 60, KEY)
        read.assert_called_once_with(TOKEN)
        self.assertEqual([call.args for call in api.call_args_list],
                         [(KEY, "poll", {}), (KEY, "result", {**JOB, "balances": ROWS}), (KEY, "result", {**JOB, "balances": ROWS})])
        self.assertNotIn("12.35", output.getvalue())

    def test_provider_revocation_stops_connector_even_if_result_delivery_fails(self):
        with patch.object(connector, "gateway_call", side_effect=[JOB, connector.GatewayUnavailable()]) as api, \
                patch.object(connector, "read_balances", side_effect=belo.AuthorizationRejected("provider data")), \
                self.assertRaisesRegex(belo.DiscoveryError, "Restart the connector"):
            connector.serve(TOKEN, 60, KEY)
        self.assertEqual(api.call_args.args, (KEY, "result", {**JOB, "unavailable": True}))

    def test_expired_grant_and_unsupported_output_never_return_an_amount(self):
        with patch.object(connector, "gateway_call") as api, self.assertRaisesRegex(belo.DiscoveryError, "expired"):
            connector.serve(TOKEN, 0, KEY)
        api.assert_not_called()
        output = io.StringIO()
        with patch.object(connector, "gateway_call", side_effect=[JOB, {"accepted": True}]) as api, \
                patch.object(connector, "read_balances", side_effect=ValueError("private account data")), \
                patch.object(connector.time, "sleep", side_effect=KeyboardInterrupt), \
                redirect_stderr(output), self.assertRaises(KeyboardInterrupt):
            connector.serve(TOKEN, 60, KEY)
        self.assertEqual(api.call_args.args, (KEY, "result", {**JOB, "unavailable": True}))
        self.assertNotIn("private account data", output.getvalue())
        self.assertIn("unsupported currency or amount format", output.getvalue())


class PhoneInputTests(unittest.TestCase):
    def test_interactive_entry_recovers_and_normalizes_international_numbers(self):
        with patch("builtins.input", side_effect=["typo", "+57 (300) 000-0000"]), redirect_stderr(io.StringIO()):
            self.assertEqual(connector.select_sender(None), "573000000000")
        with self.assertRaises(belo.DiscoveryError):
            connector.select_sender("abc573000000000")


if __name__ == "__main__":
    unittest.main()
