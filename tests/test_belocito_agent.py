import io
import json
import os
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch

from banking.belo_capabilities import descriptor
from gateway.belocito import AgentUnavailable, BELO_ACCOUNT_READS, BELO_PREVIEWS, PRIOR_CONNECTOR, TurnTools, respond
from gateway.belocito_memory import WEEKLY_SPENDING
from gateway.clients import BelocitoClient
from gateway.conversation import RecentConversation
from gateway.hermes_intent_service import handler_for
from tests.test_hermes_intent_service import Stream, chunk


BINDING, PROFILE, TURN = "b" * 64, "a" * 64, "c" * 64


def tool_owner(*names, data=None):
    owner = Mock()
    owner.tools.return_value = [{"name": name, "description": name,
                                 "inputSchema": {"type": "object", "properties": {}}} for name in names]
    owner.call.return_value = data
    owner.legacy_available.return_value = False
    return owner


def tool_stream(name, args, identifier="call_fixture"):
    function = SimpleNamespace(name=name, arguments=json.dumps(args))
    part = SimpleNamespace(index=0, id=identifier, type="function", function=function)
    return Stream(chunk(None, tool_calls=[part]), chunk("", "tool_calls"))


@patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic", "HERMES_OPENAI_MODEL": "gpt-6.1-terra"})
class BelocitoTests(unittest.TestCase):
    def setUp(self):
        self.belo = tool_owner("account.balances", data={"balances": [
            {"currency": "ETH", "amount": "654.78"}, {"currency": "BTC", "amount": "0.054321999"}]})
        self.memory = tool_owner("list_obligations", data={"obligations": []})
        self.linked = tool_owner()

    def ask(self, text, call, binding=BINDING):
        return respond(text, binding, PROFILE, TURN, call=call, belo=self.belo, memory=self.memory, linked=self.linked)

    def test_actual_tool_envelope_and_only_selected_result_reaches_sender(self):
        def model(**request):
            wire = json.dumps(request["messages"])
            for private in (BINDING, PROFILE, TURN, "0.054321999", "654.78"):
                self.assertNotIn(private, wire)
            self.assertEqual(request["base_url"], "https://api.openai.com/v1")
            self.assertEqual(request["model"], "gpt-6.1-terra")
            self.assertFalse(request["extra_body"]["store"])
            self.assertFalse(request["extra_body"]["parallel_tool_calls"])
            self.assertEqual(request["extra_body"]["reasoning_effort"], "none")
            self.assertTrue(request["stream"])
            last = request["messages"][-1]
            if last["role"] == "user":
                return tool_stream("account_balances", {"scope": "assets", "assets": ["BTC"]})
            evidence = json.loads(last["content"])
            return Stream(chunk("Tu saldo es " + evidence["display"] + ".", "stop"))

        with redirect_stdout(io.StringIO()) as audit:
            result = self.ask("¿Cuál es mi saldo de Bitcoin?", model)
        self.assertEqual(result, "Tu saldo es BTC 0.054321999.")
        self.belo.call.assert_called_once_with("account.balances", {})
        self.linked.legacy_available.assert_not_called()
        self.assertEqual(json.loads(audit.getvalue()), {"event": "belo_direct_read", "count": 1})

    def test_migration_transport_only_after_failed_bound_discovery(self):
        self.belo.tools.return_value = []
        self.linked.legacy_available.return_value = True
        self.linked.call.return_value = {"balances": [{"currency": "BTC", "amount": "0"}]}
        tools = TurnTools("my bitcoin balance", BINDING, self.belo, self.memory, self.linked)
        with redirect_stdout(io.StringIO()) as audit:
            evidence = tools.run(PRIOR_CONNECTOR, {"scope": "assets", "assets": ["BTC"]})
        self.assertEqual(tools.finish(evidence["display"]), "BTC 0")
        self.assertEqual(json.loads(audit.getvalue())["event"], "belo_connector_read")
        self.linked.call.assert_called_once_with(PRIOR_CONNECTOR, {})
        self.linked.legacy_available.reset_mock()
        self.assertNotIn(PRIOR_CONNECTOR, TurnTools("hello", "", self.belo, self.memory, self.linked).routes)
        self.linked.legacy_available.assert_not_called()

    def test_telegram_uses_direct_balances_and_explains_an_unavailable_legacy_relay(self):
        self.linked.legacy_available.return_value = True

        def model(**request):
            specs = {item["function"]["name"] for item in request["tools"]}
            self.assertNotIn(PRIOR_CONNECTOR, specs)
            system = request["messages"][0]["content"]
            if "account_balances" not in specs:
                self.assertIn("older balance relay", system)
                return Stream(chunk("El saldo requiere el conector directo de belo en la Mac.", "stop"))
            self.assertNotIn("older balance relay", system)
            last = request["messages"][-1]
            if last["role"] == "user":
                return tool_stream("account_balances", {"scope": "assets", "assets": ["BTC"]})
            return Stream(chunk(json.loads(last["content"])["display"], "stop"))

        def ask():
            return respond("¿Cuál es mi saldo en BTC?", BINDING, PROFILE, TURN, channel="telegram",
                           call=model, belo=self.belo, memory=self.memory, linked=self.linked)

        with redirect_stdout(io.StringIO()):
            self.assertEqual(ask(), "BTC 0.054321999")
        self.belo.tools.return_value = []
        self.assertIn("conector directo", ask())
        self.linked.legacy_available.assert_not_called()
        self.linked.call.assert_not_called()

    def test_missing_offline_and_unsupported_reads_cannot_create_numbers(self):
        tools = TurnTools("show my LTC", BINDING, self.belo, self.memory, self.linked)
        with redirect_stdout(io.StringIO()):
            evidence = tools.run("account_balances", {"scope": "assets", "assets": ["LTC"]})
        self.assertEqual(evidence["status"], "not_reported")
        self.assertEqual(tools.finish("You have zero LTC."), "LTC · Sin dato en belo / Not reported by belo")
        self.belo.call.side_effect = OSError("fixture unavailable")
        tools = TurnTools("my bitcoin balance", BINDING, self.belo, self.memory, self.linked)
        self.assertIn("error", tools.run("account_balances", {"scope": "assets", "assets": ["BTC"]}))
        self.assertNotIn("BTC 100", tools.finish("Your balance is BTC 100."))
        self.assertIn("error", tools.run("unknown_payment_tool", {"amount": 10}))
        self.linked.call.assert_not_called()

    def test_malformed_or_implicit_scope_never_calls_the_provider(self):
        examples = ({}, {"currency": None}, {"scope": "all"}, {"scope": "assets", "assets": []},
                    {"scope": "all", "assets": ["BTC"]}, {"scope": "all", "assets": [], "other": True},
                    {"scope": "assets", "assets": ["BTC", "BTC"]}, {"scope": "assets", "assets": ["123"]},
                    {"scope": "assets", "assets": ["A B"]}, {"scope": "assets", "assets": [{}]},
                    {"scope": "assets", "assets": None}, {"scope": "assets", "assets": ["A" * 13]},
                    {"scope": "assets", "assets": ["A" + str(i) for i in range(41)]})
        for args in examples:
            with self.subTest(args=args):
                tools = TurnTools("¿Y la otra?", BINDING, self.belo, self.memory, self.linked)
                self.assertIn("error", tools.run("account_balances", args))
                self.assertNotIn("654.78", tools.finish("ETH 654.78"))
        self.belo.call.assert_not_called()

    def test_structured_selection_uses_any_provider_symbol_and_only_requested_rows(self):
        self.belo.call.return_value = {"balances": [{"currency": "A9Z", "amount": "0.0031"},
                                                    {"currency": "ETH", "amount": "654.78"}]}
        tools = TurnTools("La que te comenté y la de la semana pasada", BINDING,
                          self.belo, self.memory, self.linked)
        with redirect_stdout(io.StringIO()):
            evidence = tools.run("account_balances", {"scope": "assets", "assets": ["M7Q", "A9Z"]})
        self.assertEqual(evidence["status"], "partially_reported")
        self.assertNotIn("0.0031", json.dumps(evidence))
        reply = tools.finish(evidence["display"])
        self.assertTrue(reply.startswith("M7Q"))
        self.assertIn("Not reported", reply)
        self.assertIn("A9Z 0.0031", reply)
        self.assertNotIn("ETH", reply)
        self.belo.call.assert_called_once_with("account.balances", {})

    def test_all_assets_requires_explicit_structured_selection(self):
        def model(**request):
            last = request["messages"][-1]
            if last["role"] == "user":
                return tool_stream("account_balances", {"scope": "all", "assets": []})
            return Stream(chunk(json.loads(last["content"])["display"], "stop"))

        with redirect_stdout(io.StringIO()):
            reply = self.ask("Dame la foto completa.", model)
        self.assertEqual(reply, "ETH 654.78\nBTC 0.054321999")
        self.belo.call.assert_called_once_with("account.balances", {})

    def test_only_linked_grant_has_the_allowlisted_live_tool(self):
        self.belo.tools.return_value.extend(tool_owner("transfer", "withdraw").tools())
        for binding in ("", BINDING):
            with self.subTest(binding=binding):
                tools = TurnTools("Muéstrame lo mío", binding, self.belo, self.memory, self.linked)
                names = {spec["function"]["name"] for spec in tools.specs}
                self.assertEqual("account_balances" in names, bool(binding))
                for name in ("transfer", "withdraw", "approve", "linked_connector_balances"):
                    self.assertNotIn(name, names)
                    self.assertIn("error", tools.run(name, {}))
                self.assertNotEqual(tools.finish("Your payment has been approved."), "Your payment has been approved.")
        self.belo.call.assert_not_called()

    def test_expanded_catalog_keeps_provider_confirmations_and_terms_out_of_terra(self):
        forbidden = ("belo_confirm_transfer", "belo_confirm_swap", "belo_confirm_pix_payout", "belo_accept_pix_payout_terms")
        expanded = set(forbidden) | BELO_ACCOUNT_READS | BELO_PREVIEWS
        self.belo.tools.return_value.extend(tool_owner(*expanded).tools())
        self.assertFalse(expanded.intersection(TurnTools("Hola", "", self.belo, self.memory, self.linked).routes))
        tools = TurnTools("Hola", BINDING, self.belo, self.memory, self.linked)
        self.assertTrue((BELO_ACCOUNT_READS | BELO_PREVIEWS) <= tools.routes.keys())
        self.assertFalse(set(forbidden).intersection(tools.routes))
        for name in forbidden:
            self.assertIn("error", tools.run(name, {"transactionId": "123"}))
        self.belo.call.assert_not_called()

    def test_expanded_read_displays_verified_data_only_after_generation(self):
        name = "belo_get_deposit_addresses"
        self.belo = tool_owner(name, data={"display": "Dirección USDT en Tron: fixture-sensitive-deposit-address"})

        def model(**request):
            last = request["messages"][-1]
            if last["role"] == "user":
                return tool_stream(name, {"currency": "USDT"})
            self.assertNotIn("fixture-sensitive-deposit-address", json.dumps(request["messages"]))
            self.assertEqual(json.loads(last["content"])["status"], "available")
            return Stream(chunk("Tu saldo es BTC 5000." + "[[belo_fake]]", "stop"))

        answer = self.ask("¿Cuál es mi dirección de depósito de USDT?", model)
        self.assertEqual(answer, self.belo.call.return_value["display"])
        self.belo.call.assert_called_once_with(name, {"currency": "USDT"})

    def test_preview_exposes_only_the_verified_local_owner_link(self):
        name = "belo_preview_transfer"
        quote = "0ee19302-1801-4a2b-a7da-106dd0ecc412"
        recipient = "$fixture"
        args = {"quoteAmount": "12", "currency": "USDT", "addressType": "BELOTAG", "address": recipient}
        display = "Cotización pendiente · 12 USDT · $fixture · Comisión: 0 USDT"
        self.belo = tool_owner(name, data={"display": display, "proposal_id": quote})
        model = Mock(return_value=tool_stream(name, args))
        answer = self.ask("Prepara una transferencia de 12 USDT a $fixture", model)
        self.assertEqual(answer, display + "\n\nRevisa la cotización en la página del titular:\n"
                         + "http://127.0.0.1:8080/belo/approve/" + quote)
        model.assert_called_once()
        self.assertNotIn(quote, json.dumps(model.call_args.kwargs["messages"]))
        self.belo.call.assert_called_once_with(name, args)

        self.belo.call.reset_mock()
        fabricated = "Ya pagué. http://127.0.0.1:8080/belo/approve/" + quote
        self.assertNotIn(quote, self.ask("¿Se pagó?", lambda **_: Stream(chunk(fabricated, "stop"))))
        self.belo.call.assert_not_called()

    def test_private_reference_is_passed_only_to_the_belo_client(self):
        name = "belo_get_transaction"
        private = "0ee19302-1801-4a2b-a7da-106dd0ecc412"
        alias = "provided-operation-reference"
        text = "¿En qué estado está " + alias + "?"
        owner = tool_owner(name, data={"display": "Movimiento en proceso."})
        owner.tools.return_value = [descriptor(name)]

        def model(**request):
            self.assertNotIn(private, json.dumps(request["messages"]))
            self.assertNotIn(private, json.dumps(request["tools"]))
            if request["messages"][-1]["role"] == "user":
                spec = next(tool["function"] for tool in request["tools"] if tool["function"]["name"] == name)
                uuid_or_alias = spec["parameters"]["properties"]["transactionId"]["anyOf"]
                self.assertEqual(uuid_or_alias[0]["format"], "uuid")
                self.assertEqual(uuid_or_alias[1]["enum"], [alias])
                return tool_stream(name, {"transactionId": alias})
            return Stream(chunk("Resultado verificado.", "stop"))

        with patch("banking.hermes_mcp.BeloSession", return_value=owner) as client:
            result = respond(text, BINDING, PROFILE, TURN, private_reference=private,
                             call=model, memory=self.memory, linked=self.linked)
        self.assertEqual(result, "Movimiento en proceso.")
        client.assert_called_once_with(BINDING, turn=TURN, private_reference=private)
        owner.call.assert_called_once_with(name, {"transactionId": alias})

    def test_ordinary_planning_preserves_grounded_recommendations_and_separate_balance_caveat(self):
        self.memory.call.return_value = {"obligations": [{"label": "Rent", "currency": "COP", "amount": "120"}]}
        examples = (("¿Qué obligación me conviene atender primero este mes?",
                     "Separa COP 120 para el arriendo. No conozco tu saldo actual."),
                    ("Help me decide which bill to cover first.",
                     "Set aside COP 120 for rent. I don't have a verified balance."))
        for text, advice in examples:
            with self.subTest(text=text):
                def model(**request):
                    if request["messages"][-1]["role"] == "user":
                        return tool_stream("list_obligations", {})
                    return Stream(chunk(advice, "stop"))

                self.assertEqual(self.ask(text, model), advice)
        self.belo.call.assert_not_called()

    def test_model_selects_a_profile_read_without_gateway_vocabulary(self):
        self.memory = tool_owner("usage_summary", data={"enabled": False, "counts": {}})
        def model(**request):
            if request["messages"][-1]["role"] == "user":
                return tool_stream("usage_summary", {})
            return Stream(chunk("El aprendizaje está desactivado.", "stop"))
        self.assertEqual(self.ask("¿Seguimos con aquello encendido?", model), "El aprendizaje está desactivado.")
        self.memory.call.assert_called_once_with("usage_summary", {})
        self.belo.call.assert_not_called()

    def test_no_model_tool_request_means_no_data_read(self):
        response = "Claro, pasemos a otro tema."
        self.assertEqual(self.ask("Dejemos lo mío tranquilo.", lambda **kwargs: Stream(chunk(response, "stop"))), response)
        self.belo.call.assert_not_called()
        self.memory.call.assert_not_called()

    def test_spoken_weekly_spending_compares_only_explicit_comparable_totals(self):
        supplied = "Gasté 80 COP esta semana y 100 COP la semana pasada en el mismo tramo. ¿En cuánto cambió el gasto?"
        mixed = "Gasté 80 COP esta semana y 100 USDC la semana pasada en el mismo tramo. ¿En cuánto cambió el gasto?"
        details = ("Gasté 80 COP y 10 USDC esta semana y 100 COP y 5 USDC la semana pasada en el mismo tramo. "
                   "¿En cuánto cambió el gasto? Incluye todas las monedas.")
        cases = {supplied: "Gastaste un 20 por ciento menos.",
                 supplied.replace("80 COP", "96,75 COP"): "Gastaste cerca de un 3 por ciento menos.",
                 mixed: "¿En qué moneda quieres comparar tus gastos? Necesito el total de ambas semanas en esa moneda.",
                 supplied + " Dame el detalle por moneda.": "80 COP esta semana y 100 COP la semana pasada. Gastaste un 20 por ciento menos.",
                 details: "80 COP esta semana y 100 COP la semana pasada. Gastaste un 20 por ciento menos. "
                          "10 USDC esta semana y 5 USDC la semana pasada. Gastaste un 100 por ciento más.",
                 supplied.replace("100 COP", "0 COP"): "El porcentaje no se puede calcular porque la semana pasada el gasto fue cero."}
        model = Mock()
        for question, expected in cases.items():
            with self.subTest(question=question):
                result = respond(question, BINDING, PROFILE, TURN, voice=True, call=model, belo=self.belo,
                                 memory=self.memory, linked=self.linked)
                self.assertEqual(result, expected)
        model.assert_not_called()
        self.belo.call.assert_not_called()

    def test_spoken_weekly_spending_keeps_model_fallback_grounded(self):
        def model(**request):
            prompt = request["messages"][0]["content"]
            self.assertIn("give only the percentage", prompt)
            self.assertIn("unless the user asks for details or all currencies", prompt)
            self.assertIn("Compare equal elapsed parts of each week", prompt)
            self.assertIn("only if every conversion is verified", prompt)
            return Stream(chunk("Necesito totales comparables para calcular el cambio.", "stop"))

        answer = respond("¿Qué tanto cambió mi gasto esta semana?", BINDING, PROFILE, TURN, voice=True, call=model,
                         belo=self.belo, memory=self.memory, linked=self.linked)
        self.assertEqual(answer, "Necesito totales comparables para calcular el cambio.")
        self.memory.call.assert_not_called()

    def test_monthly_spending_starts_with_a_summary_and_only_expands_on_request(self):
        current = datetime.now(timezone.utc)
        period = current.strftime("%Y-%m")
        self.memory = tool_owner("monthly_spending", data={
            "as_of": current.date().isoformat(), "period": period, "previous_period": "2026-10",
            "previous_available": True, "category_available": True,
            "monthly": [{"currency": "COP", "current": "130.65", "previous": "100", "change_percent": "30.65"}],
            "categories": [{"category": "Netflix", "currency": "COP", "amount": "130.65"}],
        })
        for voice in (False, True):
            with self.subTest(voice=voice):
                self.memory.call.reset_mock()
                history = RecentConversation()
                model = Mock(return_value=tool_stream("monthly_spending", {"language": "es"}))
                args = {"session": "d" * 64, "history": history, "voice": voice, "call": model,
                        "belo": self.belo, "memory": self.memory, "linked": self.linked}
                result = respond("¿Cuánto gasté en subscripciones respecto al mes anterior?",
                                 BINDING, PROFILE, TURN, **args)
                percentage = "cerca de un 31 por ciento" if voice else "un 30,65 %"
                self.assertEqual(result, f"Este mes gastaste {percentage} más en suscripciones que el mes pasado. ¿Quieres el desglose?")
                self.memory.call.assert_called_once_with("monthly_spending", {"category": "subscriptions", "language": "es"})
                expanded = respond("Sí, por favor.", BINDING, PROFILE, "e" * 64, **args)
                self.assertIn("Netflix · 130,65 COP", expanded)
                self.assertIn("COP · 130,65 / 100 (30,65 %)", expanded)
                self.assertEqual(model.call_count, 1)
                self.memory.call.assert_called_with("monthly_spending",
                                                    {"category": "subscriptions", "language": "es", "month": period})

    def test_weekly_spending_tool_uses_only_the_verified_report_to_form_the_spoken_reply(self):
        self.memory.tools.return_value = [WEEKLY_SPENDING]
        report = [{"currency": "USD", "current": "80", "previous": "100"}]
        self.memory.call.return_value = {"as_of": "2026-11-25T13:00:00-05:00", "weekly": report}
        cases = ((False, {}, "Gastaste un 20 por ciento menos."),
                 (True, {}, "¿En qué moneda quieres comparar el gasto?"),
                 (True, {"currency": "USD"}, "Gastaste un 20 por ciento menos."),
                 (True, {"details": True}, "80 USD esta semana y 100 USD la semana pasada. Gastaste un 20 por ciento menos. "
                  "10 COP esta semana y 5 COP la semana pasada. Gastaste un 100 por ciento más."))
        for multiple, options, expected in cases:
            if multiple and len(report) == 1:
                report.append({"currency": "COP", "current": "10", "previous": "5"})
            args = {"language": "es", **options}

            def model(**request):
                last = request["messages"][-1]
                if last["role"] == "user":
                    return tool_stream("weekly_spending", args)
                evidence = json.loads(last["content"])
                self.assertEqual(set(evidence), {"display", "status"})
                self.assertEqual(evidence["status"], "available")
                return Stream(chunk("Gastaste 99 por ciento más en ETH.", "stop"))

            with self.subTest(options=options):
                result = respond("¿Cuánto cambió mi gasto esta semana?", BINDING, PROFILE, TURN, voice=True,
                                 call=model, belo=self.belo, memory=self.memory, linked=self.linked)
                self.assertEqual(result, expected)

    def test_spoken_anomaly_count_and_written_breakdown_use_the_scoped_report(self):
        self.memory = tool_owner("spending_anomalies", data={
            "as_of": "2026-11-25", "period": "2026-11", "anomalies": [
                {"date": "2026-11-23", "category": "food", "currency": "USD", "amount": "95.32"},
                {"date": "2026-11-17", "category": "transport", "currency": "COP", "amount": "127000"},
            ],
        })
        model = Mock(side_effect=[tool_stream("spending_anomalies", {"language": "es"}),
                                  Stream(chunk("He revisado el informe.", "stop"))])
        args = {"session": "d" * 64, "history": RecentConversation(), "call": model,
                "belo": self.belo, "memory": self.memory, "linked": self.linked}
        answer = respond("¿Tuve gastos inusuales?", BINDING, PROFILE, TURN, voice=True, **args)
        self.assertEqual(answer, "Encontré 2 gastos inusuales en noviembre de 2026. ¿Quieres el desglose?")
        details = respond("Sí, por favor.", BINDING, PROFILE, "e" * 64, **args)
        self.assertIn("Alimentación · 95,32 USD", details)
        self.assertIn("Transporte · 127.000 COP", details)
        self.memory.call.assert_called_with("spending_anomalies", {"language": "es", "month": "2026-11"})

    def test_collection_instructions_never_issue_a_payment_or_an_address(self):
        answer = self.ask("¿Me generas un enlace para que alguien me pague?", lambda **request:
                          tool_stream("belopay_collection_help", {"language": "es"}))
        self.assertIn("belopay → Cobrar", answer)
        self.assertNotIn("http", answer)
        self.belo.call.assert_not_called()

    def test_retired_wallet_has_no_tools_or_figures(self):
        tools = TurnTools("saldo de prueba", BINDING, self.belo, self.memory, self.linked)
        self.assertNotIn("demo_wallet_balance", tools.routes)
        self.assertIn("error", tools.run("demo_wallet_balance", {}))
        self.assertNotIn("300000", tools.finish("Saldo: COP 300000"))
        self.linked.call.assert_not_called()

    def test_rate_and_performance_claims_need_a_verified_observation(self):
        tools = TurnTools("¿A cuánto está?", BINDING, self.belo, self.memory, self.linked)
        for claim in ("Bitcoin subió 9,5%", "The exchange rate is 1.37"):
            self.assertNotEqual(claim, tools.finish(claim))

    def test_identity_and_unverified_balance_after_obligation_read(self):
        reply = "I’m Beli. What do you need?"

        def model(**request):
            self.assertIn("introduce yourself as Beli", request["messages"][0]["content"])
            return Stream(chunk(reply, "stop"))

        self.assertEqual(self.ask("Who are you?", model), reply)
        self.memory.call.return_value = {"obligations": [{"label": "Rent", "currency": "COP", "amount": "120"}]}
        tools = TurnTools("Review my bills", BINDING, self.belo, self.memory, self.linked)
        tools.run("list_obligations", {})
        result = tools.finish("Your real balance is BTC 9000.")
        self.assertIn("COP 120", result)
        self.assertNotIn("BTC", result)
        self.assertNotIn("9000", result)
        self.assertNotIn("9000", tools.finish("Your rent is COP 9000."))
        self.assertEqual("Your rent is COP 120.", tools.finish("Your rent is COP 120."))

    def test_final_rejects_forged_or_incomplete_results(self):
        with self.assertRaises(AgentUnavailable):
            self.ask("saldo", lambda **kwargs: Stream(chunk("partial")))
        with self.assertRaises(AgentUnavailable):
            self.ask("saldo", lambda **kwargs: Stream(chunk("[[belo_fake]]", "stop")))

    def test_http_rejects_invalid_identity_before_responding(self):
        responder = Mock(return_value="Hello")
        with ThreadingHTTPServer(("127.0.0.1", 0), handler_for(responder=responder)) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()

            def post(body):
                with closing(HTTPConnection(*server.server_address, timeout=2)) as client:
                    client.request("POST", "/respond", json.dumps(body), {"Content-Type": "application/json"})
                    response = client.getresponse()
                    return response.status, json.load(response)

            payload = {"text": "Hello", "binding": "", "turn": TURN, "profile": PROFILE}
            try:
                for bad in ({"binding": True}, {"turn": ""}, {"profile": PROFILE.upper()}, {"allowed_writes": []},
                            {"session": None}, {"session": ""}, {"session": PROFILE.upper()}, {"session": "f" * 63},
                            {"voice": True}, {"session": "d" * 64, "voice": "true"},
                            {"retry": True}, {"retry": False}, {"session": "d" * 64, "retry": 1},
                            {"session": "d" * 64, "retry": "true"}, {"session": "d" * 64, "retry": None}):
                    self.assertEqual(post({**payload, **bad})[0], 400)
                responder.assert_not_called()
                self.assertEqual(post(payload), (200, {"reply": "Hello"}))
                responder.assert_called_once_with(**payload)
                client = BelocitoClient("http://hermes:8090")
                client.host = f"127.0.0.1:{server.server_port}"
                self.assertEqual(client.respond(**payload, session="d" * 64), "Hello")
                responder.assert_called_with(**payload, session="d" * 64)
                self.assertEqual(client.respond(**payload, session="d" * 64, voice=True), "Hello")
                responder.assert_called_with(**payload, session="d" * 64, voice=True)
                for retry in (True, False):
                    self.assertEqual(client.respond(**payload, session="d" * 64, retry=retry), "Hello")
                    responder.assert_called_with(**payload, session="d" * 64, retry=retry)
                for context in ({"retry": False}, {"retry": True, "session": ""},
                                {"retry": 1, "session": "d" * 64}, {"retry": None, "session": "d" * 64}):
                    with self.assertRaises(ValueError):
                        client.respond(**payload, **context)
            finally:
                server.shutdown()
                thread.join()
