import importlib.util
import json
import os
from pathlib import Path
import stat
from subprocess import CompletedProcess
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "runtime-config.py"
SPEC = importlib.util.spec_from_file_location("runtime_config", SCRIPT)
runtime_config = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime_config)

PREFIX = "arn:aws:secretsmanager:us-east-2:123456789012:secret:"
PAYMENTS = "30x-banca-dev-payments-runtime"
META = "30x-banca-dev-gateway-runtime"
OPENAI = runtime_config.OPENAI_SECRET
OPENAI_KEY = runtime_config.OPENAI_KEY
FIRST_KEY = "synthetic-first-transcription-key"
SECOND_KEY = "synthetic-second-transcription-key"


class Vault:
    def __init__(self):
        self.secrets = {
            name: {"ARN": PREFIX + name + "-Aa1Bb2", "VersionIdsToStages": {version: ["AWSCURRENT"]}}
            for name, version in ((PAYMENTS, "1" * 32), (META, "2" * 32))
        }
        self.calls = []
        self.writes = []

    def __call__(self, operation, flag, identity, *parameters):
        assert OPENAI_KEY not in os.environ
        name = identity.removeprefix(PREFIX).removesuffix("-Aa1Bb2")
        self.calls.append((operation, name))
        if operation == "describe-secret":
            if name not in self.secrets:
                return CompletedProcess([], 1, "", "ResourceNotFoundException")
            return CompletedProcess([], 0, json.dumps(self.secrets[name]), "")
        assert operation in ("create-secret", "put-secret-value")
        options = dict(zip(parameters[::2], parameters[1::2]))
        payload = Path(options["--secret-string"].removeprefix("file://"))
        assert stat.S_IMODE(payload.stat().st_mode) == 0o600
        value = json.loads(payload.read_text())
        assert set(value) == {OPENAI_KEY}
        version = options["--client-request-token"]
        secret = self.secrets.setdefault(name, {"ARN": PREFIX + name + "-Aa1Bb2", "VersionIdsToStages": {}})
        versions = secret["VersionIdsToStages"]
        assert version not in versions
        for old_version, stages in versions.items():
            if "AWSCURRENT" in stages:
                versions[old_version] = ["AWSPREVIOUS"]
            else:
                versions[old_version] = []
        versions[version] = ["AWSCURRENT"]
        self.writes.append((operation, name, version, value[OPENAI_KEY]))
        return CompletedProcess([], 0, json.dumps({"ARN": secret["ARN"], "VersionId": version}), "")


class RuntimeConfigTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "runtime.tfvars.json"
        self.env = {
            "DEV_COMPONENTS": "whatsapp",
            "RUNNER_TEMP": temporary.name,
            "PAYMENTS_DIGEST": "sha256:" + "a" * 64,
            "GATEWAY_DIGEST": "sha256:" + "b" * 64,
            "GATEWAY_STT_PROVIDER": "openai",
            "WHATSAPP_CLOUD_PHONE_NUMBER_ID": "12345",
            "WHATSAPP_GRAPH_VERSION": "v25.0",
        }
        self.vault = Vault()

    def configure(self, **env):
        with patch.dict(os.environ, self.env | env, clear=True):
            with patch.object(runtime_config, "aws", self.vault):
                runtime_config.main()
        return json.loads(self.path.read_text())

    def test_missing_openai_key_fails_before_any_aws_calls(self):
        for value in ("", "  "):
            with self.subTest(value=value), self.assertRaisesRegex(SystemExit, OPENAI_KEY):
                self.configure(**{OPENAI_KEY: value})
        self.assertFalse(self.vault.calls)
        self.assertFalse(self.path.exists())

    def test_only_explicit_whatsapp_openai_selection_uses_secret(self):
        for mode, provider in (("whatsapp", "hermes"), ("whatsapp", "sol"), ("payments", "openai")):
            config = self.configure(DEV_COMPONENTS=mode, GATEWAY_STT_PROVIDER=provider, **{OPENAI_KEY: FIRST_KEY})
            self.assertNotIn("openai_secret_arn", config.get("gateway_deployment", {}))
        self.assertNotIn(OPENAI, [name for _, name in self.vault.calls])
        self.assertFalse(self.vault.writes)

    def test_rotations_pin_each_new_value_and_leave_meta_untouched(self):
        versions = []
        for key in (FIRST_KEY, FIRST_KEY, SECOND_KEY, SECOND_KEY, FIRST_KEY, FIRST_KEY):
            config = self.configure(**{OPENAI_KEY: key})
            gateway = config["gateway_deployment"]
            self.assertEqual(gateway["secret_version_id"], "2" * 32)
            self.assertEqual(gateway["openai_secret_arn"], PREFIX + OPENAI + "-Aa1Bb2")
            self.assertNotIn("openai_secret_arn", config["payments_deployment"])
            self.assertNotIn(key, self.path.read_text())
            versions.append(gateway["openai_secret_version_id"])
        self.assertEqual(versions[::2], versions[1::2])
        self.assertEqual(len(set(versions)), 3)
        self.assertEqual(self.vault.writes, [
            ("create-secret", OPENAI, versions[0], FIRST_KEY),
            ("put-secret-value", OPENAI, versions[2], SECOND_KEY),
            ("put-secret-value", OPENAI, versions[4], FIRST_KEY),
        ])
        self.assertTrue(all(operation == "describe-secret" for operation, name in self.vault.calls if name == META))

    def test_secret_scheduled_for_deletion_fails_before_writing_configuration(self):
        self.vault.secrets[OPENAI] = {"ARN": PREFIX + OPENAI + "-Aa1Bb2", "DeletedDate": 1}
        with self.assertRaisesRegex(SystemExit, rf"active {OPENAI}"):
            self.configure(**{OPENAI_KEY: FIRST_KEY})
        self.assertFalse(self.vault.writes)
        self.assertFalse(self.path.exists())
