import stat
import tempfile
import unittest
from pathlib import Path

from scripts.local_setup import GENERATED, configure


class LocalSetupTests(unittest.TestCase):
    def test_reconfiguration_preserves_manual_credentials_and_generated_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            template = Path(__file__).resolve().parents[1] / ".env.example"
            (root / ".env.example").write_text(template.read_text())
            path = root / ".env"
            path.write_text("WHATSAPP_CLOUD_APP_SECRET=test-secret\nWHATSAPP_CLOUD_PHONE_NUMBER_ID=12345\n")
            configure(root, {"WHATSAPP_CLOUD_PHONE_NUMBER_ID": "98765"})
            initial = path.read_text()
            settings = dict(line.split("=", 1) for line in initial.splitlines())
            self.assertEqual(settings["WHATSAPP_CLOUD_APP_SECRET"], "test-secret")
            self.assertEqual(settings["WHATSAPP_CLOUD_PHONE_NUMBER_ID"], "12345")
            generated = {settings[name] for name in GENERATED}
            self.assertEqual(len(generated), len(GENERATED))
            self.assertTrue(all(len(value) >= 32 for value in generated))
            configure(root, {})
            self.assertEqual(path.read_text(), initial)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
