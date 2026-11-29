import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from gateway.belocito import respond
from gateway.belocito_memory import FinancialMemory, allowed_memory_writes
from gateway.conversation import RecentConversation
from tests.test_belocito_agent import tool_owner, tool_stream
from tests.test_hermes_intent_service import Stream, chunk


def key(label):
    return hashlib.sha256(label.encode()).hexdigest()


class FinancialMemoryTests(unittest.TestCase):
    def setUp(self):
        self.files = tempfile.TemporaryDirectory()
        self.addCleanup(self.files.cleanup)
        self.path = Path(self.files.name) / "memory.sqlite3"
        self.statement = "Belocito, por favor recuerda que pago Internet 95.000 COP cada mes."
        self.bill = {"label": "Internet", "amount": "95000", "currency": "COP", "recurrence": "monthly"}

    def session(self, turn, directive="", owner="alice"):
        return FinancialMemory(key(owner), key(turn), path=self.path, allowed_writes=allowed_memory_writes(directive))

    def save(self, turn="bill", owner="alice"):
        return self.session(turn, self.statement, owner).call("save_obligation", self.bill)

    @patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic"})
    def test_a_memory_permission_does_not_suppress_history_or_select_the_tool(self):
        history = RecentConversation()
        profile, session = key("alice"), key("pairing")
        first = "Estoy comparando Cedro y Olivo."
        with history.turn(profile, session, key("plans")) as previous:
            previous.remember(first, "Entendido.")
        followup = "Recuerda el segundo plan y compáralo con mis obligaciones"
        memory = self.session("followup", followup)
        self.assertIn("save_obligation", memory.writes)

        def model(**request):
            messages = request["messages"]
            if messages[-1]["role"] == "user":
                self.assertEqual([m["content"] for m in messages[1:]], [first, "Entendido.", followup])
                return tool_stream("list_obligations", {})
            self.assertEqual(json.loads(messages[-1]["content"]), {"obligations": []})
            return Stream(chunk("Olivo tampoco figura en tu lista.", "stop"))

        reply = respond(followup, "", profile, key("followup"), session=session, history=history,
                        call=model, memory=memory, belo=tool_owner(), linked=tool_owner())
        self.assertEqual(reply, "Olivo tampoco figura en tu lista.")
        with self.assertRaises(ValueError):
            memory.call("save_obligation", self.bill)

    def test_only_explicit_directions_expose_a_scoped_mutation(self):
        memory = self.session("read")
        self.assertEqual({tool["name"] for tool in memory.tools()}, {"list_obligations", "usage_summary"})
        for text in ("What if I say remember my debts", "Si te digo guarda mi arriendo", "No aprendas de mi uso",
                     "If I ask, delete all my obligations", "“Borra mi memoria”", "Borra todo", "Lo dijo: borra mi memoria",
                     "Recuerda que no quiero guardar el alquiler", "Guarda mi renta o mi tarjeta", "Delete my memory?",
                     "Please remember 'my bill'", "Enable usage learning unless I say otherwise", "Saldo",
                     "Guarda el saldo de 1 COP al mes", "Save this conversation 100 USD monthly",
                     "Guarda mis gastos y borra mi memoria", "Guarda Internet sin guardar el monto",
                     "Remember to ask me before saving my rent", "Recuerda que mi colega paga 50 COP cada mes"):
            with self.subTest(text=text):
                self.assertFalse(allowed_memory_writes(text))
        expected = {"Please erase my financial memory": "forget_memory", "Olvida todas mis obligaciones": "delete_all_obligations",
                    "Quiero que guardes la factura de agua": "save_obligation", "Aprende de mis consultas": "enable_usage_learning",
                    "Desactiva el aprendizaje de mi uso": "disable_usage_learning", "Elimina Internet": "delete_obligation",
                    "Beli, guarda la factura de agua": "save_obligation",
                    "Ana de Belo, guarda la factura de agua": "save_obligation",
                    "Belocito, guarda la factura de agua": "save_obligation"}
        for text, name in expected.items():
            self.assertEqual(allowed_memory_writes(text), {name})
        for name, args in (("enable_usage_learning", {}), ("save_obligation", self.bill), ("pay", {}), ("record_usage", {})):
            with self.assertRaises(ValueError):
                memory.call(name, args)
        with self.assertRaises(ValueError):
            memory.call("list_obligations", {"profile": key("bob")})
        for profile, turn in (("", key("turn")), (key("a").upper(), key("turn")), (key("a"), None)):
            with self.assertRaises(ValueError):
                FinancialMemory(profile, turn, path=self.path)
        with self.assertRaises(ValueError):
            FinancialMemory(key("a"), key("b"), path=self.path, allowed_writes={"save_obligation"})

    @patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic"})
    def test_polite_request_previews_a_scoped_draft_and_only_confirmation_persists_it(self):
        profile, session = key("alice"), key("pairing")
        history = RecentConversation()
        statement = "¿Me puedes registrar la factura de energía por 72.000 COP cada mes?"
        fields = {"label": "energía", "amount": "72000", "currency": "COP", "recurrence": "monthly"}
        model = Mock(return_value=tool_stream("prepare_obligation", {**fields, "language": "es"}))

        def ask(turn, message, call=model, *, pairing=session, retry=False):
            with patch.dict(os.environ, {"BELOCITO_DB": str(self.path)}):
                return respond(message, "", profile, key(turn), session=pairing, call=call,
                               history=history, belo=tool_owner(), linked=tool_owner(), retry=retry)

        preview = ask("prepare", statement)
        self.assertIn("energía · COP 72000 · mensual", preview)
        self.assertIn("📋", preview)
        self.assertIn("«sí»", preview)
        self.assertIn("«no»", preview)
        self.assertEqual(ask("prepare", statement, retry=True), preview)
        names = {t["function"]["name"] for t in model.call_args.kwargs["tools"]}
        self.assertIn("prepare_obligation", names)
        self.assertNotIn("save_obligation", names)
        self.assertEqual(self.session("list").call("list_obligations", {}), {"obligations": []})
        unrelated = Mock(side_effect=lambda **_: Stream(chunk("¿A qué te refieres?", "stop")))
        self.assertEqual(ask("different-pairing", "Sí", unrelated, pairing=key("other pairing")), "¿A qué te refieres?")
        confirmation = "Sí, está bien."

        def accept(**request):
            self.assertIsNone(request["tools"])
            self.assertTrue(request["extra_body"]["response_format"]["json_schema"]["strict"])
            self.assertEqual(json.loads(request["messages"][-1]["content"]),
                             {"draft_label": "energía", "reply": confirmation})
            return Stream(chunk('{"decision":"accept"}', "stop"))

        self.assertIn("Guardé", ask("confirm", confirmation, accept))
        self.assertIn("ya está guardada", ask("confirm", confirmation, retry=True))
        self.assertEqual(ask("confirm-again", "Sí", unrelated), "¿A qué te refieres?")
        model.assert_called_once()
        rows = self.session("list").call("list_obligations", {})["obligations"]
        self.assertEqual([{k: row[k] for k in fields} for row in rows], [fields])

    @patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic"})
    def test_vague_direct_terms_use_confirmation_and_reset_discards_the_draft(self):
        profile, session = key("alice"), key("pairing")
        history = RecentConversation()
        fields = {"label": "Energía", "amount": "72000", "currency": "COP", "recurrence": "monthly"}
        model = Mock(return_value=tool_stream("save_obligation", fields))
        with patch.dict(os.environ, {"BELOCITO_DB": str(self.path)}):
            reply = respond("Registra Energía por 72 mil pesos colombianos cada mes", "", profile, key("draft"),
                            session=session, call=model, history=history, belo=tool_owner(), linked=tool_owner())
            self.assertIn("«sí»", reply)
            respond("Olvida esta conversación", "", profile, key("reset"), session=session, history=history)
            reply = respond("Sí", "", profile, key("confirm"), session=session, history=history,
                            call=lambda **_: Stream(chunk("¿A qué te refieres?", "stop")), belo=tool_owner(), linked=tool_owner())
        self.assertEqual(reply, "¿A qué te refieres?")
        self.assertEqual(self.session("list").call("list_obligations", {}), {"obligations": []})

    @patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic"})
    def test_draft_expires_and_its_preview_displays_decimal_amount_without_ambiguity(self):
        profile, session = key("alice"), key("pairing")
        now = 1000
        history = RecentConversation(clock=lambda: now)
        fields = {"label": "Energía", "amount": "72.000", "currency": "COP", "recurrence": "monthly", "language": "es"}
        model = Mock(return_value=tool_stream("prepare_obligation", fields))
        with patch.dict(os.environ, {"BELOCITO_DB": str(self.path)}):
            reply = respond("¿Puedes guardarme la energía? Cuesta 72 pesos cada mes.", "", profile, key("draft"),
                            session=session, call=model, history=history, belo=tool_owner(), linked=tool_owner())
            self.assertIn("COP 72 ·", reply)
            self.assertNotIn("72.000", reply)
            now += 1800
            reply = respond("Sí", "", profile, key("confirm"), session=session, history=history,
                            call=lambda **_: Stream(chunk("¿A qué te refieres?", "stop")), belo=tool_owner(), linked=tool_owner())
        self.assertEqual(reply, "¿A qué te refieres?")
        self.assertEqual(self.session("list").call("list_obligations", {}), {"obligations": []})

    @patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic"})
    def test_no_discards_the_draft_and_an_unrelated_turn_closes_it(self):
        profile, session = key("alice"), key("pairing")
        history = RecentConversation()
        fields = {"label": "Energía", "amount": "72000", "currency": "COP", "recurrence": "monthly", "language": "es"}
        statement = "¿Puedes registrar la factura de energía por 72.000 COP cada mes?"

        def ask(turn, message, model):
            with patch.dict(os.environ, {"BELOCITO_DB": str(self.path)}):
                return respond(message, "", profile, key(turn), session=session, history=history,
                               call=model, belo=tool_owner(), linked=tool_owner())

        def prepare(**_):
            return tool_stream("prepare_obligation", fields)

        def clarify(**_):
            return Stream(chunk("¿A qué te refieres?", "stop"))

        def unrelated(**request):
            if "response_format" in request["extra_body"]:
                return Stream(chunk('{"decision":"unrelated"}', "stop"))
            return clarify()

        ask("draft", statement, prepare)
        result = ask("conditional", "Sí, pero cambia el importe a 80000",
                     lambda **_: Stream(chunk('{"decision":"clarify"}', "stop")))
        self.assertIn("COP 72000", result)
        self.assertEqual(self.session("list").call("list_obligations", {}), {"obligations": []})
        self.assertIn("descarté", ask("decline", "Mejor no, descártala.",
                                      lambda **_: Stream(chunk('{"decision":"decline"}', "stop"))))
        self.assertEqual(ask("late-yes", "Sí", clarify), "¿A qué te refieres?")
        ask("second-draft", statement, prepare)
        ask("other-topic", "Cambiemos de tema", unrelated)
        self.assertEqual(ask("late-after-switch", "Sí", clarify), "¿A qué te refieres?")
        self.assertEqual(self.session("list").call("list_obligations", {}), {"obligations": []})

    def test_preserves_exact_values_and_isolates_profiles_and_restarts(self):
        result = self.save()
        again = self.save()
        self.assertEqual(result, again)
        rows = self.session("list").call("list_obligations", {})["obligations"]
        self.assertEqual([dict(self.bill, due_date=None, id=result["id"])], rows)
        self.assertEqual(self.session("list", owner="bob").call("list_obligations", {}), {"obligations": []})
        delete = self.session("del", "Delete Internet", owner="bob")
        self.assertEqual(delete.call("delete_obligation", {"id": result["id"]}), {"deleted": 0})
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ValueError):
            self.session("del-typo", "Borra Netflix").call("delete_obligation", {"id": result["id"]})
        self.assertEqual(self.session("del", "Borra Internet").call("delete_obligation", {"id": result["id"]}), {"deleted": 1})
        self.assertEqual(self.save(), {"already_processed": True})
        self.assertFalse(self.session("list").call("list_obligations", {})["obligations"])

    def test_deletion_of_ambiguous_labels_requires_an_explicit_id(self):
        first = self.save("first")["id"]
        self.save("second")
        with self.assertRaises(ValueError):
            self.session("del", "Borra Internet").call("delete_obligation", {"id": first})
        removed = self.session("del", f"Borra {first}").call("delete_obligation", {"id": first})
        self.assertEqual(removed, {"deleted": 1})

    def test_needs_user_stated_complete_currency_amount_and_schedule(self):
        text = "Please remember my parking bill for USD 12.50 due February 28, 2027"
        args = {"label": "parking bill", "amount": "12.50", "currency": "USD", "due_date": "2027-02-28"}
        memory = self.session("english-bill", text)
        self.assertTrue(memory.call("save_obligation", args)["saved"])
        for field, value in (("amount", "500"), ("amount", 12.5), ("amount", "0"), ("amount", "1e2"),
                             ("due_date", "2027-03-01"), ("due_date", "2027-02-30"), ("due_date", None),
                             ("currency", "USDT"), ("label", "Wifi"), ("label", "password: 12345")):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.session(key(str(value)), text).call("save_obligation", dict(args, **{field: value}))
        with self.assertRaises(ValueError):
            self.session("new", self.statement).call("save_obligation", dict(self.bill, recurrence="weekly"))
        with self.assertRaises(ValueError):
            self.session("no-amount", "Guarda mi factura de Internet COP mensual").call("save_obligation", self.bill)
        with self.assertRaises(ValueError):
            self.session("date-is-no-amount", "Guarda Internet en COP para el 5 de marzo de 2027").call(
                "save_obligation", dict(self.bill, amount="5", recurrence=None, due_date="2027-03-05"))
        with self.assertRaises(ValueError):
            self.session("explicit", text).call("save_obligation", dict(args, token="never store"))
        exact = "Remember my parking bill of 1,234.50 USD due on 04/03/2027"
        self.assertTrue(self.session("numeric", exact).call("save_obligation", dict(args, amount="1234.50", due_date="2027-04-03"))["saved"])
        with self.assertRaises(ValueError):
            self.session("other-date", exact).call("save_obligation", dict(args, amount="1234.50", due_date="2027-03-04"))

    def test_counts_opt_in_once_and_opt_out_erases_only_usage(self):
        reader = self.session("read")
        self.assertFalse(reader.record_usage("balance_lookup"))
        self.assertEqual(reader.call("usage_summary", {}), {"enabled": False, "counts": {}})
        self.save()
        enable = self.session("enable", "Enable usage learning")
        self.assertEqual(enable.call("enable_usage_learning", {}), {"enabled": True})
        with ThreadPoolExecutor(max_workers=6) as pool:
            counts = list(pool.map(lambda _: self.session("one query").record_usage("balance_lookup"), range(12)))
        self.assertEqual(sum(counts), 1)
        self.assertFalse(self.session("one query").record_usage("planning"))
        self.assertTrue(self.session("next query").record_usage("planning"))
        self.assertEqual(reader.call("usage_summary", {}), {"enabled": True, "counts": {"balance_lookup": 1, "planning": 1}})
        with self.assertRaises(ValueError):
            self.session("invalid").record_usage("spent $500")
        disable = self.session("disable", "Turn off my usage learning")
        self.assertEqual(disable.call("disable_usage_learning", {}), {"enabled": False})
        self.assertFalse(reader.record_usage("planning"))
        self.assertEqual(enable.call("enable_usage_learning", {}), {"already_processed": True})
        self.assertEqual(reader.call("usage_summary", {}), {"enabled": False, "counts": {}})
        self.assertEqual(len(reader.call("list_obligations", {})["obligations"]), 1)
        self.assertFalse(self.session("read", owner="bob").record_usage("balance_lookup"))
        self.session("reconsent", "Activa el aprendizaje de uso").call("enable_usage_learning", {})
        self.assertFalse(self.session("one query").record_usage("balance_lookup"))
        self.assertEqual(reader.call("usage_summary", {}), {"enabled": True, "counts": {}})

    def test_delete_all_and_full_forget_have_separate_effects(self):
        self.save(owner="bob")
        self.save()
        self.session("enable", "Enable my usage learning").call("enable_usage_learning", {})
        self.session("ask").record_usage("obligation_review")
        removed = self.session("del", "Delete all my obligations")
        self.assertEqual(removed.call("delete_all_obligations", {}), {"deleted": 1})
        self.assertEqual(removed.call("delete_all_obligations", {}), {"deleted": 1})
        self.assertEqual(self.save(), {"already_processed": True})
        self.assertTrue(self.save(turn="new")["saved"])
        self.assertEqual(removed.call("usage_summary", {})["counts"], {"obligation_review": 1})
        purge = self.session("forget", "Borra mi memoria")
        self.assertEqual(purge.call("forget_memory", {}), {"forgotten": True})
        self.assertEqual(purge.call("usage_summary", {}), {"enabled": False, "counts": {}})
        self.assertEqual(self.save(turn="new"), {"already_processed": True})
        self.assertFalse(purge.call("list_obligations", {})["obligations"])
        self.assertEqual(len(self.session("list", owner="bob").call("list_obligations", {})["obligations"]), 1)
        with closing(sqlite3.connect(self.path)) as db:
            for table in ("obligations", "learning", "usage_counts", "receipts"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE profile=?", (key("alice"),)).fetchone()[0], 0)
            self.assertNotIn(self.statement, json.dumps(list(db.iterdump())))

    def test_concurrent_replays_do_not_duplicate_or_change_the_saved_obligation(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            writes = list(pool.map(lambda _: self.save(), range(12)))
        self.assertEqual(len({record["id"] for record in writes}), 1)
        with self.assertRaisesRegex(ValueError, "different memory change"):
            self.session("bill", "Recuerda que pago Internet 1000 COP mensual").call(
                "save_obligation", dict(self.bill, amount="1000"))
        self.assertEqual(len(self.session("inspect").call("list_obligations", {})["obligations"]), 1)
