import hmac
import http.client
import json
import os
import re
import secrets
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(url, token, body=None, *, binary=False, limit=2 * 1024 * 1024, content_type="application/json"):
    headers = {"Authorization": "Bearer " + token}
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        headers["Content-Type"] = content_type
    req = Request(url, data, headers)
    with build_opener(NoRedirect()).open(req, timeout=12) as response:
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("Upstream response exceeds limit.")
        return raw if binary else json.loads(raw)


class HermesIntentClient:
    def __init__(self, url, audit=None):
        if url != "http://hermes:8090":
            raise ValueError("Use the private Compose Hermes endpoint.")
        self.host = urlsplit(url).netloc
        self.audit = audit

    def interpret(self, text):
        result = None
        if not isinstance(text, str) or not 0 < len(text) <= 4096:
            return None
        try:
            with closing(http.client.HTTPConnection(self.host, timeout=18)) as connection:
                connection.request("POST", "/interpret", json.dumps({"text": text}).encode(),
                                   {"Content-Type": "application/json"})
                with connection.getresponse() as response:
                    if response.status == 200:
                        body = response.read(2049)
                        if len(body) <= 2048:
                            result = json.loads(body)
        except (http.client.HTTPException, OSError, ValueError, RecursionError):
            pass
        if self.audit:
            self.audit("hermes_intent", received=int(isinstance(result, dict)))
        return result if isinstance(result, dict) else None


class BelocitoClient:
    _omitted = object()

    def __init__(self, url, audit=None):
        if url != "http://hermes:8090":
            raise ValueError("Use the private Compose Hermes endpoint.")
        self.host = urlsplit(url).netloc
        self.audit = audit

    def respond(self, text, binding, profile, turn, *, session=None, retry=_omitted, private_reference=None):
        result = None
        payload = {"text": text, "binding": binding, "profile": profile, "turn": turn}
        if session is not None:
            payload["session"] = session
        if private_reference is not None:
            payload["private_reference"] = private_reference
        if retry is not self._omitted:
            if type(retry) is not bool or not isinstance(session, str) or not re.fullmatch(r"[a-f0-9]{64}", session):
                raise ValueError("A retry flag requires a boolean and a valid session.")
            payload["retry"] = retry
        try:
            with closing(http.client.HTTPConnection(self.host, timeout=36)) as conn:
                conn.request("POST", "/respond", json.dumps(payload).encode(), {"Content-Type": "application/json"})
                with conn.getresponse() as response:
                    body = response.read(32769)
                    if response.status == 200 and len(body) <= 32768:
                        value = json.loads(body)
                        if isinstance(value, dict) and set(value) == {"reply"}:
                            reply = value["reply"]
                            if isinstance(reply, str) and 0 < len(reply.strip()) <= 4096 and "\x00" not in reply:
                                result = reply.strip()
        except (http.client.HTTPException, OSError, ValueError, RecursionError):
            pass
        if self.audit:
            self.audit("belocito_reply", received=int(result is not None))
        return result


class BankAPI:
    def __init__(self, url, token, transport=request):
        self.url = url.rstrip("/")
        self.token = token
        self.transport = transport

    def state(self):
        return self.transport(self.url + "/api/state", self.token)

    def status(self, ref):
        try:
            return self.transport(self.url + "/api/operations/" + ref, self.token)
        except HTTPError as error:
            if error.code == 404:
                return None
            raise

    def propose(self, request_id, payee, amount, currency):
        return self.transport(self.url + "/api/proposals", self.token, {
            "request_id": request_id, "payee": payee, "amount": amount, "currency": currency
        })


class WhatsApp:
    def __init__(self, phone_id, token, version, transport=request, *, audit=None):
        if not re.fullmatch(r"[0-9]+", phone_id) or not re.fullmatch(r"v[0-9]+\.[0-9]+", version):
            raise ValueError("Invalid Graph API version or phone number ID.")
        self.phone_id = phone_id
        self.token = token
        self.base = "https://graph.facebook.com/" + version
        self.transport = transport
        self.audit = audit

    def verify_credentials(self, secret):
        if not self.token or not secret:
            raise ValueError("Set WHATSAPP_CLOUD_ACCESS_TOKEN and WHATSAPP_CLOUD_APP_SECRET.")
        url = f"{self.base}/{self.phone_id}?fields=id"
        proof = hmac.digest(secret.encode(), self.token.encode(), "sha256").hex()
        for target, failure in (
            (url, "Meta could not verify the access token and phone ID."),
            (url + "&appsecret_proof=" + proof, "Meta could not verify the app secret for this token."),
        ):
            try:
                result = self.transport(target, self.token)
            except HTTPError as error:
                raise ValueError(f"{failure} HTTP {error.code}.") from None
            except ValueError:
                raise ValueError(failure) from None
            if not isinstance(result, dict) or result.get("id") != self.phone_id:
                raise ValueError(failure)

    def send_message(self, body):
        url = self.base + "/" + self.phone_id + "/messages"
        if not self.audit:
            self.transport(url, self.token, body)
            return
        try:
            result = self.transport(url, self.token, body)
        except HTTPError as error:
            code = 0
            try:
                value = json.loads(error.read(4096))["error"]["code"]
                if type(value) is int and 0 <= value <= 99999999:
                    code = value
            except (ValueError, OSError, KeyError, TypeError, RecursionError):
                pass
            self.audit("meta_reply_error", http_status=error.code, graph_code=code)
            raise OSError("Meta rejected the message.") from None
        except (OSError, ValueError):
            self.audit("meta_reply_error", http_status=0, graph_code=0)
            raise OSError("Meta delivery was not confirmed.") from None
        messages = result.get("messages") if isinstance(result, dict) else None
        if not (isinstance(messages, list) and len(messages) == 1 and isinstance(messages[0], dict)
                and isinstance(messages[0].get("id"), str) and messages[0]["id"]):
            self.audit("meta_reply_error", http_status=0, graph_code=0)
            raise OSError("Meta delivery was not confirmed.")
        self.audit("meta_reply_accepted", messages=1)

    def send(self, sender, text):
        self.send_message({
            "messaging_product": "whatsapp", "to": sender, "type": "text",
            "text": {"body": text, "preview_url": False}
        })

    def send_voice(self, sender, audio):
        if not audio or len(audio) > 16 * 1024 * 1024:
            raise ValueError("Voice reply exceeds the WhatsApp media limit.")
        boundary = "voice-" + secrets.token_hex(16)
        parts = [
            'Content-Disposition: form-data; name="messaging_product"\r\n\r\nwhatsapp'.encode(),
            'Content-Disposition: form-data; name="type"\r\n\r\naudio/ogg'.encode(),
            b'Content-Disposition: form-data; name="file"; filename="reply.ogg"\r\nContent-Type: audio/ogg\r\n\r\n' + audio,
        ]
        marker = b"--" + boundary.encode()
        body = b"".join(marker + b"\r\n" + part + b"\r\n" for part in parts) + marker + b"--\r\n"
        base = self.base + "/" + self.phone_id
        result = self.transport(base + "/media", self.token, body, content_type="multipart/form-data; boundary=" + boundary)
        media_id = result.get("id")
        if not isinstance(media_id, str) or not media_id.isdigit():
            raise ValueError("Meta did not return a media ID.")
        self.send_message({
            "messaging_product": "whatsapp", "to": sender, "type": "audio", "audio": {"id": media_id, "voice": True},
        })

    def audio(self, media_id):
        info = self.transport(self.base + "/" + media_id + "?phone_number_id=" + self.phone_id, self.token)
        url = urlsplit(info["url"])
        host = url.hostname or ""
        if (url.scheme != "https" or url.username or url.password or url.port not in (443, None)
                or not (host == "lookaside.fbsbx.com" or host == "lookaside.facebook.com")
                or not str(info.get("mime_type", "")).lower().startswith("audio/ogg")):
            raise ValueError("Invalid WhatsApp voice media response.")
        return self.transport(info["url"], self.token, binary=True, limit=16 * 1024 * 1024)


class BedrockIntent:
    def __init__(self, client, model):
        self.client = client
        self.model = model

    def classify(self, content):
        try:
            response = self.client.converse(
                modelId=self.model,
                system=[{"text": "Classify this wallet query as balance, payment or help. Reply with one label."}],
                messages=[{"role": "user", "content": [{"text": content}]}],
                inferenceConfig={"maxTokens": 16},
            )
            if response.get("stopReason") != "end_turn":
                return "help"
            blocks = response["output"]["message"]["content"]
            label = blocks[0].get("text", "").strip().lower() if len(blocks) == 1 else "help"
        except Exception:
            return "help"
        return label if label in ("balance", "payment") else "help"


class Hermes:
    def __init__(self, python, source_root, bedrock_model=None, *, stt_provider="hermes"):
        if stt_provider not in ("hermes", "openai"):
            raise ValueError("Unsupported Hermes transcription provider.")
        if stt_provider == "openai" and not os.getenv("OPENAI_TRANSCRIPTION_API_KEY", "").strip():
            raise ValueError("OpenAI transcription requires OPENAI_TRANSCRIPTION_API_KEY.")
        self.python = python
        self.root = str(Path(source_root).resolve(strict=True))
        self.model = bedrock_model
        self.stt_provider = stt_provider
        self.worker = str(Path(__file__).with_name("hermes_worker.py").resolve())

    def invoke(self, action, value):
        allowed = {"HOME", "PATH", "LANG", "LC_ALL", "TMPDIR", "HERMES_HOME", "SSL_CERT_FILE", "SSL_CERT_DIR"}
        if action == "classify":
            allowed.update({
                "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE", "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE",
                "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_BEARER_TOKEN_BEDROCK",
                "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "AWS_CONTAINER_CREDENTIALS_FULL_URI",
                "AWS_CONTAINER_AUTHORIZATION_TOKEN", "AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE",
                "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_ROLE_ARN", "AWS_ROLE_SESSION_NAME",
            })
        elif action == "transcribe_openai":
            allowed.add("OPENAI_TRANSCRIPTION_API_KEY")
        else:
            allowed.update({"HERMES_LOCAL_STT_LANGUAGE", "VOICE_TOOLS_OPENAI_KEY", "GROQ_API_KEY", "HF_HOME",
                            "HF_HUB_OFFLINE", "OMP_NUM_THREADS"})
        env = {k: os.environ[k] for k in allowed if k in os.environ}
        command = [self.python, "-I", self.worker, self.root, action]
        result = subprocess.run(command, input=json.dumps(value), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                cwd=self.root, env=env, timeout=90, check=True)
        return json.loads(result.stdout)

    def transcribe(self, audio):
        with tempfile.NamedTemporaryFile(suffix=".ogg") as recording:
            recording.write(audio)
            recording.flush()
            if self.stt_provider == "openai":
                try:
                    return self.invoke("transcribe_openai", {"file": recording.name})
                except (OSError, subprocess.SubprocessError, ValueError):
                    return None
            return self.invoke("transcribe", {"file": recording.name})

    def classify(self, content):
        if self.model:
            return self.invoke("classify", {"text": content, "model": self.model})
        return "help"
