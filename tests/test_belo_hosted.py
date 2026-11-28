import base64
import hashlib
import importlib.util
import os
import json
import secrets
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from banking.belo_hosted import HostedBelo, configure
from banking.owner import HostedAccess, RequestError


class NotFound(Exception):
    pass


class StateMismatch(Exception):
    pass


class ConsentTable:
    exceptions = SimpleNamespace(ConditionalCheckFailedException=StateMismatch)
    name = "payments"

    def __init__(self):
        self.client = self
        self.lock = threading.Lock()
        self.item = None

    def put_item(self, TableName, Item):
        with self.lock:
            self.item = Item

    def delete_item(self, TableName, Key, ConditionExpression, ExpressionAttributeValues):
        with self.lock:
            values = ExpressionAttributeValues
            if (not self.item or self.item["challenge"] != values[":state"]
                    or self.item["owner_session"] != values[":session"]
                    or int(self.item["expires_at"]["N"]) <= int(values[":now"]["N"])):
                raise StateMismatch()
            self.item = None


class Vault:
    exceptions = SimpleNamespace(ResourceNotFoundException=NotFound)

    def __init__(self):
        self.value = None

    def get_secret_value(self, SecretId):
        if self.value is None:
            raise NotFound()
        return {"SecretString": self.value}

    def put_secret_value(self, SecretId, SecretString):
        self.value = SecretString


class HostedBeloTests(unittest.TestCase):
    def setUp(self):
        self.table = ConsentTable()
        self.vault = Vault()
        self.access = HostedAccess(secrets.token_urlsafe(32), secrets.token_urlsafe(32))
        self.session = self.access.login(self.access.secret.decode())
        self.now = 100
        self.provider = HostedBelo("public-client", "https://bank.test/belo/callback", self.access.secret,
                                   self.table, "owner-slot", self.vault, lambda: self.now)

    def begin(self):
        url = urlsplit(self.provider.begin(self.session)["authorization_url"])
        self.assertEqual((url.scheme, url.netloc), ("https", "bifrost.belo.app"))
        return {key: values[0] for key, values in parse_qs(url.query).items()}

    def test_state_pkce_one_time_exchange_and_read_only_names(self):
        params = self.begin()
        state = params["state"]
        self.assertEqual(params["scope"], "account:read")
        self.assertEqual(params["redirect_uri"], "https://bank.test/belo/callback")
        self.assertEqual(params["code_challenge_method"], "S256")
        self.assertNotIn(self.session, json.dumps(self.table.item))
        self.assertNotIn(state, json.dumps(self.table.item))
        credential = {"access_token": "synthetic-access", "scope": "account:read",
                      "expires_in": 500, "refresh_token": "do-not-store"}
        with patch("banking.belo_hosted.exchange_code", return_value=credential) as exchange:
            def complete(_):
                try:
                    return self.provider.complete(self.session, state, "synthetic-code")["connected"]
                except RequestError as exc:
                    return exc.status
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertCountEqual(list(pool.map(complete, range(2))), [True, 403])
            exchange.assert_called_once()
            verifier = exchange.call_args.args[3]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        self.assertEqual(challenge, params["code_challenge"])
        self.assertEqual(json.loads(self.vault.value), {"access_token": "synthetic-access", "expires_at": 600,
                                                       "scope": "account:read", "resource": "https://b2b.belo.app",
                                                       "client_id": "public-client", "redirect_uri": self.provider.redirect_uri})
        self.assertIsNone(self.table.item)
        with patch("banking.belo_hosted.discover", return_value=["account_read"]) as discover:
            self.assertEqual(self.provider.capabilities(), {"tools": ["account_read"]})
            discover.assert_called_once_with("synthetic-access")
            self.now = 600
            with self.assertRaises(RequestError):
                self.provider.capabilities()
            discover.assert_called_once()

    def test_wrong_session_expiration_and_superseded_state_do_not_exchange(self):
        other = self.access.login(self.access.secret.decode())
        old = self.begin()["state"]
        fresh = self.begin()["state"]
        with patch("banking.belo_hosted.exchange_code") as exchange:
            for session, state in [(self.session, old), (other, fresh), (self.session, "invalid")]:
                with self.assertRaises(RequestError):
                    self.provider.complete(session, state, "code")
            self.now += 300
            with self.assertRaises(RequestError):
                self.provider.complete(self.session, fresh, "code")
            exchange.assert_not_called()
        self.assertIsNone(self.vault.value)

    def test_missing_secret_and_scope_rejection_are_safe_to_return(self):
        with self.assertRaises(RequestError) as error:
            self.provider.capabilities()
        self.assertEqual(error.exception.status, 409)
        state = self.begin()["state"]
        with patch("banking.belo_hosted.exchange_code", return_value={"access_token": "secret-token",
                                                                     "scope": "account:read transfer:write"}):
            with self.assertRaises(RequestError) as error:
                self.provider.complete(self.session, state, "secret-code")
        self.assertNotIn("secret", str(error.exception))
        self.assertIsNone(self.vault.value)
        self.assertIsNone(self.table.item)

    def test_read_requires_exact_explicit_name_and_current_owner_bound_grant(self):
        with patch("banking.belo_hosted.check_balance_access", return_value={"confirmed": True}) as check:
            with self.assertRaises(RequestError):
                self.provider.check_balance("other")
            credential = {"access_token": "synthetic-access", "expires_at": 150}
            self.vault.value = json.dumps(credential)
            with self.assertRaises(RequestError):
                self.provider.check_balance("account.balances")
            grant = {"resource": "https://b2b.belo.app", "client_id": self.provider.client_id,
                     "redirect_uri": self.provider.redirect_uri, "scope": "account:read"}
            for key in grant:
                self.vault.value = json.dumps({**credential, **grant, key: "different"})
                with self.assertRaises(RequestError):
                    self.provider.check_balance("account.balances")
            check.assert_not_called()
            self.vault.value = json.dumps({**credential, **grant})
            self.assertEqual(self.provider.check_balance("account.balances"), {"confirmed": True})
            check.assert_called_once_with("synthetic-access")

    def test_configure_requires_both_registered_id_and_owner_slot(self):
        self.assertIsNone(configure({}, self.access, self.table, "bank.test"))
        for env in [{"BELO_CLIENT_ID": "id"}, {"BELO_OWNER_SECRET_ARN": "wrong"}]:
            with self.assertRaises(ValueError):
                configure(env, self.access, self.table, "bank.test")

@unittest.skipUnless(importlib.util.find_spec("moto") and importlib.util.find_spec("boto3"),
                     "Install moto[dynamodb,secretsmanager] and boto3 to enable the AWS emulator")
class HostedProviderAwsTests(unittest.TestCase):
    def test_owner_only_routes_use_an_empty_secret_slot_and_one_use_dynamo_state(self):
        import boto3
        from http.client import HTTPConnection
        from moto import mock_aws
        from banking.dynamo import DynamoTable
        from banking.server import create_hosted_server

        environment = {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                       "AWS_SESSION_TOKEN": "testing", "AWS_DEFAULT_REGION": "us-east-2",
                       "AWS_EC2_METADATA_DISABLED": "true"}
        with patch.dict(os.environ, environment), mock_aws():
            dynamo = boto3.client("dynamodb")
            dynamo.create_table(TableName="payments", BillingMode="PAY_PER_REQUEST",
                                KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"},
                                           {"AttributeName": "sk", "KeyType": "RANGE"}],
                                AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"} for key in ("pk", "sk")])
            vault = boto3.client("secretsmanager")
            slot = vault.create_secret(Name="30x-banca-dev-belo-user-owner")["ARN"]
            owner = secrets.token_urlsafe(40)
            bot = secrets.token_urlsafe(40)
            env = {"BANK_PUBLIC_URL": "https://bank.test", "BANK_OWNER_SECRET": owner, "BANK_SERVICE_TOKEN": bot,
                   "BELO_CLIENT_ID": "registered", "BELO_OWNER_SECRET_ARN": slot}
            server = create_hosted_server(env, 0, DynamoTable("payments", dynamo))
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
            thread.start()
            try:
                def call(path, data=None, auth=None):
                    headers = {"Host": "bank.test", "X-Forwarded-Proto": "https", "Content-Type": "application/json"}
                    headers.update(auth or {})
                    conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                    try:
                        conn.request("GET" if data is None else "POST", path,
                                     None if data is None else json.dumps(data), headers)
                        result = conn.getresponse()
                        return result.status, result.read(), result.getheader("Set-Cookie", "")
                    finally:
                        conn.close()

                service = {"Authorization": "Bearer " + bot}
                self.assertEqual(call("/api/belo/connect", {}, service)[0], 401)
                self.assertEqual(call("/api/belo/capabilities", auth=service)[0], 401)
                self.assertEqual(call("/belo/callback?state=opaque&code=opaque")[0], 200)
                _, body, cookie = call("/api/login", {"key": owner})
                auth = {"Cookie": cookie.split(";")[0], "X-CSRF-Token": json.loads(body)["csrf"]}
                self.assertTrue(json.loads(body)["belo"])
                self.assertEqual(call("/api/belo/connect", {}, {"Cookie": auth["Cookie"]})[0], 403)
                self.assertEqual(call("/api/belo/capabilities", auth=auth)[0], 409)
                url = json.loads(call("/api/belo/connect", {}, auth)[1])["authorization_url"]
                state = parse_qs(urlsplit(url).query)["state"][0]
                args = {"state": state, "code": "demo-code"}
                response = {"token_type": "bearer", "access_token": "demo-token", "expires_in": 250}
                with patch("banking.belo_hosted.exchange_code", return_value=response) as exchange:
                    status, raw, _ = call("/api/belo/complete", args, auth)
                    self.assertEqual((status, json.loads(raw)), (200, {"connected": True}))
                    self.assertEqual(call("/api/belo/complete", args, auth)[0], 403)
                    exchange.assert_called_once()
                self.assertEqual(json.loads(vault.get_secret_value(SecretId=slot)["SecretString"])["access_token"],
                                 "demo-token")
                with patch("banking.belo_hosted.discover", return_value=["balances"]) as discover:
                    status, body, _ = call("/api/belo/capabilities", {}, auth)
                    self.assertEqual((status, json.loads(body)), (200, {"tools": ["balances"]}))
                    discover.assert_called_once_with("demo-token")
                with patch("banking.belo_hosted.check_balance_access", return_value={"confirmed": True}) as check:
                    path = "/api/belo/balance-check"
                    self.assertEqual(call(path, {"tool": "account.balances"}, service)[0], 401)
                    self.assertEqual(call(path, {"tool": "account.balances"}, {"Cookie": auth["Cookie"]})[0], 403)
                    self.assertEqual(call(path, auth=auth)[0], 404)
                    self.assertEqual(call(path, {"tool": "transfer"}, auth)[0], 400)
                    check.assert_not_called()
                    status, body, _ = call(path, {"tool": "account.balances"}, auth)
                    self.assertEqual((status, json.loads(body)), (200, {"confirmed": True}))
                    check.assert_called_once_with("demo-token")
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
