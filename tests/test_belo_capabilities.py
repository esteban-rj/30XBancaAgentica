import unittest
from datetime import datetime, timedelta, timezone

from banking.belo_capabilities import CAPABILITIES, PREVIEWS, arguments_for, descriptor, preview_details, render_read


TRANSACTION = "A3D4E7E0-2624-47B6-BCDC-733F61227ABC"
EXPIRY = (datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat()
TARGET = "demo-owner"
CONTACT = "fedcba987654321012345678"


class CapabilityTests(unittest.TestCase):
    def test_catalog_contains_only_vetted_reads_and_previews(self):
        self.assertEqual(len(CAPABILITIES), 13)
        self.assertEqual(len(PREVIEWS), 3)
        self.assertEqual(CAPABILITIES["belo_list_transactions"], "transactions:read")
        self.assertEqual(CAPABILITIES["belo_preview_pix_payout"], "pix:write")
        for unsafe in ("belo_confirm_transfer", "belo_confirm_swap", "belo_confirm_pix_payout",
                       "belo_accept_pix_payout_terms"):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                descriptor(unsafe)
        schema = descriptor("belo_preview_transfer")["inputSchema"]
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["required"]), {"address", "addressType", "quoteAmount", "currency"})
        schema["properties"]["address"]["type"] = None
        self.assertEqual(descriptor("belo_preview_transfer")["inputSchema"]["properties"]["address"]["type"], "string")

    def test_arguments_normalize_time_and_ids_and_reject_wrong_shapes(self):
        args = arguments_for("belo_list_transactions", {"page": 1, "limit": 80, "from": "2026-11-28T17:00:00-05:00"})
        self.assertEqual(args, {"page": 1, "limit": 80, "from": "2026-11-28T22:00:00Z"})
        self.assertEqual(arguments_for("belo_get_transaction", {"transactionId": TRANSACTION}),
                         {"transactionId": TRANSACTION.lower()})
        self.assertEqual(arguments_for("belo_get_contact", {"contactId": CONTACT.upper()}), {"contactId": CONTACT})
        cases = [("belo_list_transactions", {"page": True}), ("belo_list_transactions", {"limit": 101}),
                 ("belo_list_transactions", {"from": "2026-11-28T17:00:00-01:70"}),
                 ("belo_list_transactions", {"from": "2026-11-29T00:00:00Z", "to": "2026-11-28T00:00:00Z"}),
                 ("belo_get_contact", {"contactId": CONTACT, "accountId": "another-account"}),
                 ("belo_get_vault", {"vaultId": 121}), ("belo_find_pix_recipient", {"address": "https://example.test"}),
                 ("belo_get_pix_payout_price", {"brlAmount": 2.6}), ("belo_get_pix_payout_price", {"brlAmount": "0"})]
        for name, invalid in cases:
            with self.subTest(name=name, invalid=invalid), self.assertRaises(ValueError):
                arguments_for(name, invalid)

    def test_read_summaries_project_safe_fields(self):
        contact = {"id": CONTACT, "name": "Tienda Demo", "belotag": "opaque fixture", "accounts": [
            {"addresses": [{"addressType": "PIX", "address": "0123456789", "fields": [{"value": "secret"}]}]}]}
        direct = render_read("belo_get_contact", contact)
        self.assertIn(f"Tienda Demo · ID {CONTACT}", direct)
        self.assertIn("PIX · terminación 6789", direct)
        self.assertNotIn("0123456789", direct)
        self.assertNotIn("secret", direct)
        self.assertIn("Tienda Demo", render_read("belo_list_contacts", {"data": [contact]}))
        with self.assertRaises(ValueError):
            render_read("belo_get_contact", {**contact, "name": "evil.example.com"})

        row = {"id": TRANSACTION, "type": "transfer", "status": "awaiting_approval", "amount": "70.01",
               "currency": "ARGt", "createdAt": "2026-11-28T21:30:55Z", "metadata": {"session_id": "opaque"},
               "receipt": {"counterparty": {"name": "Tienda Demo", "account": "0123456789"}, "debits": [],
                           "fee": "2.50", "feeCurrency": "ARGt", "explorerUrl": "https://example.test/secret"}}
        detail = render_read("belo_get_transaction", row)
        self.assertIn("Comisión · 2.50 ARGt", detail)
        self.assertIn(TRANSACTION.lower(), detail)
        self.assertIn("esperando aprobación", detail)
        for private in ("opaque", "0123456789", "example.test"):
            self.assertNotIn(private, detail)
        page = render_read("belo_list_transactions", {"data": [row], "pagination": {"total": 2, "nextPage": 2}})
        self.assertIn("Siguiente página · 2", page)

    def test_deposit_vault_pix_and_network_renderers_use_verified_values(self):
        self.assertIn("0xdeadbeef", render_read("belo_get_deposit_addresses", {
            "data": [{"currencyCode": "USDT", "network": "ETHEREUM", "value": "0xdeadbeef"}]}))
        vault = {"id": "123", "currencyCode": "USD", "details": {"name": "Viaje", "goalAmount": "200"},
                 "balance": "50.25", "rate": "10.00%", "isYieldActive": True,
                 "earned": {key: "0.25" for key in ("total", "today", "yesterday", "week", "month", "year")}}
        self.assertIn("50.25 USD", render_read("belo_list_vaults", {"data": [vault]}))
        self.assertIn("Rendimiento acumulado · 0.25 USD", render_read("belo_get_vault", vault))
        self.assertIn("1 USDT ≈ 5.123 BRL", render_read("belo_get_pix_payout_price", {"pairCode": "USDT/BRL", "price": "5.123"}))
        self.assertEqual(render_read("belo_find_pix_recipient", {
            "data": [{"name": "Tienda Demo", "addressType": "PIX", "address": "0123456789"}]}),
            "Titular de la clave Pix\nTienda Demo · PIX")
        self.assertIn("comisión 0 USDT", render_read("belo_get_transfer_networks", {"currency": "USDT", "networks": [
            {"addressType": "BELOTAG", "minAmount": "1", "maxAmount": "1000", "fee": "0", "available": True}]}))

    def test_quote_binds_destination_rails_and_debits_before_review(self):
        args = {"address": TARGET, "addressType": "BELOTAG", "quoteAmount": "70.010", "currency": "USDT"}
        saved = {"id": TRANSACTION, "status": "quoted", "address": TARGET, "addressType": "BELOTAG",
                 "currency": "USDT", "amount": "70.01", "fee": "0", "expiresAt": EXPIRY,
                 "debits": [{"amount": "70.010", "currency": "USDT"}]}
        quote = preview_details("belo_preview_transfer", args, saved)
        self.assertEqual(quote["id"], TRANSACTION.lower())
        self.assertEqual(quote["operation"], "belo_preview_transfer")
        self.assertTrue(quote["expires_at"].endswith("Z"))
        self.assertEqual(quote["details"], [["Monto a transferir", "70.01 USDT"], ["Destino", TARGET],
                                           ["Red o vía", "BELOTAG"], ["Descuento del balance", "70.010 USDT"],
                                           ["Comisión informada", "0"]])
        for decline in ({"address": "other-owner"}, {"addressType": "SOLANA"}, {"amount": "71"}, {"fee": None},
                        {"debits": []}, {"expiresAt": "2026-11-28T02:00:00"}):
            with self.subTest(decline=decline), self.assertRaises(ValueError):
                preview_details("belo_preview_transfer", args, {**saved, **decline})

    def test_pix_and_swap_show_exact_payee_and_both_legs(self):
        pix = {"id": TRANSACTION, "address": TARGET, "brlAmount": "125.00", "recipientName": "Tienda Demo",
               "currency": "USDT", "amount": "26", "fee": "0.33", "feeCurrency": "USDT",
               "exchangeRate": {"base": "USDT", "quote": "BRL", "rate": "5.33"}, "expiresAt": EXPIRY,
               "debits": [{"amount": "24.50", "currency": "USDT"}, {"amount": "800", "currency": "ARGt"}]}
        details = preview_details("belo_preview_pix_payout", {"address": TARGET, "amount": "125"}, pix)["details"]
        self.assertIn(["Monto a pagar", "125.00 BRL"], details)
        self.assertIn(["Destinatario", "Tienda Demo"], details)
        self.assertIn(["Descuento del balance", "24.50 USDT"], details)
        self.assertIn(["Descuento del balance", "800 ARGt"], details)
        self.assertIn(["Comisión informada", "0.33 USDT"], details)
        with self.assertRaises(ValueError):
            preview_details("belo_preview_pix_payout", {"address": TARGET, "amount": "124.99"}, pix)
        with self.assertRaises(ValueError):
            preview_details("belo_preview_pix_payout", {"address": TARGET, "amount": "125"}, {**pix, "recipientName": None})

        args = {"pairCode": "USDT/ARGt", "type": "BUY", "quoteAmount": "70.24", "quoteCurrency": "USDT"}
        trade = {"id": TRANSACTION, "pairCode": "USDT/ARGt", "type": "BUY", "price": "100", "baseAmount": "70.240",
                 "quoteAmount": "7024.0", "expiresAt": EXPIRY}
        details = preview_details("belo_preview_swap", args, trade)["details"]
        self.assertIn(["Descuento del balance", "7024.0 ARGt"], details)
        self.assertIn(["Monto a recibir", "70.240 USDT"], details)
        self.assertIn(["Tipo de cambio", "1 USDT ≈ 100 ARGt"], details)
        with self.assertRaises(ValueError):
            preview_details("belo_preview_swap", args, {**trade, "baseAmount": "71"})
        with self.assertRaises(ValueError):
            preview_details("belo_preview_swap", args, {**trade, "type": "SELL"})
