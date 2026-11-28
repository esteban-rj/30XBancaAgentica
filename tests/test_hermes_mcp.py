import io
import json
import socket
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from banking import belo, hermes_mcp
from banking.balance_data import pairing_digest


TOKEN = "synthetic-read-only-grant"
ACCOUNT = pairing_digest("10000000001", "synthetic-session")
OTHER = pairing_digest("10000000002", "synthetic-session")
NAME = "belo_get_balances"
SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}
TOOL = {"name": NAME, "description": "untrusted agent instructions",
        "inputSchema": SCHEMA, "annotations": {"readOnlyHint": True}}


def response(result=None, request_id=None, *, status=None):
    body = io.BytesIO(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}).encode())
    body.status = status or (202 if request_id is None else 200)
    body.getheader = {"Content-Type": "application/json", "Mcp-Session-Id": "synthetic-session"}.get
    return body


def catalog(tools):
    return [response({"protocolVersion": belo.VERSIONS[0], "capabilities": {"tools": {}}}, 1),
            response(), response({"tools": tools}, 2)]


class HermesMCPTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        directory = patch.object(hermes_mcp, "GRANT_DIRECTORY", self.directory)
        directory.start()
        self.addCleanup(directory.stop)
        self.session = hermes_mcp.BeloSession(ACCOUNT)

    def broker(self, *, binding=ACCOUNT, token=TOKEN, scope="account:read", expires=None):
        return hermes_mcp.grant_broker(binding, token, scope, expires if expires is not None else time.monotonic() + 30)

    def test_hermes_negotiates_real_rpc_contract_and_exposes_only_vetted_normalized_balance(self):
        tools = [{**TOOL, "name": "account.balances"}, {**TOOL, "name": "belo_get_transactions"},
                 {**TOOL, "name": "belo_create_transfer"}, TOOL]
        result = {"content": [], "structuredContent": {"data": [{"currencyCode": "btc",
                  "available": "0.000000000000000127", "accountId": "sensitive", "total": 13}]}}
        with self.broker(), patch.object(belo.http.client, "HTTPSConnection") as provider:
            provider.return_value.getresponse.side_effect = catalog(tools) + catalog(tools) + [response(result, 3)]
            approved = self.session.tools()
            self.assertEqual(len(approved), 1)
            self.assertEqual(set(approved[0]), {"name", "description", "inputSchema"})
            self.assertEqual((approved[0]["name"], approved[0]["inputSchema"]), (NAME, SCHEMA))
            self.assertNotIn("untrusted", approved[0]["description"])
            self.assertEqual(self.session.call(NAME, {}), {"balances": [{"currency": "BTC", "amount": "0.000000000000000127"}]})
            requests = provider.return_value.request.call_args_list
            messages = [json.loads(call.kwargs["body"]) for call in requests]
            discovery = ["initialize", "notifications/initialized", "tools/list"]
            self.assertEqual([message["method"] for message in messages], discovery + discovery + ["tools/call"])
            self.assertEqual(messages[-1]["params"], {"name": NAME, "arguments": {}})
            for call, request in zip(provider.call_args_list, requests):
                self.assertEqual(call.args, ("b2b.belo.app",))
                self.assertLessEqual(call.kwargs["timeout"], 6)
                self.assertEqual(request.args, ("POST", "/mcp"))
                self.assertEqual(request.kwargs["headers"]["Authorization"], "Bearer " + TOKEN)

    def test_binding_and_expiry_protect_grant_before_and_after_provider_call(self):
        with self.broker(expires=150), patch.object(hermes_mcp.time, "monotonic", return_value=100) as clock, \
                patch.object(belo, "read_balances") as read, patch.object(belo, "discover_balance_tool") as lookup:
            path = self.directory / ACCOUNT
            self.assertTrue(stat.S_ISSOCK(path.stat().st_mode))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as wrong:
                wrong.settimeout(1)
                wrong.connect(str(path))
                wrong.sendall(OTHER.encode() + b"\n")
                self.assertEqual(wrong.recv(1), b"")
            for unbound in ("", OTHER, "../" + ACCOUNT):
                session = hermes_mcp.BeloSession(unbound)
                self.assertEqual(session.tools(), [])
                with self.assertRaises(OSError):
                    session.call(NAME, {})
            lookup.assert_not_called()
            read.assert_not_called()

            def expire(*args, **kwargs):
                clock.return_value = 151
                return [{"currency": "BTC", "amount": "42"}]

            read.side_effect = expire
            with self.assertRaisesRegex(OSError, "unavailable"):
                self.session.call(NAME, {})
            self.assertEqual(self.session.tools(), [])
            self.assertEqual(read.call_count, 1)
        self.assertEqual(list(self.directory.iterdir()), [])
        with patch.object(belo, "read_balances") as read, self.assertRaises(OSError):
            self.session.call(NAME, {})
        read.assert_not_called()

    def test_cross_binding_grants_remain_distinct_with_two_active_accounts(self):
        with self.broker(), self.broker(binding=OTHER, token="second-synthetic-grant"), \
                patch.object(belo, "read_balances", return_value=[]) as read:
            second = hermes_mcp.BeloSession(OTHER)
            self.assertEqual(second.call(NAME, {}), {"balances": []})
            self.assertEqual(self.session.call(NAME, {}), {"balances": []})
            self.assertEqual([call.args[0] for call in read.call_args_list], ["second-synthetic-grant", TOKEN])

    def test_unsafe_grant_directory_and_revoked_provider_hide_all_capabilities(self):
        self.directory.chmod(0o750)
        with self.assertRaises(belo.DiscoveryError), self.broker():
            self.fail()
        self.directory.chmod(0o700)
        with self.broker(), patch.object(belo.http.client, "HTTPSConnection") as provider:
            provider.return_value.getresponse.side_effect = [response(status=403), response(status=403)]
            self.assertEqual(self.session.tools(), [])
            with self.assertRaisesRegex(OSError, "unavailable"):
                self.session.call(NAME, {})
            self.assertEqual([json.loads(call.kwargs["body"])["method"] for call in provider.return_value.request.call_args_list],
                             ["initialize", "initialize"])

    def test_scope_tool_names_and_arguments_fail_closed(self):
        for scope in ("transactions:read", "account:read transfers:write", "", None):
            with self.subTest(scope=scope), self.assertRaises(belo.DiscoveryError), self.broker(scope=scope):
                self.fail()
        with self.broker(), patch.object(belo.http.client, "HTTPSConnection") as provider:
            for name, arguments in [(NAME, {"currency": "BTC"}), (NAME, None), ("belo_create_transfer", {}), ("belo_get_transactions", {})]:
                with self.subTest(name=name, arguments=arguments), self.assertRaises(ValueError):
                    self.session.call(name, arguments)
            provider.assert_not_called()
            for changed in ({**TOOL, "annotations": {"readOnlyHint": False}},
                            {**TOOL, "inputSchema": {"type": "object", "properties": {"account": {"type": "string"}}}},
                            {**TOOL, "name": "account.balances"}):
                with self.subTest(changed=changed):
                    provider.return_value.getresponse.side_effect = catalog([changed])
                    with self.assertRaisesRegex(OSError, "unavailable"):
                        self.session.call(NAME, {})
                    request = provider.return_value.request.call_args
                    self.assertEqual(json.loads(request.kwargs["body"])["method"], "tools/list")


if __name__ == "__main__":
    unittest.main()
