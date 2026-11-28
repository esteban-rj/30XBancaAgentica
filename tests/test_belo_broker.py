import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from banking import belo_broker, hermes_mcp
from banking.belo_capabilities import descriptor


BINDING = "b" * 64
TURN = "d" * 64
QUOTE_ID = "a3d4e7e0-2624-47b6-bcdc-733f61227abc"
PREVIEW = "belo_preview_transfer"
CONFIRM = "belo_confirm_transfer"
NETWORKS = "belo_get_transfer_networks"
STATUS = "belo_get_transaction"
BALANCE = "belo_get_balances"


def spec(name, *, read=True, destructive=False):
    if name == BALANCE:
        schema = {"type": "object", "properties": {}}
    elif name == CONFIRM:
        schema = {"type": "object", "properties": {"transactionId": {"type": "string"}}}
    else:
        schema = descriptor(name)["inputSchema"]
    return {"inputSchema": schema, "annotations": {"readOnlyHint": read, "destructiveHint": destructive}}


class ExpandedBrokerTests(unittest.TestCase):
    def setUp(self):
        self.catalog = {BALANCE: spec(BALANCE), NETWORKS: spec(NETWORKS), STATUS: spec(STATUS),
                        PREVIEW: spec(PREVIEW, read=False), CONFIRM: spec(CONFIRM, read=False, destructive=True)}
        self.args = {"address": "demo-destination", "addressType": "BELOTAG", "currency": "USDT", "quoteAmount": "2"}
        self.quote = {**self.args, "id": QUOTE_ID, "amount": "2", "fee": "0",
                      "expiresAt": (datetime.now(timezone.utc) + timedelta(minutes=3)).isoformat(),
                      "debits": [{"amount": "2", "currency": "USDT"}]}

    def test_chat_and_owner_use_separate_sockets_and_reuse_one_quote(self):
        scope = "account:read transfers:read transfers:initiate transactions:read"
        replies = [{"currency": "USDT", "networks": []}, self.quote,
                   {"id": QUOTE_ID, "status": "awaiting_approval",
                    "approvalUrl": "https://approve.belo.app/demo"},
                   {"id": QUOTE_ID, "status": "success"}]
        with tempfile.TemporaryDirectory(dir="/tmp") as directory, patch.multiple(
                hermes_mcp, GRANT_DIRECTORY=Path(directory) / "g", APPROVAL_DIRECTORY=Path(directory) / "a"
        ), patch("banking.belo.discover_specs", return_value=self.catalog), patch(
                "banking.belo.call_advertised", side_effect=replies
        ) as provider, belo_broker.expanded_broker(BINDING, "synthetic-token", scope, time.monotonic() + 10):
            session = hermes_mcp.BeloSession(BINDING, turn=TURN)
            self.assertEqual({x["name"] for x in session.tools()}, {BALANCE, NETWORKS, STATUS, PREVIEW})
            with self.assertRaises(OSError):
                hermes_mcp.current_token(BINDING)
            self.assertIn("USDT", session.call(NETWORKS, {"currency": "USDT"})["display"])
            proposal = session.call(PREVIEW, self.args)
            self.assertEqual(proposal["proposal_id"], QUOTE_ID)
            self.assertEqual(session.call(PREVIEW, self.args), proposal)
            with self.assertRaises(OSError):
                session.call(CONFIRM, {"transactionId": QUOTE_ID})
            with self.assertRaises(OSError):
                hermes_mcp.rpc_request(BINDING, hermes_mcp.GRANT_DIRECTORY, {"op": "confirm", "id": QUOTE_ID})

            def owner(op):
                return hermes_mcp.approval_request(BINDING, {"op": op, "id": QUOTE_ID})

            self.assertEqual(owner("quote")["quote"]["id"], QUOTE_ID)
            self.assertEqual(owner("confirm")["status"], "awaiting_approval")
            with self.assertRaises(OSError):
                owner("confirm")
            self.assertEqual(owner("status"), {"status": "success"})
            self.assertEqual([call.args[1] for call in provider.call_args_list], [NETWORKS, PREVIEW, CONFIRM, STATUS])

    def test_preview_requires_a_safe_confirmation_tool_and_status_scope(self):
        with patch("banking.belo.discover_specs", return_value=self.catalog):
            broker = belo_broker.ExpandedBelo(
                "synthetic-token", "account:read transfers:initiate", time.monotonic() + 10)
        self.assertEqual(broker.available, {})
        self.catalog[CONFIRM] = spec(CONFIRM, read=False)
        with patch("banking.belo.discover_specs", return_value=self.catalog):
            broker = belo_broker.ExpandedBelo(
                "synthetic-token", "account:read transfers:initiate transactions:read", time.monotonic() + 10)
        self.assertEqual(broker.available, {STATUS: "read"})
