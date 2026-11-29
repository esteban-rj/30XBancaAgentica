import hashlib
import hmac
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from banking import belo_broker, hermes_mcp
from banking.income import HISTORY, VAULTS, income_page, income_share
from gateway import income
from gateway.belocito_memory import FinancialMemory, allowed_memory_writes


BINDING = "b" * 64
PROFILE = "a" * 64
IDENTIFIER = "a3d4e7e0-2624-47b6-bcdc-733f61227abc"
START = "2026-11-20T10:00:00+00:00"
CREATED = "2026-11-20T11:12:00Z"
END = "2026-11-20T12:00:00+00:00"
ROW = {"id": IDENTIFIER, "createdAt": CREATED, "type": "deposit", "status": "success", "currency": "ARGt",
       "amount": "123456.7812", "receipt": {"counterparty": {"name": "Synthetic Private Person"}}}
REQUEST = {"op": "income_page", "page": 1, "from": START, "to": END}
TOKEN = hashlib.sha256(IDENTIFIER.encode()).hexdigest()


class DepositProjectionTests(unittest.TestCase):
    def test_confirmed_share_uses_linked_grant_to_project_only_matching_vault_names(self):
        schema = {"type": "object", "properties": {}}
        catalog = {name: {"inputSchema": schema, "annotations": {"readOnlyHint": True, "destructiveHint": False}}
                   for name in ("belo_get_balances", HISTORY, VAULTS)}
        event = hmac.digest(bytes.fromhex(PROFILE), bytes.fromhex(TOKEN), "sha256").hex()
        request = {**REQUEST, "op": "income_share", "scope": PROFILE, "event": event, "share": 10}
        vaults = [{"id": str(i), "details": {"name": name}, "currencyCode": unit, "balance": "841"}
                  for i, name, unit in ((1, "Viaje", "ARGt"), (2, "Fondo", "USD"), (3, "Casa", "ARGt"))]
        def payload(token, name, args, *, mode):
            self.assertEqual((token, mode), ("synthetic", "read"))
            if name == HISTORY:
                return {"data": [ROW], "pagination": {"currentPage": 1, "nextPage": None}}
            self.assertEqual((name, args), (VAULTS, {"currencyCode": "ARGt"}))
            return {"data": vaults}
        with patch("banking.belo.discover_specs", return_value=catalog), patch(
                "banking.belo.call_advertised", side_effect=payload) as provider:
            scoped = belo_broker.ExpandedBelo("synthetic", "account:read transactions:read vaults:read", time.monotonic() + 60)
            self.assertEqual(scoped.agent_request(request), {"amount": "12345.67812", "currency": "ARGt", "vaults": [
                {"id": "1", "name": "Viaje"}, {"id": "3", "name": "Casa"}]})
            without = belo_broker.ExpandedBelo("synthetic", "account:read transactions:read", time.monotonic() + 60)
            self.assertNotIn("vaults", without.agent_request(request))
            self.assertEqual(scoped.agent_request({**request, "event": "0" * 64}), {})
            self.assertEqual([item.args[1] for item in provider.call_args_list], [HISTORY, VAULTS, HISTORY, HISTORY])

    def test_minimal_projection_checks_period_direction_status_amount_and_reference(self):
        variants = [{"createdAt": START}, {"createdAt": "2026-11-20T12:10:00Z"}, {"createdAt": "n/a"},
                    {"type": "transfer"}, {"type": "withdrawal"}, {"type": "swap"}, {"status": "failed"},
                    {"status": "pending"}, {"status": "awaiting_approval"}, {"status": "unknown"},
                    {"currency": "<html>"}, {"amount": "0"}, {"amount": "-1"}, {"amount": "NaN"}, {"id": "x"}]
        data = [{**ROW, **variant} for variant in variants] + [ROW]
        with patch("banking.belo.call_advertised", return_value={
                "data": data, "pagination": {"currentPage": 1, "nextPage": 2}}) as provider:
            result = income_page("synthetic-token", REQUEST)
        self.assertEqual(result, {"deposits": [TOKEN], "next": 2})
        self.assertEqual(provider.call_args.args[1], HISTORY)
        self.assertEqual(provider.call_args.kwargs, {"mode": "read"})
        self.assertEqual(provider.call_args.args[2], {
            "type": "deposit", "page": 1, "limit": 50, "from": START.replace("+00:00", "Z"),
            "to": END.replace("+00:00", "Z")})

    def test_exact_share_uses_current_scoped_succeeded_deposit(self):
        event = hmac.digest(bytes.fromhex(PROFILE), bytes.fromhex(TOKEN), "sha256").hex()
        request = {**REQUEST, "op": "income_share", "scope": PROFILE, "event": event, "share": 1}
        amount = "123456789012345678901234567890123456.000000000000000001"
        payload = {"data": [{**ROW, "amount": amount}], "pagination": {"currentPage": 1, "nextPage": None}}
        with patch("banking.belo.call_advertised", return_value=payload):
            self.assertEqual(income_share("token", request), {
                "amount": "1234567890123456789012345678901234.56000000000000000001", "currency": "ARGt"})
            self.assertEqual(income_share("token", {**request, "scope": BINDING}), {})
            payload["data"][0]["status"] = "failed"
            self.assertEqual(income_share("token", request), {})


class IncomeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "financial.sqlite"
        self.enable = income.income_command("activa avisos de ingresos al 10%")
        self.disable = income.income_command("desactiva avisos de ingresos")

    def memory(self, turn=1, profile=PROFILE, **kwargs):
        return FinancialMemory(profile, f"{turn:064x}", path=self.path, **kwargs)

    def opt_in(self, turn=1, command=None, binding=BINDING, session=None):
        with patch.object(income, "broker", return_value={"available": True}), patch.object(income, "now", return_value=START):
            return income.income_preference(command or self.enable, self.memory(turn), binding, session=session)

    def test_exact_consent_and_missing_grant(self):
        for text in ("si activa avisos de ingresos", "no actives avisos de ingresos", "enable income alerts?",
                     "enable income alerts at 200%", "enable income alerts at 0%", "she said enable income alerts"):
            self.assertIsNone(income.income_command(text))
        self.assertEqual(income.income_command("Enable income alerts."), ("enable", "en", None))
        with patch.object(income, "broker", return_value={"available": False}) as call:
            self.assertIsNone(income.next_income_prompt(self.memory(), BINDING))
            income.income_preference(self.enable, self.memory(), "")
            call.assert_not_called()
            self.assertIn("historial", income.income_preference(self.enable, self.memory(), BINDING))
            self.assertIsNone(income.next_income_prompt(self.memory(2), BINDING))
            self.assertEqual(call.call_count, 1)

    def test_socket_restart_retry_consent_changes_and_erasure(self):
        schema = {"type": "object", "properties": {}}
        annotations = {"readOnlyHint": True, "destructiveHint": False}
        catalog = {name: {"inputSchema": schema, "annotations": annotations} for name in ("belo_get_balances", HISTORY)}
        with patch.multiple(hermes_mcp, GRANT_DIRECTORY=Path(self.temp.name) / "g",
                            APPROVAL_DIRECTORY=Path(self.temp.name) / "a"), patch(
                "banking.belo.discover_specs", return_value=catalog), patch(
                "banking.belo.call_advertised", return_value={"data": [ROW], "pagination": {
                    "currentPage": 1, "nextPage": None}}) as provider, belo_broker.expanded_broker(
                    BINDING, "synthetic-token", "account:read transactions:read", time.monotonic() + 15):
            with patch.object(income, "now", return_value=START):
                self.assertIn("10%", income.income_preference(self.enable, self.memory(), BINDING))
            with patch.object(income, "now", return_value=END):
                self.assertIsNone(income.next_income_prompt(self.memory(2, "c" * 64), BINDING))
                self.assertIsNone(income.next_income_prompt(self.memory(2), "d" * 64))
                self.assertIsNone(income.next_income_prompt(self.memory(2), BINDING, retry=True))
                provider.assert_not_called()
                first = income.next_income_prompt(self.memory(2), BINDING)
                self.assertIn("10%", first)
                self.assertEqual(income.next_income_prompt(self.memory(2), BINDING, retry=True), first)
                reply = income.income_followup("sí, el 20%", self.memory(20), BINDING)
                self.assertIn("24691.35624 ARGt", reply)
                self.assertIsNone(income.next_income_prompt(self.memory(3), BINDING))
                provider.assert_called()
                self.assertEqual({call.args[1] for call in provider.call_args_list}, {HISTORY})
            with closing(self.memory().connect()) as db:
                snapshot = repr(list(db.iterdump()))
                for secret in (BINDING, IDENTIFIER, TOKEN, ROW["amount"], "24691.35624", ROW["currency"], "Synthetic Private Person"):
                    self.assertNotIn(secret, snapshot)
            income.income_preference(self.disable, self.memory(4), BINDING)
            self.assertIsNone(income.next_income_prompt(self.memory(2), BINDING, retry=True))
            self.assertIn("Ya recibí", self.opt_in())
            self.assertIsNone(income.next_income_prompt(self.memory(5), BINDING))
            self.opt_in(turn=6)
            self.memory(7, allowed_writes=allowed_memory_writes("forget my memory")).call("forget_memory", {})
            self.assertIsNone(income.next_income_prompt(self.memory(8), BINDING))

    def test_concurrent_turns_and_opt_out_during_read(self):
        self.opt_in()
        barrier = threading.Barrier(2)
        def simultaneous(*_):
            barrier.wait(timeout=3)
            return {"deposits": [TOKEN], "next": None}

        with patch.object(income, "broker", side_effect=simultaneous), ThreadPoolExecutor(2) as workers:
            replies = list(workers.map(lambda turn: income.next_income_prompt(self.memory(turn), BINDING), (2, 3)))
        self.assertEqual(sum(bool(reply) for reply in replies), 1)

        def revoke(*_):
            income.income_preference(self.disable, self.memory(5), BINDING)
            return {"deposits": ["b" * 64], "next": None}

        with patch.object(income, "broker", side_effect=revoke):
            self.assertIsNone(income.next_income_prompt(self.memory(4), BINDING))

    def test_stable_pagination_and_pending_deposits_revisited(self):
        self.opt_in()
        results = [{"deposits": [], "next": 2}, {"deposits": [TOKEN], "next": None},
                   {"deposits": [TOKEN], "next": None}, {"deposits": ["e" * 64], "next": None}]
        with patch.object(income, "broker", side_effect=results) as provider:
            replies = [income.next_income_prompt(self.memory(turn), BINDING) for turn in range(2, 6)]
        self.assertEqual([bool(reply) for reply in replies], [False, True, False, True])
        queries = [call.args[1] for call in provider.call_args_list]
        self.assertEqual([q["page"] for q in queries], [1, 2, 2, 1])
        self.assertEqual(queries[0]["to"], queries[2]["to"])
        self.assertEqual({q["from"] for q in queries}, {START})

    def test_scoped_followup_handles_missing_amount_without_moving_money(self):
        session = "e" * 64
        self.opt_in(session=session)
        with patch.object(income, "broker", return_value={"deposits": [TOKEN], "next": None}) as provider:
            self.assertIsNone(income.next_income_prompt(self.memory(2), BINDING, session="f" * 64))
            provider.assert_not_called()
            notice = income.next_income_prompt(self.memory(2), BINDING, session=session)
            self.assertIn("10%", notice)
            self.assertIsNone(income.income_followup("sí", self.memory(3), BINDING, session="f" * 64))
            followup = income.income_followup("¡Sí!", self.memory(3), BINDING, session=session)
            self.assertIn("importe exacto", followup)
            self.assertIn("app de belo", followup)
            self.assertEqual(income.income_followup("¡Sí!", self.memory(3), BINDING, session=session, retry=True), followup)
            self.assertIsNone(income.income_followup("sí", self.memory(4), BINDING, session=session))
            self.assertEqual([item.args[1]["op"] for item in provider.call_args_list],
                             ["income_page", "income_share", "income_share"])
        self.opt_in(turn=5, session="f" * 64)
        self.assertIsNone(income.next_income_prompt(self.memory(2), BINDING, session=session, retry=True))
        with closing(self.memory().connect()) as db:
            for table in ("income_questions", "income_followups"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_followup_expires_or_yields_to_another_topic(self):
        self.opt_in()
        with patch.object(income, "broker", return_value={"deposits": [TOKEN], "next": None}):
            income.next_income_prompt(self.memory(2), BINDING)
        with patch.object(income.time, "time", return_value=time.time() + 1801):
            self.assertIsNone(income.income_followup("yes", self.memory(3), BINDING))
        self.assertIsNone(income.income_followup("saldo", self.memory(4), BINDING))
        self.assertIsNone(income.income_followup("yes", self.memory(5), BINDING))

    def test_background_ack_activates_percentage_question_and_suppresses_second_notice(self):
        self.opt_in(command=income.income_command("enable income alerts"))
        with patch.object(income, "broker", return_value={"deposits": [TOKEN, "e" * 64], "next": None}):
            self.assertIn("A deposit", income.next_income_prompt(self.memory(2), BINDING, background=True))
            self.assertIsNone(income.income_followup("yes", self.memory(3), BINDING))
            self.assertTrue(income.income_delivered(self.memory(2), BINDING, session=None))
            self.assertFalse(income.income_delivered(self.memory(2), BINDING, session=None))
            self.assertIn("percentage", income.income_followup("yes please", self.memory(4), BINDING))
            self.assertIsNone(income.next_income_prompt(self.memory(5), BINDING, background=True))
        with patch.object(income, "broker", return_value={"amount": "0.12", "currency": "USDT"}) as provider:
            self.assertIn("20% of that deposit is 0.12 USDT", income.income_followup("20%", self.memory(6), BINDING))
            self.assertEqual(provider.call_args.args[1]["op"], "income_share")
        with patch.object(income, "broker", return_value={"deposits": [TOKEN, "e" * 64], "next": None}):
            self.assertIn("A deposit", income.next_income_prompt(self.memory(7), BINDING, background=True))

    def test_freeform_classifier_sees_only_the_reply_and_clarification_keeps_the_question_open(self):
        self.opt_in()
        classify = Mock(side_effect=["clarify", "accept"])
        with patch.object(income, "broker", return_value={"deposits": [TOKEN], "next": None}):
            income.next_income_prompt(self.memory(2), BINDING)
        question = income.income_followup("¿Cómo sería?", self.memory(3), BINDING, classify=classify)
        self.assertIn("porcentaje", question)
        with patch.object(income, "broker", return_value={"amount": "12.34", "currency": "USDT"}):
            reply = income.income_followup("Sí, está bien", self.memory(4), BINDING, classify=classify)
            self.assertIn("10% de ese depósito equivale a 12.34 USDT", reply)
            self.assertEqual(income.income_followup("Sí, está bien", self.memory(4), BINDING,
                                                   retry=True, classify=classify), reply)
            self.assertIsNone(income.income_followup("No", self.memory(4), BINDING, retry=True, classify=classify))
        self.assertEqual([item.args for item in classify.call_args_list], [("¿Cómo sería?",), ("Sí, está bien",)])

    def test_changed_vaults_require_new_selection_and_replay_remains_read_only(self):
        self.opt_in()
        with patch.object(income, "broker", return_value={"deposits": [TOKEN], "next": None}):
            income.next_income_prompt(self.memory(2), BINDING)
        vaults = [{"id": "123", "name": "Viaje"}, {"id": "456", "name": "Respaldo"}]
        share = {"amount": "50", "currency": "USD", "vaults": vaults}
        with patch.object(income, "broker", return_value=share) as provider:
            self.assertIn("2. Respaldo", income.income_followup("sí", self.memory(3), BINDING))
            self.assertIsNone(income.next_income_prompt(self.memory(4), BINDING, background=True))
            self.assertIsNone(income.income_followup("2", self.memory(5), "e" * 64))
            vaults[1] = {"id": "765", "name": "Gastos"}
            self.assertIn("¿En qué alcancía", income.income_followup("2", self.memory(6), BINDING))
            chosen = income.income_followup("2", self.memory(7), BINDING)
            self.assertIn("abre «Gastos»", chosen)
            self.assertEqual(income.income_followup("2", self.memory(7), BINDING, retry=True), chosen)
            self.assertIsNone(income.income_followup("1", self.memory(7), BINDING, retry=True))
            self.assertIsNone(income.income_followup("1", self.memory(8), BINDING))
            self.assertEqual({item.args[1]["op"] for item in provider.call_args_list}, {"income_share"})
        with closing(self.memory().connect()) as db:
            snapshot = repr(list(db.iterdump()))
            for name in ("Viaje", "Respaldo", "Gastos", "USD"):
                self.assertNotIn(name, snapshot)

    def test_single_empty_and_unavailable_vault_catalogs_offer_app_guidance(self):
        share = {"amount": "7.5", "currency": "USD"}
        for options, expected in (({}, "Choose a savings vault"), ({"vaults": []}, "create a USD"),
                                  ({"vaults": [{"id": "1", "name": "Travel"}]}, "open «Travel»")):
            reply, decision = income.share_guidance({**share, **options}, "10", "en", PROFILE, "yes", None)
            self.assertIn(expected, reply)
            self.assertIn("7.5 USD", reply)
            self.assertEqual(decision, "10")


if __name__ == "__main__":
    unittest.main()
