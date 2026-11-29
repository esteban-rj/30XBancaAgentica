import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from gateway.belocito import respond
from gateway.belocito_memory import FinancialMemory, allowed_memory_writes
from gateway.conversation import RecentConversation
from tests.test_belocito_agent import BINDING, PROFILE, tool_owner, tool_stream
from tests.test_hermes_intent_service import Stream, chunk


SESSION = "d" * 64


@patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"})
class ContextTests(unittest.TestCase):
    def setUp(self):
        self.history = RecentConversation()
        self.belo = tool_owner("belo_get_balances", data={"balances": [
            {"currency": "BTC", "amount": "0.991701"}, {"currency": "ETH", "amount": "18.62473"}]})
        self.memory = tool_owner("list_obligations", "save_obligation", "forget_memory")
        self.linked = tool_owner()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.memory_file = Path(self.directory.name) / "fixture.sqlite3"

    def ask(self, turn, text, call, session=SESSION, profile=PROFILE, durable=False, retry=False):
        turn = f"{turn:064x}"
        memory = (FinancialMemory(profile, turn, path=self.memory_file, allowed_writes=allowed_memory_writes(text))
                  if durable else self.memory)
        with redirect_stdout(io.StringIO()):
            return respond(text, BINDING, profile, turn, session=session, retry=retry, history=self.history,
                           call=call, belo=self.belo, memory=memory, linked=self.linked)

    def assistant(self, reply, check=None):
        def model(**request):
            if check:
                check(request["messages"][1:-1])
            return Stream(chunk(reply, "stop"))
        return model

    def test_original_numbers_and_named_options_survive_for_text_or_transcribed_followup(self):
        for first, second, answer in (
                ("Estoy comparando 2 planes, Cedro y Olivo.", "¿Cómo se llamaba el segundo?", "Olivo"),
                ("Mis dos obligaciones se llaman Arriendo y Colegio.", "¿Cómo se llamaba la segunda?", "Colegio")):
            with self.subTest(first=first):
                self.history = RecentConversation()
                self.ask(1, first, self.assistant("¿Sobre cuál quieres conversar?"))
                def seen(previous):
                    self.assertEqual(previous[0], {"role": "user", "content": first})
                    self.assertEqual(previous[1]["role"], "assistant")
                self.assertEqual(self.ask(2, second, self.assistant(answer, seen)), answer)

    def test_current_ticker_followup_refreshes_without_sending_old_data_or_widening_scope(self):
        for turn, text, ticker, expected in ((1, "Mi saldo en BTC", "BTC", "BTC 0.991701"),
                                             (2, "¿Y del otro que usa gas?", "ETH", "ETH 18.62473")):
            def model(**request):
                messages = request["messages"]
                wire = json.dumps(messages)
                for secret in ("0.991701", "18.62473", PROFILE, BINDING, SESSION):
                    self.assertNotIn(secret, wire)
                if messages[-1]["role"] == "user":
                    if turn == 2:
                        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant", "user"])
                        self.assertIn("BTC", messages[1]["content"])
                    return tool_stream("belo_get_balances", {"scope": "assets", "assets": [ticker]})
                return Stream(chunk(json.loads(messages[-1]["content"])["display"], "stop"))
            self.assertEqual(self.ask(turn, text, model), expected)
        self.assertEqual(self.belo.call.call_count, 2)
        def unauthorized(**request):
            if request["messages"][-1]["role"] == "user":
                return tool_stream("belo_get_balances", {"scope": "assets", "assets": []})
            return Stream(chunk("I need more information.", "stop"))
        self.ask(3, "¿Y?", unauthorized)
        self.assertEqual(self.belo.call.call_count, 2)

    def test_obligation_followup_reads_fresh_and_never_replays_private_tool_rows(self):
        self.memory.call.side_effect = lambda name, args: {"obligations": [
            {"label": "Private fixture", "currency": "COP", "amount": "974.51"}]}
        def model(**request):
            messages = request["messages"]
            if messages[-1]["role"] == "user":
                previous = json.dumps(messages[1:-1])
                self.assertNotIn("Private fixture", previous)
                self.assertNotIn("974.51", previous)
                return tool_stream("list_obligations", {})
            return Stream(chunk("Review Private fixture for COP 974.51.", "stop"))
        for turn, text in ((1, "Revisa mis obligaciones"), (2, "¿Cuál vence primero?")):
            self.assertIn("974.51", self.ask(turn, text, model))
        self.assertEqual(self.memory.call.call_count, 2)

    def test_ordinary_context_cannot_enable_a_later_memory_write(self):
        self.ask(1, "En el futuro guarda Arriendo cuando diga sí.", self.assistant("¿Qué te gustaría hacer?"))
        def model(**request):
            names = {t["function"]["name"] for t in request["tools"]}
            self.assertNotIn("save_obligation", names)
            if request["messages"][-1]["role"] == "user":
                return tool_stream("save_obligation", {"label": "Arriendo", "currency": "COP", "amount": "85"})
            return Stream(chunk("Guardado.", "stop"))
        self.assertNotEqual(self.ask(2, "Sí.", model), "Guardado.")
        self.memory.call.assert_not_called()

    def test_a_model_cannot_confirm_a_write_rejected_by_durable_memory(self):
        self.ask(1, "Alquiler 92 USD mensual.", self.assistant("Entendido."))
        def model(**request):
            if request["messages"][-1]["role"] == "user":
                return tool_stream("save_obligation", {"label": "Alquiler", "amount": "92",
                                                      "currency": "USD", "recurrence": "monthly"})
            return Stream(chunk("Guardado.", "stop"))
        self.assertNotEqual(self.ask(2, "Recuerda el segundo plan.", model, durable=True), "Guardado.")
        memory = FinancialMemory(PROFILE, "f" * 64, path=self.memory_file)
        self.assertEqual(memory.call("list_obligations", {})["obligations"], [])

    def test_private_user_and_assistant_text_not_in_next_request(self):
        for turn, private in enumerate(("Transcripción privada: CedroAzul42", "Mi saldo es 4.12345 BTC",
                                         "Mi pin es 12345", "Operación " + "e" * 64), 1):
            self.ask(turn, private, self.assistant(private))
        def check(previous):
            wire = json.dumps(previous)
            for private in ("CedroAzul42", "4.12345", "12345", "e" * 64):
                self.assertNotIn(private, wire)
        self.ask(5, "Hola", self.assistant("Hola", check))

    def test_scope_and_legacy_isolation(self):
        self.ask(1, "Me gusta el Cedro.", self.assistant("Entendido."))
        for session, profile in ((SESSION, "8" * 64), ("9" * 64, PROFILE), (None, PROFILE)):
            with self.subTest(session=session):
                self.ask(2, "Hola", self.assistant("Hola", lambda previous: self.assertEqual(previous, [])), session, profile)

    def test_both_reset_commands_work_offline_and_replay_cannot_clear_newer_turns(self):
        for index, command in enumerate(("olvida esta conversación", "forget this conversation", "Borra mi memoria")):
            with self.subTest(command=command):
                self.history = RecentConversation()
                self.ask(10, "La primera opción era Cedro", self.assistant("Perfecto"))
                no_model = Mock(side_effect=AssertionError)
                with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
                    self.ask(11 + index, command, no_model, durable=True)
                self.ask(15, "Ahora hablemos de Olivo", self.assistant("De acuerdo",
                         lambda prior: self.assertEqual(prior, [])))
                self.ask(11 + index, command, no_model, durable=True)
                def seen(prior):
                    self.assertEqual(len(prior), 2)
                    self.assertIn("Olivo", prior[0]["content"])
                    self.assertNotIn("Cedro", json.dumps(prior))
                self.ask(16, "¿De qué hablábamos?", self.assistant("Olivo", seen))
                no_model.assert_not_called()

    def test_chat_reset_preserves_explicit_obligation_and_full_reset_erases_it(self):
        text = "Guarda Internet 95000 COP cada mes."
        memory = FinancialMemory(PROFILE, "7" * 64, path=self.memory_file, allowed_writes=allowed_memory_writes(text))
        memory.call("save_obligation", {"label": "Internet", "amount": "95000", "currency": "COP", "recurrence": "monthly"})
        no_model = Mock(side_effect=AssertionError)
        self.ask(11, "Beli, olvida esta conversación", no_model, durable=True)
        self.assertEqual([row["label"] for row in memory.call("list_obligations", {})["obligations"]], ["Internet"])
        self.ask(12, "Borra mi memoria", no_model, durable=True)
        self.assertEqual(memory.call("list_obligations", {})["obligations"], [])
        no_model.assert_not_called()

    def test_redelivery_after_restart_cannot_restore_an_expired_message(self):
        self.ask(1, "Mi plan se llama Cedro.", self.assistant("Entendido."))
        self.history = RecentConversation()
        self.ask(1, "Mi plan se llama Cedro.", self.assistant("Entendido."), retry=True)
        self.ask(2, "Hola", self.assistant("Hola", lambda prior: self.assertEqual(prior, [])))
