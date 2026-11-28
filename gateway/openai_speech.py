import http.client
import os
import secrets
import shutil
import subprocess
import tempfile
from urllib.error import HTTPError

from .clients import request
from .sol import decode_recording


def decode_opus(audio):
    decoder = shutil.which("opusdec")
    limiter = shutil.which("prlimit")
    if not decoder or not limiter:
        return decode_recording(audio)
    limit = 300 * 16000 * 2 * 2 + 128
    with tempfile.TemporaryFile() as wav:
        result = subprocess.run(
            [limiter, f"--fsize={limit}:{limit}", "--", decoder, "--quiet", "--rate", "16000",
             "--force-stereo", "--force-wav", "-", "-"],
            input=audio, stdout=wav, stderr=subprocess.DEVNULL, timeout=15,
            env={"PATH": os.defpath}, check=False,
        )
        if result.returncode or not 44 < os.fstat(wav.fileno()).st_size < limit:
            return None
        wav.seek(0)
        return wav.read(limit)


class OpenAIDirectTranscriber:
    def __init__(self, key, transport=request, decode=decode_opus):
        if not isinstance(key, str) or not key.strip():
            raise ValueError("OpenAI transcription requires OPENAI_TRANSCRIPTION_API_KEY.")
        self.key = key
        self.transport = transport
        self.decode = decode

    def upload(self, audio, extension):
        boundary = "voice-" + secrets.token_hex(20)
        marker = b"--" + boundary.encode("ascii")
        parts = [f'Content-Disposition: form-data; name="{name}"\r\n\r\n{value}'.encode("ascii")
                 for name, value in (("model", "gpt-transcribe"), ("languages[]", "es"), ("response_format", "json"))]
        parts.append((f'Content-Disposition: form-data; name="file"; filename="voice.{extension}"\r\n'
                      f"Content-Type: audio/{extension}\r\n\r\n").encode("ascii") + audio)
        body = b"".join(marker + b"\r\n" + part + b"\r\n" for part in parts) + marker + b"--\r\n"
        result = self.transport("https://api.openai.com/v1/audio/transcriptions", self.key, body,
                                limit=65536, content_type="multipart/form-data; boundary=" + boundary)
        text = result.get("text") if isinstance(result, dict) else None
        return text if isinstance(text, str) and len(text) <= 4096 else None

    def transcribe(self, audio):
        if not isinstance(audio, bytes) or len(audio) > 16 * 1024 * 1024 or not audio.startswith(b"OggS"):
            return None
        try:
            try:
                return self.upload(audio, "ogg")
            except HTTPError as error:
                if error.code not in (400, 415):
                    return None
            wav = self.decode(audio)
            return self.upload(wav, "wav") if wav else None
        except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError):
            return None
