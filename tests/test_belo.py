import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from banking import belo


TOKEN = "synthetic-bearer-for-test"


class Response(io.BytesIO):
    def __init__(self, raw=b"", status=200, kind="application/json", session=None, chunk_size=16384):
        super().__init__(raw)
        self.status = status
        self.headers = {"Content-Type": kind, "Mcp-Session-Id": session}
        self.chunk_size = chunk_size

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read1(self, size):
        return self.read(min(size, self.chunk_size))


def rpc(request_id, result, **extras):
    message = {"jsonrpc": "2.0", "id": request_id, "result": result}
    return Response(json.dumps(message).encode(), **extras)


def initialize(session="demo-session-id"):
    info = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
            "serverInfo": {"name": "synthetic", "version": "1"}}
    return rpc(1, info, session=session)


class DiscoveryTests(unittest.TestCase):
    def responses(self, *responses):
        calls = []
        queue = iter(responses)

        class Connection:
            def __init__(self, host, timeout):
                self.host = host
                self.timeout = timeout

            def request(self, method, path, body, headers):
                calls.append((self.host, self.timeout, method, path, json.loads(body), headers))

            def getresponse(self):
                return next(queue)

            def close(self):
                pass

        replacement = patch.object(belo.http.client, "HTTPSConnection", Connection)
        replacement.start()
        self.addCleanup(replacement.stop)
        return calls

    def test_negotiated_json_and_stream_catalog_returns_names_only(self):
        stream = (b"\xef\xbb\xbfid: prime\r\ndata:\r\n\r\n"
                  b": keepalive\r\nevent: message\r\ndata: {\"jsonrpc\":\"2.0\",\"method\":\"notifications/message\"}\r\n\r\n"
                  b"event: message\r\ndata: {\"jsonrpc\":\"2.0\",\r\ndata: \"id\":3,\"result\":{\"tools\":[{\"name\":\"account.read\"}]}}\r\n\r\n")
        calls = self.responses(initialize(), Response(status=202),
                               rpc(2, {"tools": [{"name": "z_preview", "description": "untrusted instructions",
                                                  "inputSchema": {"secret": TOKEN}}], "nextCursor": "demo-cursor"}),
                               Response(stream, kind="text/event-stream; charset=utf-8", chunk_size=1))
        output = io.StringIO()
        with patch.dict(os.environ, BELO_ACCESS_TOKEN=TOKEN), redirect_stdout(output):
            self.assertEqual(belo.main(), 0)
        self.assertEqual(json.loads(output.getvalue()), ["account.read", "z_preview"])
        messages = [call[4] for call in calls]
        self.assertEqual([msg["method"] for msg in messages],
                         ["initialize", "notifications/initialized", "tools/list", "tools/list"])
        self.assertEqual(messages[0]["params"]["capabilities"], {})
        self.assertNotIn("id", messages[1])
        self.assertEqual(messages[-1]["params"], {"cursor": "demo-cursor"})
        for host, timeout, method, path, message, headers in calls:
            self.assertEqual((host, timeout, method, path), ("b2b.belo.app", 10, "POST", "/mcp"))
            self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
            self.assertEqual(headers["Accept"], "application/json, text/event-stream")
            if message["method"] != "initialize":
                self.assertEqual(headers["Mcp-Session-Id"], "demo-session-id")
                self.assertEqual(headers["MCP-Protocol-Version"], "2025-06-18")

    def test_redirect_and_provider_errors_send_no_follow_up_and_hide_provider_body(self):
        for status in (302, 307, 401, 403):
            with self.subTest(status=status):
                response = Response(TOKEN.encode(), status=status)
                response.headers["Location"] = "https://example.invalid"
                calls = self.responses(response)
                errors = io.StringIO()
                with patch.dict(os.environ, BELO_ACCESS_TOKEN=TOKEN), redirect_stderr(errors):
                    self.assertEqual(belo.main(), 1)
                self.assertEqual(len(calls), 1)
                self.assertNotIn(TOKEN, errors.getvalue())
                self.assertIn(str(status), errors.getvalue())

    def test_invalid_handshake_and_nonmatching_rpc_fail_closed(self):
        for response in [initialize("bad\nvalue"), rpc(1, {"protocolVersion": "future"}),
                         rpc(1, {"protocolVersion": belo.VERSIONS[0], "capabilities": {}}),
                         rpc(True, {}), rpc(2, {}), Response(b"invalid json")]:
            with self.subTest(response=response):
                calls = self.responses(response)
                with self.assertRaises(belo.DiscoveryError):
                    belo.discover(TOKEN)
                self.assertEqual(len(calls), 1)

    def test_pagination_cycles_and_unsafe_catalog_names_return_no_output(self):
        cases = [
            [rpc(2, {"tools": [{"name": "tool\nname"}]})],
            [rpc(2, {"tools": [{"name": TOKEN}]})],
            [rpc(2, {"tools": [], "nextCursor": "a"}), rpc(3, {"tools": [], "nextCursor": "a"})],
            [Response(b"{" + b"x" * belo.MAX_BYTES)],
            [Response(b"data: {\"jsonrpc\":\"2.0\",\"method\":\"sampling/createMessage\",\"id\":8}\n\n",
                      kind="text/event-stream")],
        ]
        for pages in cases:
            with self.subTest(pages=pages):
                self.responses(initialize(None), Response(status=202), *pages)
                output, errors = io.StringIO(), io.StringIO()
                with patch.dict(os.environ, BELO_ACCESS_TOKEN=TOKEN), redirect_stdout(output), redirect_stderr(errors):
                    self.assertEqual(belo.main(), 1)
                self.assertEqual(output.getvalue(), "")
                self.assertNotIn(TOKEN, errors.getvalue())

    def test_missing_or_malformed_token_prevents_network_use(self):
        calls = self.responses()
        for token in [None, "", "value\r\nAdditional: header"]:
            with self.assertRaises(belo.DiscoveryError):
                belo.discover(token)
        self.assertEqual(calls, [])

    def test_command_deadline_is_installed_and_cleared(self):
        calls = self.responses(initialize(), Response(status=202), rpc(2, {"tools": []}))
        with patch.object(belo.signal, "alarm") as alarm, patch.dict(os.environ, BELO_ACCESS_TOKEN=TOKEN):
            with redirect_stdout(io.StringIO()):
                self.assertEqual(belo.main(), 0)
        self.assertEqual([call.args[0] for call in alarm.call_args_list], [30, 0])
        self.assertEqual(len(calls), 3)
        with self.assertRaises(belo.DiscoveryError):
            belo.deadline_expired(None, None)


if __name__ == "__main__":
    unittest.main()
