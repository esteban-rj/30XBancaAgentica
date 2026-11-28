import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from banking.ledger import Ledger, MAX_INTEGER


class LedgerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "bank.sqlite"
        self.now = 100
        self.bank = self.connect(self.path)

    def connect(self, path, **options):
        ledger = Ledger(path, clock=lambda: self.now, **options)
        self.addCleanup(ledger.close)
        return ledger

    def test_it01_approval_consumes_one_reservation_and_issues_durable_receipt(self):
        op = self.bank.propose("internet", "Internet", 95000)
        state = self.bank.state()
        self.assertEqual((op["status"], op["remaining_budget"]), ("pending", 25000))
        self.assertEqual((state["balance"], state["reserved"], state["receipts"]), (300000, 95000, []))
        settled = self.bank.decide(op["id"], "approve")
        self.assertEqual(settled["receipt"]["operation_id"], op["id"])
        self.assertEqual((settled["receipt"]["payee"], settled["receipt"]["currency"],
                          settled["receipt"]["amount"], settled["receipt"]["fee"]), ("Internet", "COP", 95000, 0))
        again = self.connect(self.path)
        self.assertEqual(again.get(op["id"]), settled)
        state = again.state()
        self.assertEqual((state["balance"], state["available_budget"], state["reserved"]), (205000, 25000, 0))
        self.assertEqual((state["spent"], state["receipts"]), (175000, [settled["receipt"]]))

    def test_it02_distinguishes_budget_shortfall_from_insufficient_funds(self):
        op = self.bank.propose("internet", "Internet", 95000)
        self.bank.decide(op["id"], "approve")
        blocked = self.bank.propose("water", "Water", 40000)
        self.assertEqual((blocked["status"], blocked["shortfall"]), ("blocked", 15000))
        self.assertIn("15,000", blocked["reason"])
        self.assertEqual(blocked["details"]["funds_shortfall"], 0)
        self.assertEqual(self.bank.decide(blocked["id"], "approve")["status"], "blocked")
        state = self.bank.state()
        self.assertEqual((state["balance"], state["reserved"], len(state["receipts"])), (205000, 0, 1))
        empty = self.connect(self.path.with_name("empty"), initial_balance=0)
        poor = empty.propose("bill", "Internet", 95000)
        self.assertEqual((poor["details"]["funds_shortfall"], poor["details"]["budget_shortfall"]), (95000, 0))

    def test_it03_concurrent_proposals_and_replayed_approvals_share_one_debit(self):
        connections = [self.bank, self.connect(self.path)]
        barrier = threading.Barrier(2)

        def propose(index):
            barrier.wait(timeout=5)
            return connections[index].propose(str(index), "Internet", 95000)

        def approve(index):
            barrier.wait(timeout=5)
            return connections[index].decide(winner["id"], "approve")

        with ThreadPoolExecutor(max_workers=2) as pool:
            proposals = list(pool.map(propose, range(2)))
            self.assertCountEqual([op["status"] for op in proposals], ["pending", "blocked"])
            winner = next(op for op in proposals if op["status"] == "pending")
            self.assertEqual(self.bank.propose(winner["request_id"], "Internet", 95000), winner)
            self.assertEqual(self.bank.state()["reserved"], 95000)
            approvals = list(pool.map(approve, range(2)))
        self.assertEqual(approvals[0], approvals[1])
        self.assertEqual(self.bank.propose(winner["request_id"], "Internet", 95000), approvals[0])
        with self.assertRaises(ValueError):
            self.bank.propose(winner["request_id"], "Water", 95000)
        self.assertEqual(len(self.bank.state()["receipts"]), 1)

    def test_it04_reject_expire_and_reconcile_original_provider_outcome(self):
        first = self.bank.propose("a", "Internet", 95000)
        self.assertEqual(self.bank.decide(first["id"], "reject")["status"], "rejected")
        self.assertEqual(self.bank.state()["reserved"], 0)
        second = self.bank.propose("b", "Water", 95000)
        self.now = second["expires_at"]
        self.assertEqual(self.bank.decide(second["id"], "approve")["status"], "expired")
        self.assertEqual(self.bank.state()["reserved"], 0)
        third = self.bank.propose("c", "Power", 95000)
        self.assertEqual(self.bank.simulate_lost_response(third["id"])["status"], "unknown")
        self.now += 10000
        self.assertEqual(self.bank.decide(third["id"], "reject")["status"], "unknown")
        self.assertEqual(self.bank.state()["reserved"], 95000)
        self.assertEqual(self.bank.propose("d", "Power", 95000)["status"], "blocked")
        reopened = self.connect(self.path)
        final = reopened.reconcile(third["id"])
        self.assertEqual((final["status"], final["receipt"]["balance"]), ("approved", 205000))
        self.assertEqual(reopened.reconcile(third["id"]), final)
        self.assertEqual((len(reopened.state()["receipts"]), reopened.state()["reserved"]), (1, 0))
        fourth = reopened.propose("e", "Phone", 1000)
        reopened.simulate_lost_response(fourth["id"], outcome="rejected")
        self.assertEqual(reopened.reconcile(fourth["id"])["status"], "rejected")
        self.assertEqual(reopened.state()["balance"], 205000)

    def test_it07_duplicate_income_has_one_credit_and_one_savings_proposal(self):
        for funding in [False, True]:
            with self.subTest(funding=funding):
                bank = self.connect(self.path.with_name(f"savings-{funding}"))
                request = ("wage", 100000, 10, "Rainy day", funding)
                op = bank.savings_income(*request)
                self.assertEqual(bank.savings_income(*request), op)
                with self.assertRaises(ValueError):
                    bank.savings_income("wage", 200000, 10, "Rainy day", funding)
                state = bank.state()
                self.assertEqual((state["balance"], state["pots"], len(state["operations"])), (400000, {}, 1))
                self.assertEqual(op["amount"], 10000)
                final = bank.decide(op["id"], "approve")
                state = bank.state()
                if funding:
                    self.assertEqual((final["status"], state["pots"], state["balance"]),
                                     ("approved", {"Rainy day": 10000}, 390000))
                else:
                    self.assertEqual((final["status"], state["pots"], state["balance"]), ("preview", {}, 400000))
                self.assertEqual(state["available_budget"], 120000)

    def test_it08_matched_invoice_reserves_tax_and_rejected_exchange_moves_nothing(self):
        review = self.bank.allocate_income("wrong", "i-42", 900, 20, invoice_amount=1000)
        self.assertEqual((review["status"], self.bank.state()["usd_balance"]), ("review", 0))
        allocation = self.bank.allocate_income("usd", "i-42", 1000, 20)
        self.assertEqual(self.bank.allocate_income("usd", "i-42", 1000, 20), allocation)
        self.assertEqual(allocation["details"], {"tax": 200, "spendable": 800})
        self.assertEqual(self.bank.allocate_income("duplicate", "i-42", 1000, 20)["status"], "review")
        too_large = self.bank.propose_exchange("huge", 801)
        self.assertEqual((too_large["status"], too_large["shortfall"]), ("blocked", 1))
        quote = self.bank.propose_exchange("fx", 25)
        self.assertEqual(self.bank.state()["usd_spendable"], 775)
        self.bank.decide(quote["id"], "reject")
        state = self.bank.state()
        self.assertEqual((state["usd_balance"], state["tax_reserve"], state["usd_spendable"]), (1000, 200, 800))
        self.assertEqual((state["receipts"], state["balance"]), ([], 300000))

    def test_it09_recurring_charge_reviews_require_approval_for_freeze(self):
        for enabled in [False, True]:
            with self.subTest(enabled=enabled):
                bank = self.connect(self.path.with_name(f"charge-{enabled}"))
                review = bank.review_charge("monthly", "Streaming", 30000, 45000, enabled)
                self.assertEqual(review["details"]["difference"], 15000)
                self.assertEqual(bank.state()["card_state"], "active")
                self.assertEqual(review["status"], "pending" if enabled else "review")
                final = bank.decide(review["id"], "approve")
                self.assertEqual(final["status"], "approved" if enabled else "review")
                state = bank.state()
                self.assertEqual(state["card_state"], "frozen" if enabled else "active")
                self.assertEqual((state["balance"], state["available_budget"]), (300000, 120000))

    def test_it11_separate_exchange_and_supplier_approvals_reconcile_invoice(self):
        bank = self.connect(self.path.with_name("usd"), initial_balance=0)
        bank.allocate_income("income", "client", 1000, 20)
        fx = bank.propose_exchange("fx", 25)
        self.assertEqual(fx["details"], {"rate": 4000, "cop_credit": 100000})
        early = bank.propose("early", "Supplier", 100000, invoice_id="s1")
        self.assertEqual(early["status"], "blocked")
        bank.decide(fx["id"], "approve")
        expense = bank.propose("bill", "Supplier", 100000, invoice_id="s1")
        self.assertEqual(bank.state()["balance"], 100000)
        self.assertEqual(bank.propose("another", "Supplier", 100000, invoice_id="s1")["status"], "blocked")
        bank.decide(expense["id"], "approve")
        state = bank.state()
        self.assertEqual((state["balance"], state["usd_balance"], state["tax_reserve"]), (0, 975, 200))
        self.assertEqual(len(state["receipts"]), 2)
        self.assertIn({"id": "s1", "direction": "outgoing", "operation_id": expense["id"]}, state["invoices"])

    def test_invalid_inputs_do_not_create_reservations(self):
        for bad in (True, False, None, -5, 0, 0.5, "95000", MAX_INTEGER + 1):
            with self.subTest(amount=bad), self.assertRaises(ValueError):
                self.bank.propose("bad", "Internet", bad)
        for request, payee, currency in [("", "Internet", "COP"), ("id", " ", "COP"), ("id", "Internet", "")]:
            with self.assertRaises(ValueError):
                self.bank.propose(request, payee, 1, currency)
        self.assertEqual(self.bank.state()["operations"], [])
        self.assertEqual(self.bank.propose("usd", "Internet", 25, "USD")["status"], "blocked")
        with self.assertRaises(ValueError):
            self.bank.propose("usd", "Internet", 25, "COP")
        with self.assertRaises(KeyError):
            self.bank.get("absent")
        self.assertEqual(self.bank.state()["reserved"], 0)

    def test_budget_changes_respect_settled_and_reserved_amounts(self):
        op = self.bank.propose("a", "Internet", 95000)
        with self.assertRaises(ValueError):
            self.bank.set_budget(100000)
        self.assertEqual(self.bank.set_budget(225000)["available_budget"], 50000)
        self.bank.decide(op["id"], "reject")
        self.assertEqual(self.bank.set_budget(100000)["available_budget"], 20000)


if __name__ == "__main__":
    unittest.main()
