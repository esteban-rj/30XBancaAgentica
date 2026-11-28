import hashlib
import io
import os
import subprocess
import wave


def decode_recording(audio):
    result = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-protocol_whitelist", "pipe",
         "-f", "ogg", "-i", "pipe:0", "-map", "0:a:0", "-t", "301", "-ac", "1", "-ar", "16000",
         "-f", "s16le", "pipe:1"],
        input=audio, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=30, env={"PATH": os.environ.get("PATH", os.defpath)},
    )
    pcm = result.stdout
    if result.returncode or not 0 < len(pcm) <= 300 * 16000 * 2:
        return None
    stream = io.BytesIO()
    with wave.open(stream, "wb") as output:
        output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        output.writeframes(pcm)
    return stream.getvalue()


class SolTranscriber:
    def __init__(self, client, decode=decode_recording):
        self.client = client
        self.decode = decode

    def transcribe(self, audio):
        wav = self.decode(audio)
        if not wav:
            return ""
        key = hashlib.sha256(b"sol-transcribe-v1\0" + wav).hexdigest()
        try:
            result = self.client.transcriptions.create(
                file=("voice.wav", wav, "audio/wav"), idempotency_key=key,
            )
        except Exception as error:
            raise OSError("Speech transcription request failed.") from error
        return result["text"]
