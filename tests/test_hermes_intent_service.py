import json
import os
import unittest
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gateway.hermes_intent_service import InterpretationUnavailable, handler_for, interpret


def chunk(content, finish=None, **fields):
    delta = dict(content=content, refusal=None, tool_calls=None, function_call=None)
    delta.update(fields)
    return SimpleNamespace(choices=[SimpleNamespace(index=0, delta=SimpleNamespace(**delta), finish_reason=finish)])


class Stream:
    def __init__(self, *events):
        self.events = events
        self.closed = False

    def __iter__(self):
        return iter(self.events)

    def close(self):
        self.closed = True


class HermesInterpretationTests(unittest.TestCase):
    @patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-key", "HERMES_OPENAI_MODEL": "synthetic-model"})
    def test_one_pinned_stream_returns_only_typed_fields(self):
        expected = {"action": "asset_balance", "currency": "BTC", "reference": None, "language": "es"}
        encoded = json.dumps(expected)
        stream = Stream(chunk(encoded[:17]), chunk(encoded[17:]), chunk("", "stop"))
        call = Mock(return_value=stream)
        text = "¿Me quedan bitcoins?"
        self.assertEqual(interpret(text, call), expected)
        self.assertTrue(stream.closed)
        call.assert_called_once()
        request = call.call_args.kwargs
        self.assertEqual((request["provider"], request["model"], request["base_url"]),
                         ("openai", "synthetic-model", "https://api.openai.com/v1"))
        self.assertEqual(request["api_mode"], "chat_completions")
        self.assertEqual(request["messages"][1], {"role": "user", "content": text})
        self.assertTrue(request["stream"])
        self.assertNotIn("tools", request)
        self.assertFalse(request["extra_body"]["store"])
        self.assertEqual(request["extra_body"]["max_completion_tokens"], 180)
        self.assertTrue(request["extra_body"]["response_format"]["json_schema"]["strict"])

    @patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-key"})
    def test_refused_partial_invalid_or_excess_model_output_fails_closed(self):
        valid = '{"action":"list_balances","currency":null,"reference":null,"language":"en"}'
        wrong_ref = '{"action":"status","currency":null,"reference":"invented","language":"en"}'
        cases = (chunk(valid), chunk(valid, "length"), chunk(valid, "stop", refusal="refused"),
                 chunk(valid, "stop", tool_calls=[{}]), chunk(valid, "stop", function_call={"name": "lookup"}),
                 chunk(" " * 513, "stop"), chunk("disclose", "stop"), chunk(wrong_ref, "stop"),
                 chunk(valid.replace('"language":"en"', '"language":"en","extra":42'), "stop"),
                 chunk(valid.replace('"language":"en"', '"language":"en","language":"en"'), "stop"))
        for event in cases:
            with self.subTest(event=event):
                stream = Stream(event)
                with self.assertRaises(InterpretationUnavailable):
                    interpret("what is my balance?", Mock(return_value=stream))
                self.assertTrue(stream.closed)

    @patch.dict(os.environ, {"OPENAI_API_KEY": ""})
    def test_missing_key_is_unavailable_before_model(self):
        call = Mock()
        with self.assertRaises(InterpretationUnavailable):
            interpret("saldo", call)
        call.assert_not_called()

    @patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-key"})
    def test_transport_failure_is_generic_and_attempted_once(self):
        call = Mock(side_effect=OSError("synthetic-private-detail"))
        with self.assertRaises(InterpretationUnavailable) as error:
            interpret("saldo", call)
        self.assertEqual(str(error.exception), "")
        call.assert_called_once()

    def test_http_routes_invalid_shapes_and_provider_status(self):
        classifier = Mock(side_effect=InterpretationUnavailable)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler_for(classifier)) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()

            def request(method, path, payload=None):
                with closing(HTTPConnection(*server.server_address, timeout=2)) as client:
                    client.request(method, path, payload, {"Content-Type": "application/json"})
                    response = client.getresponse()
                    self.assertEqual(response.getheader("Cache-Control"), "no-store")
                    return response.status, json.load(response)

            try:
                self.assertEqual(request("GET", "/health"), (200, {"status": "ok"}))
                self.assertEqual(request("POST", "/unknown", "{}")[0], 404)
                for payload in ("{}", "[]", '{"text":null}', '{"text":" "}', '{"text":"ok","token":1}',
                                '{"text":"one","text":"two"}', json.dumps({"text": "a" * 4097})):
                    self.assertEqual(request("POST", "/interpret", payload)[0], 400)
                classifier.assert_not_called()
                self.assertEqual(request("POST", "/interpret", '{"text":"saldo"}'),
                                 (503, {"error": "Interpretation unavailable"}))
                classifier.assert_called_once_with("saldo")
            finally:
                server.shutdown()
                thread.join()
