import importlib.util
import os
import unittest
from unittest.mock import patch

from banking.dynamo import DynamoLedger, DynamoTable


@unittest.skipUnless(importlib.util.find_spec("moto") and importlib.util.find_spec("boto3"),
                     "Install moto[dynamodb] and boto3 to enable the DynamoDB emulator")
class AwsSdkIntegration(unittest.TestCase):
    def test_transactions_with_independent_aws_sdk_clients(self):
        import boto3
        from moto import mock_aws

        env = {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing", "AWS_SESSION_TOKEN": "testing",
               "AWS_DEFAULT_REGION": "us-east-1", "AWS_EC2_METADATA_DISABLED": "true"}
        with patch.dict(os.environ, env), mock_aws():
            client = boto3.client("dynamodb")
            client.create_table(TableName="payments", BillingMode="PAY_PER_REQUEST",
                                KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"},
                                           {"AttributeName": "sk", "KeyType": "RANGE"}],
                                AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"} for key in ("pk", "sk")])
            table = DynamoTable("payments", client)
            first = DynamoLedger(table)
            second = DynamoLedger(DynamoTable("payments"))
            first.state()
            old = table.read("wallet")
            ref = first.propose("fixture-1", "Internet", 95000, invoice_id="INV-10")
            self.assertFalse(table.commit(old.pop("version"), old, {"should-not-commit": {"bad": True}}))
            self.assertIsNone(table.read("should-not-commit"))
            self.assertEqual(second.propose("fixture-1", "Internet", 95000, invoice_id="INV-10"), ref)
            self.assertEqual(second.propose("fixture-2", "Water", 95000)["status"], "blocked")
            receipt = second.decide(ref["id"], "approve")["receipt"]
            self.assertEqual(first.decide(ref["id"], "approve")["receipt"], receipt)
            state = first.state()
            self.assertEqual((state["balance"], state["reserved"], state["available_budget"]), (205000, 0, 25000))
            self.assertEqual(state["receipts"], [receipt])
            self.assertEqual(table.range("due#", "due#~", 100), [])
