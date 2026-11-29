import hashlib
import hmac
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import Mock

from gateway.channel import Channel, Webhook
from gateway.store import Ledger
from gateway.clients import Hermes, WhatsApp


def main():
    sender, phone = "573000000000", "8100"
    media_url = "https://lookaside.fbsbx.com/fixture/"
    spoken = Path(__file__).with_name("saldo.ogg").read_bytes()
    silent = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", "pipe:0", "-af", "volume=0", "-c:a", "libopus",
         "-application", "voip", "-f", "ogg", "pipe:1"], input=spoken, capture_output=True, check=True, timeout=10,
    ).stdout
    recordings = {"8101": spoken, "8102": silent}
    replies = []

    def graph(url, token, body=None, **options):
        for media, recording in recordings.items():
            if url.endswith("/" + media + "?phone_number_id=" + phone):
                return {"url": media_url + media, "mime_type": "audio/ogg"}
            if url == media_url + media and options.get("binary"):
                return recording
        if url.endswith("/" + phone + "/messages") and body["to"] == sender:
            replies.append(body["text"]["body"])
            return {}
        raise AssertionError("Unexpected WhatsApp request.")

    connector = Mock()
    connector.read.return_value = [{"currency": "USDT", "amount": "5.25"}]
    binding = "a" * 64
    whatsapp = WhatsApp(phone, "fixture", "v25.0", graph)
    hermes = Hermes(os.environ["HERMES_PYTHON"], os.environ["HERMES_SOURCE_ROOT"])
    with tempfile.TemporaryDirectory() as directory:
        bindings = Ledger(str(Path(directory) / "bindings.sqlite"))
        channel = Channel(bindings, whatsapp, transcriber=hermes, connector=connector)
        webhook = Webhook("fixture", "fixture", phone, channel)

        def deliver(message_id, kind, data):
            event = {"id": message_id, "from": sender, "type": kind, kind: data}
            body = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{
                "field": "messages", "value": {"metadata": {"phone_number_id": phone}, "messages": [event]}
            }]}]}).encode()
            signature = "sha256=" + hmac.new(b"fixture", body, hashlib.sha256).hexdigest()
            if webhook.receive(body, signature)[0] != 200:
                raise AssertionError("Synthetic webhook was rejected.")

        deliver("wamid.pair", "text", {"body": "vincula " + bindings.invite(sender)})
        deliver("wamid.connect", "text", {"body": "conecta belo " + binding})

        def deliver_voice(label, media):
            start = time.monotonic()
            deliver("wamid." + label, "audio", {"id": media, "mime_type": "audio/ogg; codecs=opus"})
            elapsed = time.monotonic() - start
            print(f"{label} voice note completed in {elapsed:.2f} seconds.")
            if elapsed >= 30:
                raise AssertionError("Voice processing exceeded the 30-second gateway request budget.")

        deliver_voice("Spanish", "8101")
        connector.read.assert_called_once_with(sender, binding)
        expected = "Saldo de tu cuenta de belo:\nUSDT 5.25"
        if len(replies) != 3 or replies[-1] != expected:
            raise AssertionError("The Spanish voice note did not produce the linked account balance.")
        deliver_voice("Silent", "8102")
        connector.read.assert_called_once_with(sender, binding)
        if len(replies) != 4 or not replies[-1] or replies[-1] == expected:
            raise AssertionError("A silent voice note produced a balance or did not receive a reply.")
    print("Spanish voice balance and silence smoke tests passed.")


if __name__ == "__main__":
    main()
