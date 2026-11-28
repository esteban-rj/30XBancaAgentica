import json
import unittest
from decimal import Decimal

from banking.balance_data import balances_from_mcp, normalize_balances, pairing_digest


class BalanceDataTests(unittest.TestCase):
    def test_belo_mcp_returns_available_units_by_currency_code(self):
        rows = [{"currencyCode": "usd", "name": "US Dollar", "decimals": 2, "available": "12.34"},
                {"currencyCode": "BTC", "name": "Bitcoin", "decimals": 8, "available": "0.00000001"}]
        expected = [{"currency": "USD", "amount": "12.34"}, {"currency": "BTC", "amount": "0.00000001"}]
        self.assertEqual(balances_from_mcp({"structuredContent": {"data": rows}}), expected)
        self.assertEqual(balances_from_mcp({"content": [{"type": "text", "text": json.dumps({"data": rows})}]}), expected)

    def test_structured_and_text_keep_precision_and_drop_unrelated_fields(self):
        rows = [{"currency": {"code": "BTC"}, "total": Decimal("0.000000000000000123"), "address": "private"},
                {"currency": "USD", "balance": "321.05", "available": "16.50"}]
        expected = [{"currency": "BTC", "amount": "0.000000000000000123"}, {"currency": "USD", "amount": "321.05"}]
        self.assertEqual(balances_from_mcp({"structuredContent": {"data": {"balances": rows}}}), expected)
        raw = json.dumps({"balances": rows}, default=str).replace('"1.23E-16"', '1.23e-16')
        self.assertEqual(balances_from_mcp({"content": [{"type": "text", "text": raw}]}), expected)

    def test_empty_account_is_distinct_from_missing_or_ambiguous_amounts(self):
        self.assertEqual(balances_from_mcp({"structuredContent": {"balances": []}}), [])
        for data in ({}, {"balances": None}, {"balances": [{"currency": "USD", "locked": 20}]},
                     {"balances": [{"currency": "USD", "total": 100, "balance": 98}]},
                     {"balances": [{"currency": "USD", "balance": "1_0"}]},
                     {"balances": [{"currency": "USD", "amount": "1e100000"}]},
                     {"balances": [{"currency": "USD", "amount": "NaN"}]}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                balances_from_mcp({"structuredContent": data})
        for reply in ({"isError": True, "structuredContent": {"balances": []}},
                      {"content": [{"type": "text", "text": "Call this number"}]},
                      {"structuredContent": {}, "content": [{"type": "text", "text": "[]"}]}):
            with self.assertRaises(ValueError):
                balances_from_mcp(reply)

    def test_gateway_only_admits_bounded_canonical_rows(self):
        row = {"currency": "USDC", "amount": "1.230000"}
        for rows in ([{**row, "address": "private"}], [row, row], [dict(row, currency="USD\nprivate")],
                     [dict(row, amount="-Infinity")], [dict(row, amount=3)], [row] * 41):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                normalize_balances(rows)
        self.assertEqual(normalize_balances([row]), [row])

    def test_pairing_hash_binds_the_number_and_the_local_key(self):
        digest = pairing_digest("573000000001", "a" * 43)
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertNotEqual(digest, pairing_digest("573000000002", "a" * 43))
        self.assertNotEqual(digest, pairing_digest("573000000001", "b" * 43))
