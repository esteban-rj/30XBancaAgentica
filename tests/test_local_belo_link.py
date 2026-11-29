import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from banking.belo_oauth import EXPANDED_SCOPES, make_authorization
from banking.local_connector import CALLBACK
from gateway.local_belo_link import bind_verified_grant, owner_snapshot
from gateway.store import Ledger
from gateway.telegram_channel import TelegramChannel
from scripts.connect_telegram_belo import connect, consent_link, verified_grant


OWNER = "573000000111"
USER = "40001"
BOT = "50001"
OLD_GRANT = "a" * 64
NEW_GRANT = "b" * 64
AUTHORIZATION = make_authorization("synthetic", CALLBACK, "a" * 43, "b" * 64).encode()
EXPANDED_AUTHORIZATION = make_authorization("synthetic", CALLBACK, "a" * 43, "b" * 64, scopes=EXPANDED_SCOPES).encode()
REPORT = b"Granted permissions: account:read, transfers:read\nExposed 2 read and proposal tools to Beli.\n"


class LocalBeloLinkTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = Ledger(Path(directory.name) / "gateway.db", clock=lambda: 2000000)
        invitation = self.ledger.invite(OWNER)
        with self.ledger.transaction() as state:
            state.redeem(OWNER, invitation, self.ledger.clock())
            state.bind_connector(OLD_GRANT)
        self.channel = TelegramChannel(self.ledger, Mock(), BOT)
        self.redeem(self.channel.invite(USER), 10)

    def redeem(self, code, message):
        self.channel.handle({"from": USER, "id": f"telegram:{BOT}:{USER}:{message}", "type": "text",
                             "text": {"body": "/start " + code}})

    def test_new_grant_rechecks_owner_and_rotates_telegram_session(self):
        snapshot = owner_snapshot(self.ledger)
        with self.ledger.transaction("old-wa-reply") as state:
            old_generation = state.binding["generation"]
            old_session = self.channel.session(state.binding)
            state.delivery = {"sender": OWNER, "reply": "pending", "generation": old_generation}
        code = bind_verified_grant(self.ledger, snapshot, NEW_GRANT)
        with self.ledger.transaction("old-wa-reply") as state:
            self.assertEqual(state.binding["belo_connector"], NEW_GRANT)
            self.assertEqual(state.binding["generation"], old_generation + 1)
            self.assertIsNone(state.delivery["reply"])
            self.assertIsNone(self.channel.session(state.binding))
        self.redeem(code, 11)
        self.redeem(code, 12)
        with self.ledger.transaction() as state:
            self.assertNotEqual(self.channel.session(state.binding), old_session)
            self.assertEqual(state.binding["telegram_link_message"], 11)

    def test_stale_owner_invalid_digest_and_existing_grant_do_not_change_binding(self):
        snapshot = owner_snapshot(self.ledger)
        for digest in ("garbage", OLD_GRANT):
            with self.assertRaises(ValueError):
                bind_verified_grant(self.ledger, snapshot, digest)
        self.channel.unlink()
        self.redeem(self.channel.invite(USER), 13)
        with self.assertRaises(ValueError):
            bind_verified_grant(self.ledger, snapshot, NEW_GRANT)
        with self.ledger.transaction() as state:
            self.assertEqual(state.binding["belo_connector"], OLD_GRANT)
            self.assertEqual(state.binding["telegram_link_message"], 13)

    def test_launcher_uses_scoped_child_stdin_and_linked_receipt(self):
        snapshot = owner_snapshot(self.ledger)
        invitation = "z" * 32
        output = AUTHORIZATION + b"\nconecta belo " + NEW_GRANT.encode() + b"\n"
        child = Mock(stdin=Mock(), stdout=io.BytesIO(output), poll=Mock(side_effect=[None, 0]), wait=Mock(return_value=0))
        browser = Mock(return_value=True)
        printed = io.StringIO()
        with patch("scripts.connect_telegram_belo.telegram_helper", side_effect=[snapshot, {"code": invitation}]) as docker_exec, \
                patch("scripts.connect_telegram_belo.subprocess.Popen", return_value=child) as docker_run, \
                redirect_stdout(printed), redirect_stderr(printed):
            self.assertEqual(connect(browser), 0)
        browser.assert_called_once_with(AUTHORIZATION.decode())
        child.stdin.write.assert_called_once_with(OWNER.encode() + b"\n")
        docker_exec.assert_called_with("apply", {"snapshot": snapshot, "digest": NEW_GRANT})
        self.assertNotIn(OWNER, repr(docker_run.call_args))
        self.assertNotIn("--expanded", repr(docker_run.call_args))
        self.assertIn("/start " + invitation, printed.getvalue())
        self.assertNotIn(OWNER, printed.getvalue())
        self.assertNotIn(NEW_GRANT, printed.getvalue())

    def test_connector_accepts_only_trusted_read_only_consent_and_verified_output(self):
        browser = Mock(return_value=True)
        for url in (AUTHORIZATION.replace(b"bifrost.belo.app", b"bifrost.belo.app.evil.example"),
                    AUTHORIZATION.replace(b"account%3Aread", b"swaps%3Aexecute"), AUTHORIZATION + b"&state=extra"):
            self.assertIsNone(consent_link(url))
            with self.assertRaises(ValueError):
                verified_grant(io.BytesIO(url + b"\nconecta belo " + NEW_GRANT.encode() + b"\n"), browser)
        browser.assert_not_called()
        with self.assertRaises(ValueError), redirect_stderr(io.StringIO()):
            verified_grant(io.BytesIO(AUTHORIZATION + b"\nconecta belo invalid\n"), browser)

    def test_expanded_mode_requires_exact_requested_scopes_and_verifies_granted_subset(self):
        self.assertEqual(consent_link(EXPANDED_AUTHORIZATION, expanded=True), EXPANDED_AUTHORIZATION.decode())
        self.assertIsNone(consent_link(EXPANDED_AUTHORIZATION))
        self.assertIsNone(consent_link(AUTHORIZATION, expanded=True))
        receipt = b"conecta belo " + NEW_GRANT.encode() + b"\n"
        browser = Mock(return_value=True)
        with redirect_stderr(io.StringIO()):
            stream = io.BytesIO(EXPANDED_AUTHORIZATION + b"\n" + REPORT + receipt)
            self.assertEqual(verified_grant(stream, browser, expanded=True), (NEW_GRANT, ("account:read", "transfers:read"), 2))
            for legacy_name in (b"Ana de Belo", b"BELOCITO"):
                legacy = io.BytesIO(EXPANDED_AUTHORIZATION + b"\n" + REPORT.replace(b"Beli", legacy_name) + receipt)
                self.assertEqual(verified_grant(legacy, browser, expanded=True), (NEW_GRANT, ("account:read", "transfers:read"), 2))
            full_report = REPORT.replace(b"account:read, transfers:read", ", ".join(EXPANDED_SCOPES).encode())
            full = io.BytesIO(EXPANDED_AUTHORIZATION + b"\n" + full_report + receipt)
            self.assertEqual(verified_grant(full, browser, expanded=True), (NEW_GRANT, EXPANDED_SCOPES, 2))
            for invalid_report in (b"", REPORT.replace(b"transfers:read", b"accounts:admin"),
                                   REPORT.replace(b"transfers:read", b"account:read"),
                                   REPORT.replace(b"account:read", b"vaults:write")):
                with self.assertRaises(ValueError):
                    verified_grant(io.BytesIO(EXPANDED_AUTHORIZATION + b"\n" + invalid_report + receipt), browser, expanded=True)

    def test_expanded_launcher_passes_scope_flag_and_reports_only_verified_capabilities(self):
        snapshot = owner_snapshot(self.ledger)
        invitation = "z" * 32
        output = EXPANDED_AUTHORIZATION + b"\n" + REPORT + b"conecta belo " + NEW_GRANT.encode() + b"\n"
        child = Mock(stdin=Mock(), stdout=io.BytesIO(output), poll=Mock(side_effect=[None, 0]), wait=Mock(return_value=0))
        browser = Mock(return_value=True)
        printed = io.StringIO()
        with patch("scripts.connect_telegram_belo.telegram_helper", side_effect=[snapshot, {"code": invitation}]), \
                patch("scripts.connect_telegram_belo.subprocess.Popen", return_value=child) as docker_run, \
                redirect_stdout(printed), redirect_stderr(printed):
            self.assertEqual(connect(browser, expanded=True), 0)
        browser.assert_called_once_with(EXPANDED_AUTHORIZATION.decode())
        self.assertEqual(docker_run.call_args.args[0][-3:], ["connector", "--register", "--expanded"])
        self.assertIn("Granted belo permissions: account:read, transfers:read. Verified tools available: 2.", printed.getvalue())
        missing = next(line for line in printed.getvalue().splitlines() if line.startswith("Requested permissions not granted"))
        self.assertIn("vaults:write", missing)
        self.assertIn("end-users:write", missing)
        self.assertNotIn("transfers:read", missing)
        self.assertIn("/start " + invitation, printed.getvalue())
        self.assertNotIn(NEW_GRANT, printed.getvalue())
