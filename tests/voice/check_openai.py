import os
import runpy
import socket
import sys
import tempfile
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import Mock, patch


FIXTURE = Path(__file__).resolve().with_name("saldo.ogg")
KEY = "synthetic-transcription-test"
UNRELATED = ("OPENAI_API_KEY", "VOICE_TOOLS_OPENAI_KEY", "BANK_OWNER_SECRET", "BELO_ACCESS_TOKEN")


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def verify_request(request, audio, converted):
    require(request.method == "POST" and str(request.url) == "https://api.openai.com/v1/audio/transcriptions",
            "Unexpected transcription endpoint.")
    require(request.headers.get("Authorization") == "Bearer " + KEY, "Wrong credential source.")
    header = ("Content-Type: " + request.headers["Content-Type"] + "\r\n\r\n").encode("ascii")
    envelope = BytesParser(policy=policy.default).parsebytes(header + request.read())
    require(envelope.get_content_type() == "multipart/form-data", "Expected multipart audio.")
    fields = {}
    for part in envelope.iter_parts():
        name = part.get_param("name", header="Content-Disposition")
        require(name not in fields, "Duplicate multipart field.")
        fields[name] = part
    require(set(fields) == {"file", "model", "response_format", "languages[]"}, "Unexpected multipart fields.")
    for name, value in (("model", "gpt-transcribe"), ("response_format", "json"), ("languages[]", "es")):
        require(fields[name].get_payload(decode=True) == value.encode(), "Invalid transcription parameter: " + name)
    payload = fields["file"].get_payload(decode=True)
    if converted:
        require(fields["file"].get_filename().endswith(".m4a") and payload[4:8] == b"ftyp",
                "Expected a transcoded M4A retry.")
    else:
        require(fields["file"].get_filename().endswith(".ogg") and payload == audio, "Expected the synthetic OGG fixture.")


def intercepted_worker():
    import httpx

    launcher = Path(sys.argv[0])
    scenario = launcher.stem
    require(sys.argv[2:] == ["transcribe_openai"], "Gateway selected the wrong provider action.")
    require(os.environ.get("OPENAI_TRANSCRIPTION_API_KEY") == KEY and not any(k in os.environ for k in UNRELATED),
            "Unrelated credentials were forwarded to the worker.")
    audio = FIXTURE.read_bytes()
    errors = []
    requests = []

    def transport(_transport, request):
        requests.append(request.method)
        try:
            verify_request(request, audio, converted=scenario == "container_retry" and len(requests) == 2)
        except Exception as error:
            errors.append(error)
            raise
        if scenario == "unauthorized":
            return httpx.Response(401, json={"error": {"message": "Fixture access denied"}})
        if scenario == "container_retry" and len(requests) == 1:
            return httpx.Response(400, json={"error": {"message": "Unsupported audio container"}})
        return httpx.Response(200, json={"text": "saldo"})

    with patch.object(httpx.HTTPTransport, "handle_request", transport), \
            patch.object(socket.socket, "connect", side_effect=AssertionError("External networking is disabled.")):
        runpy.run_path(str(launcher.with_name("production_worker.py")), run_name="__main__")
    if errors:
        raise errors[0]
    require(len(requests) == (2 if scenario == "container_retry" else 1), "Unexpected provider request count.")
    launcher.with_suffix(".verified").touch(exist_ok=False)


def smoke():
    from gateway.channel import Channel
    from gateway.store import Ledger
    from gateway.clients import Hermes

    sender = "573000000000"
    connector = Mock(spec_set=["read"])
    connector.read.return_value = [{"currency": "USDT", "amount": "5.25"}]
    binding = "a" * 64
    whatsapp = Mock(spec_set=["audio", "send"])
    whatsapp.audio.return_value = FIXTURE.read_bytes()
    env = {name: "unused-test-credential" for name in UNRELATED}
    env["OPENAI_TRANSCRIPTION_API_KEY"] = KEY

    with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, env):
        hermes = Hermes(os.environ["HERMES_PYTHON"], os.environ["HERMES_SOURCE_ROOT"], stt_provider="openai")
        root = Path(directory)
        (root / "production_worker.py").symlink_to(Path(hermes.worker).resolve())
        bindings = Ledger(str(root / "bindings.sqlite"))
        channel = Channel(bindings, whatsapp, transcriber=hermes, connector=connector)

        def voice(message):
            channel.handle({"from": sender, "id": message, "type": "audio",
                            "audio": {"id": "8101", "mime_type": "audio/ogg; codecs=opus"}})

        voice("unpaired")
        whatsapp.audio.assert_not_called()
        connector.read.assert_not_called()
        code = bindings.invite(sender)
        channel.handle({"from": sender, "id": "pair", "type": "text", "text": {"body": "vincula " + code}})
        channel.handle({"from": sender, "id": "connect", "type": "text", "text": {"body": "conecta belo " + binding}})
        for scenario in ("success", "container_retry", "unauthorized"):
            launcher = root / (scenario + ".py")
            launcher.symlink_to(Path(__file__).resolve())
            hermes.worker = str(launcher)
            whatsapp.send.reset_mock()
            connector.read.reset_mock()
            voice(scenario)
            require(launcher.with_suffix(".verified").is_file(), "Worker contract failed: " + scenario)
            require(whatsapp.send.call_count == 1, "The sender must receive one reply.")
            recipient, text = whatsapp.send.call_args.args
            require(recipient == sender, "Unexpected message recipient.")
            if scenario == "unauthorized":
                connector.read.assert_not_called()
                require(bool(text) and "5.25" not in text, "Provider failure exposed the balance.")
            else:
                connector.read.assert_called_once_with(sender, binding)
                require("USDT 5.25" in text, "Expected the linked account balance.")
    print("OpenAI transcription request, retry and denial contracts passed offline.")


if __name__ == "__main__":
    if len(sys.argv) == 3:
        intercepted_worker()
    else:
        smoke()
