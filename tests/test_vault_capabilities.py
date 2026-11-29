import json
import os
import unittest
from unittest.mock import Mock, patch

from banking.belo_capabilities import descriptor
from gateway.belocito import respond
from gateway.conversation import RecentConversation
from tests.test_belocito_agent import BINDING, PROFILE, tool_owner, tool_stream
from tests.test_hermes_intent_service import Stream, chunk


@patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic"})
class VaultCapabilityTests(unittest.TestCase):
    def setUp(self):
        self.provider = tool_owner()
        self.provider.tools.return_value = [descriptor(name) for name in
                                           ("belo_list_vaults", "belo_get_vault", "belo_preview_transfer")]
        self.memory = tool_owner()
        self.history = RecentConversation()

    def ask(self, message, model, turn, *, binding=BINDING, session="e" * 64):
        return respond(message, binding, PROFILE, f"{turn:064x}", session=session, channel="telegram",
                       call=model, belo=self.provider, memory=self.memory, history=self.history)

    def show_spanish_guide(self):
        model = Mock(return_value=tool_stream("vault_movement_help", {"language": "es"}))
        answer = self.ask("Aparta 24.750 COP en la alcancía Excursión Naranja.", model, 1)
        model.assert_called_once()
        functions = {item["function"]["name"]: item["function"] for item in model.call_args.kwargs["tools"]}
        schema = functions["vault_movement_help"]["parameters"]
        self.assertEqual(set(schema["properties"]), {"language"})
        self.assertEqual(schema["required"], ["language"])
        self.assertFalse(schema["additionalProperties"])
        self.assertIn("belo_list_vaults", functions)
        self.assertIn("belo_preview_transfer", functions)
        self.assertIn("alcancía", answer.casefold())
        self.assertIn("app de belo", answer.casefold())
        self.assertNotIn("?", answer)
        self.assertNotIn("127.0.0.1", answer)
        self.assertNotIn("Excursión Naranja", answer)
        self.assertNotIn("24.750", answer)

    def test_voice_acknowledgement_text_yes_and_prior_amount_share_the_vault_context(self):
        self.show_spanish_guide()
        model = Mock(return_value=Stream(chunk('{"decision":"accept"}', "stop")))
        reply = self.ask("Sí, está bien.", model, 2)
        self.assertIn("entendido", reply.casefold())
        self.assertNotIn("?", reply)
        model.assert_called_once()
        request = model.call_args.kwargs
        self.assertFalse(request["tools"])
        self.assertIn("vault", request["messages"][0]["content"].lower())
        self.assertEqual(json.loads(request["messages"][-1]["content"])["reply"], "Sí, está bien.")
        for private in ("24.750", "24750", "naranja", BINDING, PROFILE):
            self.assertNotIn(private, json.dumps(request["messages"], ensure_ascii=False).lower())
        direct = Mock(side_effect=AssertionError("Unexpected remote call"))
        answer = self.ask("Si", direct, 3)
        self.assertIn("entendido", answer.casefold())
        direct.assert_not_called()
        refer_back = Mock(return_value=Stream(chunk('{"decision":"clarify"}', "stop")))
        answer = self.ask("Mover la cantidad de dinero que te mencioné.", refer_back, 4)
        refer_back.assert_called_once()
        self.assertIn("app de belo", answer.casefold())
        self.assertNotIn("verificado", answer.casefold())
        self.assertNotIn("24.750", answer)
        self.assertNotIn("?", answer)
        self.provider.call.assert_not_called()
        self.memory.call.assert_not_called()

    def test_failed_classifier_allows_a_new_topic_and_ordinary_followups(self):
        self.show_spanish_guide()
        model = Mock(side_effect=[OSError("Synthetic interruption"), Stream(chunk("¡Hola! Soy Ana de Belo.", "stop"))])
        answer = self.ask("¿Quién eres?", model, 2)
        self.assertIn("Ana de Belo", answer)
        classifier, normal = model.call_args_list
        self.assertFalse(classifier.kwargs["tools"])
        self.assertTrue(normal.kwargs["tools"])
        context = json.dumps(normal.kwargs["messages"][1:-1], ensure_ascii=False).lower()
        self.assertIn("vault", context)
        for private in ("naranja", "24.750", "24750", BINDING, PROFILE):
            self.assertNotIn(private, context)
        followup = Mock(return_value=Stream(chunk("Cuéntame qué necesitas.", "stop")))
        self.assertEqual(self.ask("Sí", followup, 3), "Cuéntame qué necesitas.")
        followup.assert_called_once()
        self.assertTrue(followup.call_args.kwargs["tools"])
        self.provider.call.assert_not_called()
        self.memory.call.assert_not_called()

    def test_unlinked_withdrawal_has_localized_help_without_offering_vault_access(self):
        model = Mock(return_value=tool_stream("vault_movement_help", {"language": "en"}))
        reply = self.ask("Withdraw 150 from my Violet reserve vault.", model, 1, binding="")
        model.assert_called_once()
        self.assertIn("belo app", reply.casefold())
        self.assertNotRegex(reply.casefold(), r"i can (?:show|check|list|read|look up)")
        self.assertNotIn("Violet", reply)
        self.assertNotIn("150", reply)
        self.assertNotIn("?", reply)
        self.provider.tools.assert_not_called()
        self.provider.call.assert_not_called()

    def test_new_explicit_transfer_to_a_recipient_still_returns_only_the_owner_review(self):
        self.ask("Put 900 into the travel vault.",
                 Mock(return_value=tool_stream("vault_movement_help", {"language": "en"})), 1)
        transfer = {"quoteAmount": "12", "currency": "USDT", "addressType": "BELOTAG", "address": "$fixture"}
        proposal = "016f4d4a-21e3-4cf6-80d6-eff29ee3b29f"
        self.provider.call.return_value = {"display": "Cotización · 12 USDT", "proposal_id": proposal}
        model = Mock(side_effect=[Stream(chunk('{"decision":"unrelated"}', "stop")),
                                  tool_stream("belo_preview_transfer", transfer)])
        answer = self.ask("Prepara una transferencia de 12 USDT al usuario $fixture.", model, 2)
        self.assertIn("http://127.0.0.1:8080/belo/approve/" + proposal, answer)
        self.provider.call.assert_called_once_with("belo_preview_transfer", transfer)

    def test_independent_chat_can_still_inspect_vaults_and_reject_an_unverified_balance(self):
        self.ask("Fund the Orange vault with 950 pesos.",
                 Mock(return_value=tool_stream("vault_movement_help", {"language": "en"})), 1)
        self.provider.call.return_value = {"display": "Alcancías de prueba · 3 COP"}

        def model(**request):
            messages = request["messages"]
            if messages[-1]["role"] == "user":
                self.assertEqual(len(messages), 2)
                return tool_stream("belo_list_vaults", {})
            self.assertNotIn("3 COP", json.dumps(messages))
            return Stream(chunk("Tu saldo es COP 99999.", "stop"))

        result = self.ask("¿Qué alcancías tengo?", model, 2, session="f" * 64)
        self.assertEqual(result, self.provider.call.return_value["display"])
        self.provider.call.assert_called_once_with("belo_list_vaults", {})
        no_evidence = self.ask("¿Cuál es mi saldo?", Mock(return_value=Stream(chunk("Tu saldo es COP 99999.", "stop"))),
                               3, session="f" * 64)
        self.assertNotIn("99999", no_evidence)
        self.assertIn("verificado", no_evidence)
