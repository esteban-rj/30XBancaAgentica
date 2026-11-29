import json
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from banking.staging_ledger import StagingLedger, binding_for, iso
from banking.staging_provider import StagingProvider
from gateway import analytics
from gateway.belocito import respond
from gateway.conversation import RecentConversation
from gateway.intent import REFERENCE_ALIAS, prepare_message
from gateway.spending_forecast import holt_forecast
from gateway.store import Ledger
from gateway.telegram_channel import PAIRED, TelegramChannel


def event(content, finish=None, tool=None):
    delta = SimpleNamespace(content=content, refusal=None, tool_calls=tool, function_call=None)
    return SimpleNamespace(choices=[SimpleNamespace(index=0, delta=delta, finish_reason=finish)])


class StagingChatLinksTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        simulator = StagingLedger(root / "simulation.sqlite3")
        self.luna = StagingProvider(simulator, "luna")
        self.sol = StagingProvider(simulator, "sol")
        self.ledger = Ledger(root / "gateway.sqlite3")
        sender = "100001"
        invite = self.ledger.invite(sender)
        with self.ledger.transaction() as state:
            self.assertTrue(state.redeem(sender, invite, int(self.ledger.clock())))
            state.bind_connector(binding_for("luna"))
        self.api = Mock()
        self.history = RecentConversation()
        self.chat = TelegramChannel(self.ledger, self.api, "4040", agent=SimpleNamespace(respond=self.respond))
        self.model_turns = []
        self.use_tool = None
        self.model_reply = "Listo."
        self.turn_number = 10
        for guard in (
            patch.dict("os.environ", {"BANK_ENVIRONMENT": "staging", "OPENAI_API_KEY": "synthetic-model-key",
                                      "BELOCITO_DB": str(root / "memory.sqlite3"),
                                      "ANALYTICS_DB": str(root / "analytics.sqlite3")}),
            patch("banking.hermes_mcp.current_token", side_effect=OSError("No live provider in staging")),
            patch("banking.hermes_mcp.rpc_request", side_effect=self.provider_rpc),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        self.assertEqual(self.send("/start " + self.chat.invite("90001")), PAIRED)

    def provider_rpc(self, binding, directory, message):
        self.assertEqual(binding, binding_for("luna"))
        return self.luna.agent(message)

    def respond(self, *args, **kwargs):
        return respond(*args, **kwargs, call=self.model, history=self.history, channel="telegram")

    def model(self, **request):
        self.model_turns.append(request["messages"])
        last = request["messages"][-1]
        if self.use_tool and last["role"] == "user":
            name, arguments = self.use_tool
            function = SimpleNamespace(name=name, arguments=json.dumps(arguments))
            part = SimpleNamespace(index=0, id="fixture", type="function", function=function)
            yield event(None, tool=[part])
            yield event("", "tool_calls")
        else:
            yield event(self.model_reply, "stop")

    def send(self, text):
        return self.deliver("text", {"body": text})

    def deliver(self, kind, payload):
        self.turn_number += 1
        self.chat.handle({"id": f"telegram:4040:90001:{self.turn_number}", "from": "90001", "type": kind, kind: payload})
        if self.api.send.call_args:
            return self.api.send.call_args.args[1]

    def test_text_and_voice_deliver_localized_spending_categories(self):
        with self.ledger.transaction() as state:
            profile = state.binding["agent_profile"]
        self.assertTrue(analytics.sync_history(analytics.database_path(), profile, binding_for("luna"), page_budget=40))
        last_month = analytics.month_start(datetime.now(timezone.utc), -1).strftime("%Y-%m")
        self.chat.transcriber = Mock()
        self.api.audio.return_value = b"synthetic voice note"

        def ask_by_text_and_voice(question):
            written = self.send(question)
            self.chat.transcriber.transcribe.return_value = question
            spoken = self.deliver("audio", {"id": "synthetic-note", "mime_type": "audio/ogg"})
            self.chat.transcriber.transcribe.assert_called_with(self.api.audio.return_value)
            self.assertEqual(spoken, written)
            return written

        for language, monthly, unusual, categories, shopping in (
            ("es", "Muéstrame mis gastos del mes pasado. Dame el desglose en USDT por categoría.", "¿Qué gastos inusuales tuve este mes?",
             ("Alimentación", "Vivienda", "Ocio", "Compras", "Transporte", "Servicios públicos"), "Compras"),
            ("en", "Show my spending last month. Give me the USDT breakdown by category.", "Which expenses were unusual this month?",
             ("Food & groceries", "Housing", "Leisure", "Shopping", "Transport", "Utilities"), "Shopping"),
        ):
            with self.subTest(language=language):
                self.use_tool = ("monthly_spending", {"language": language, "month": last_month, "currency": "USDT"})
                report = ask_by_text_and_voice(monthly)
                for category in categories:
                    self.assertRegex(report, rf"(?m)^{category} · [\d.,]+ USDT$")
                self.assertNotIn("\nfood ·", report)
                self.use_tool = ("spending_anomalies", {"language": language})
                report = ask_by_text_and_voice(unusual)
                expected_amount = "1.500" if language == "es" else "1,500"
                self.assertIn(f" · {shopping} · {expected_amount} USDT", report)
                self.assertNotIn(" · shopping · ", report)
                self.assertNotIn("1500 USDT", json.dumps(self.model_turns))
                self.assertNotIn(f"{expected_amount} USDT", json.dumps(self.model_turns))

    def test_monthly_spending_defaults_to_usd_and_preserves_explicit_currency(self):
        with self.ledger.transaction() as state:
            profile = state.binding["agent_profile"]
        binding = binding_for("luna")
        path = analytics.database_path()
        self.assertTrue(analytics.sync_history(path, profile, binding, page_budget=40))
        last_month = analytics.month_start(datetime.now(timezone.utc), -1).strftime("%Y-%m")
        source = analytics.dashboard_snapshot(path, profile, binding, month=last_month)["monthly"]
        amounts = {row["currency"]: Decimal(row["current"]) for row in source if Decimal(row["current"])}
        self.assertEqual(amounts.keys(), {"COP", "USDT"})
        expected = amounts["COP"] / Decimal("4000") + amounts["USDT"] * Decimal("0.98")
        total = format(expected, ",.2f").translate(str.maketrans(".,", ",."))
        args = {"language": "es", "month": last_month}

        def rates(days):
            return {code: {day: Decimal("4000") if code == "COP" else Decimal("0.98") for day in dates}
                    for code, dates in days.items()}

        with patch("gateway.spending_usd.historical_rates", side_effect=rates) as source_rates:
            self.use_tool = ("monthly_spending", args)
            answer = self.send("¿Cuánto gasté el mes pasado?")
            self.assertIn(f"{total} USD", answer)
            self.assertTrue(answer.endswith("¿Quieres el desglose?"))
            self.assertNotIn("USDT", answer)
            self.use_tool = ("monthly_spending", {**args, "currency": "COP"})
            answer = self.send("¿Cuánto gasté en pesos colombianos el mes pasado?")
            self.assertIn("COP", answer)
            self.assertNotIn("USD", answer)
            source_rates.assert_called_once()

        with patch("gateway.spending_usd.historical_rates",
                   side_effect=lambda days: {code: {} for code in days}):
            self.use_tool = ("monthly_spending", args)
            self.assertIn("Me faltan tasas verificadas de COP, USDT", self.send("¿Cuánto gasté el mes pasado?"))

    def test_next_month_forecast_defaults_to_usd_and_preserves_explicit_currency(self):
        with self.ledger.transaction() as state:
            profile = state.binding["agent_profile"]
        path = analytics.database_path()
        binding = binding_for("luna")
        args = {"language": "es"}
        self.use_tool = ("next_month_forecast", args)
        question = "¿Cuánto gastaremos el próximo mes?"
        cop_per_usd, usd_per_usdt = Decimal("4000"), Decimal("0.98")

        def rates(days):
            self.assertEqual(days.keys(), {"COP", "USDT"})
            return {code: dict.fromkeys(dates, cop_per_usd if code == "COP" else usd_per_usdt)
                    for code, dates in days.items()}

        with patch("gateway.spending_usd.historical_rates", side_effect=rates) as lookup:
            self.assertIn("Necesito tres meses completos", self.send(question))
            lookup.assert_not_called()
            self.assertTrue(analytics.sync_history(path, profile, binding, page_budget=40))
            today = datetime.now(analytics.BOGOTA).date()
            months = [analytics.month_start(today, offset).strftime("%Y-%m") for offset in range(-6, 0)]
            totals = []
            for month in months:
                rows = analytics.dashboard_snapshot(path, profile, binding, month=month)["monthly"]
                totals.append({row["currency"]: Decimal(row["current"]) for row in rows})
            converted = [month["COP"] / cop_per_usd + month["USDT"] * usd_per_usdt for month in totals]
            usd_projection = holt_forecast(converted, steps=2).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            cop_projection = holt_forecast([month["COP"] for month in totals], steps=2).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP)
            expected_usd = format(usd_projection, ",f")
            expected_cop = format(cop_projection, ",f")
            spanish = str.maketrans(".,", ",.")

            answer = self.send(question)
            self.assertIn(f"estimo un gasto de {expected_usd.translate(spanish)} USD", answer)
            self.assertNotIn("COP", answer)
            self.assertNotIn("USDT", answer)
            self.assertIn("últimos 6 meses completos", answer)

            self.use_tool = ("next_month_forecast", {**args, "currency": "COP"})
            answer = self.send("¿Cuánto gastaremos en pesos colombianos el próximo mes?")
            self.assertIn(f"estimo un gasto de {expected_cop.translate(spanish)} COP", answer)
            self.assertNotIn("USD", answer)
            lookup.assert_called_once()

        self.use_tool = ("next_month_forecast", args)
        with patch("gateway.spending_usd.historical_rates", side_effect=lambda days: {
                code: {day: rate for day, rate in observations.items() if day[:7] >= months[-4]}
                for code, observations in rates(days).items()}):
            answer = self.send(question)
        self.assertIn("USD", answer)
        self.assertIn("últimos 4 meses completos", answer)

        with patch("gateway.spending_usd.historical_rates", side_effect=lambda days: {code: {} for code in days}):
            answer = self.send(question)
        self.assertIn("Me faltan tasas verificadas de COP, USDT", answer)
        self.assertNotIn("estimo un gasto de", answer)
        self.assertEqual(len(self.model_turns), 5)

    def test_market_comparison_defaults_to_text_and_speaks_a_rounded_summary_when_requested(self):
        self.chat.transcriber = Mock()
        self.api.audio.return_value = b"synthetic voice note"
        self.chat.speaker = Mock()
        self.chat.speaker.synthesize.return_value = b"OggS synthetic reply"
        self.use_tool = ("get_market_reference", {"base": "ARS", "quote": "USD", "period": "1m", "language": "es"})
        question = "¿Cómo cambió el peso argentino frente al dólar en el último mes?"
        voice_note = {"id": "synthetic-note", "mime_type": "audio/ogg"}
        observations = [(date(2026, 11, 27), Decimal("0.000968")),
                        (date(2026, 10, 27), Decimal("0.001"))]

        def report_read(provider, base, quote, day):
            self.assertEqual((base, quote), ("ARS", "USD"))
            return observations[1 if day.month == 10 else 0]

        with patch("gateway.market.market_today", return_value=date(2026, 11, 27)), patch(
            "gateway.market.read_rate", side_effect=report_read,
        ):
            written = self.send(question)
            self.chat.transcriber.transcribe.return_value = question
            self.assertEqual(self.deliver("audio", voice_note), written)
            self.assertIn("-3.20%", written)
            self.chat.speaker.synthesize.assert_not_called()
            self.api.send_voice.assert_not_called()

            voice_request = question + " Respóndeme en voz."
            for kind, payload in (("text", {"body": voice_request}), ("audio", voice_note)):
                with self.subTest(kind=kind):
                    self.api.send.reset_mock()
                    self.api.send_voice.reset_mock()
                    self.chat.speaker.synthesize.reset_mock()
                    self.chat.transcriber.transcribe.return_value = voice_request
                    self.deliver(kind, payload)
                    self.api.send.assert_not_called()
                    self.api.send_voice.assert_called_once_with("90001", b"OggS synthetic reply")
                    self.chat.speaker.synthesize.assert_called_once()
                    speech = self.chat.speaker.synthesize.call_args.args[0]
                    self.assertIn("peso argentino", speech)
                    self.assertIn("cayó", speech)
                    self.assertIn("3 por ciento", speech)
                    self.assertTrue(speech.endswith("¿Quieres el desglose?"))
                    self.assertNotIn("3.20", speech)
                    self.assertNotIn("0.000968", speech)

    def test_vault_selection_leads_to_owner_review_after_an_explicit_quote_request(self):
        new_vault = self.luna.call("belo_preview_create_vault", {"name": "Respaldo", "currency": "USDT"}, "c" * 64)
        self.assertEqual(self.luna.owner({"op": "confirm", "id": new_vault["id"]})["status"], "success")
        vaults = self.luna.call("belo_list_vaults", {"currencyCode": "USDT"})["data"]
        identifier, = [row["id"] for row in vaults if row["details"]["name"] == "Respaldo"]
        now = self.luna.ledger.clock()
        with patch("gateway.income.now", return_value=iso(now - 2)):
            self.assertIn("20%", self.send("activa avisos de ingresos al 20%"))
        self.luna.call("belo_simulate_deposit", {"amount": "25", "currency": "USDT"}, "d" * 64)
        with patch("gateway.income.now", return_value=iso(now + 2)):
            self.assertIn("en una alcancía", self.send("Hola"))
        options = self.send("Sí")
        self.assertIn("5 USDT", options)
        self.assertIn("Viajes", options)
        self.assertIn("Respaldo", options)
        guide = self.send("Respaldo")
        requested = f"Prepara una cotización para ingresar 5 USDT en la alcancía ID {identifier}"
        self.assertIn(requested, guide)
        self.assertNotIn("http://", guide)
        self.use_tool = ("belo_preview_fund_vault", {"vaultId": identifier, "amount": "5"})
        proposal = self.send(requested)
        self.assertIn("http://127.0.0.1:18080/belo/approve/", proposal)
        quote_id = proposal.rsplit("/", 1)[1]
        self.assertEqual(self.luna.call("belo_get_vault", {"vaultId": identifier})["balance"], "0")
        with self.assertRaises(ValueError):
            self.luna.agent({"op": "confirm", "id": quote_id})
        self.assertEqual(self.luna.owner({"op": "confirm", "id": quote_id})["status"], "success")
        self.assertEqual(self.luna.call("belo_get_vault", {"vaultId": identifier})["balance"], "5")

    def test_app_generated_collection_links_survive_gateway_without_model_disclosure(self):
        self.use_tool = ("belo_create_collection_link", {"amount": "19", "currency": "USDT"})
        created = self.send("Crea un cobro de 19 USDT")
        expected = self.luna.call("belo_list_collection_links", {})["data"][0]["uri"]
        self.assertIn("Enlace para cobrar a la otra cuenta de Beli", created)
        self.assertTrue(created.endswith(expected))
        self.assertNotIn(expected, json.dumps(self.model_turns))
        second = self.luna.call("belo_create_collection_link", {"amount": "5", "currency": "USDT"}, "e" * 64)["uri"]
        self.use_tool = ("belo_list_collection_links", {})
        listed = self.send("Consulta mis cobros")
        self.assertTrue(listed.startswith("Tus enlaces de cobro\n"))
        self.assertIn(expected, listed)
        self.assertIn(second, listed)
        self.assertNotIn(second, json.dumps(self.model_turns))

    def test_collection_payment_receives_private_uuid_and_links_to_staging_review(self):
        link = self.sol.call("belo_create_collection_link", {"amount": "7", "currency": "USDT"}, "f" * 64)
        self.use_tool = ("belo_preview_pay_collection_link", {"transactionId": REFERENCE_ALIAS})
        quote = self.send(f"Pay this link «{link['uri']}»")
        self.assertTrue(quote.startswith("Cotización para revisar\n"))
        self.assertIn("Cobro · " + link["id"], quote)
        self.assertRegex(quote.splitlines()[-1], r"^http://127\.0\.0\.1:18080/belo/approve/[a-f0-9-]{36}$")
        round_trip = json.dumps(self.model_turns)
        self.assertIn(REFERENCE_ALIAS, round_trip)
        self.assertNotIn(link["id"], round_trip)
        self.assertNotIn(link["uri"], round_trip)
        self.assertEqual(self.sol.call("belo_list_collection_links", {})["data"][0]["status"], "awaiting_approval")

    def test_malformed_custom_and_model_fabricated_links_are_never_delivered(self):
        fixture = "belo-staging://collect/2b1e9f83-0fd2-4fb7-9a03-6821800638e9"
        for text in (fixture + "/elsewhere", fixture + "?q=x", fixture + " " + fixture, "https://example.com/?link=" + fixture):
            with self.subTest(text=text):
                self.assertEqual(prepare_message(text, allow_belo_reference=True, allow_staging_collection=True), (None, None))
        self.assertEqual(prepare_message(fixture, allow_belo_reference=True), (None, None))
        self.assertEqual(prepare_message(fixture, allow_staging_collection=True), (None, None))
        self.model_reply = "Cobro listo.\n" + fixture
        self.assertNotIn(fixture, self.send("¿Qué puedo hacer aquí?"))
        fake = Mock()
        self.chat.agent = fake
        for port in ("8080", "18081"):
            fake.respond.return_value = "http://127.0.0.1:" + port + "/belo/approve/" + fixture.rsplit("/", 1)[1]
            self.assertNotIn(fake.respond.return_value, self.send("Ver cotización"))
        with patch.dict("os.environ", {"BANK_ENVIRONMENT": "production"}):
            fake.respond.return_value = "http://127.0.0.1:8080/belo/approve/" + fixture.rsplit("/", 1)[1]
            self.assertEqual(self.send("Ver cotización"), fake.respond.return_value)
            fake.respond.return_value = fixture
            self.assertNotIn(fixture, self.send("Ver cobro"))
