import hashlib
import io
import os
import subprocess
import wave


VOICE_FILTER = {"country": "CO", "gender": "female", "age": "middle_aged"}


def configure_sol(stack, *, timeout):
    key = os.getenv("SOL_API_KEY", "").strip()
    if not key:
        raise ValueError("Sol speech requires SOL_API_KEY.")
    from buildsol import Sol

    return stack.enter_context(Sol(api_key=key, timeout=timeout, max_retries=0))


def configured_tts_provider():
    provider = os.getenv("GATEWAY_TTS_PROVIDER") or "off"
    if provider not in ("off", "sol"):
        raise ValueError("Unsupported gateway text-to-speech provider.")
    return provider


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
                file=("voice.wav", wav, "audio/wav"), model="sol-transcribe-v1", idempotency_key=key,
            )
        except Exception as error:
            raise OSError("Speech transcription request failed.") from error
        return result["text"]


class SolSpeaker:
    def __init__(self, client, voice_id=None):
        self.client = client
        self.voice_id = voice_id.strip() if voice_id else None
        self.selected_voice_id = None

    def select_voice(self):
        if self.selected_voice_id is not None:
            return self.selected_voice_id
        voices = self.client.voices.list(**VOICE_FILTER, timeout=10)["voices"]
        for voice in voices:
            voice_id = voice.get("id")
            if (voice.get("kind") == "preset" and voice.get("country") == "CO" and voice.get("gender") == "female"
                    and voice.get("age_group") == "middle_aged" and isinstance(voice_id, str) and voice_id
                    and (not self.voice_id or self.voice_id == voice_id)):
                self.selected_voice_id = voice_id
                return voice_id
        raise ValueError("Sol has no matching adult female Colombian preset.")

    def synthesize(self, text):
        try:
            voice_id = self.select_voice()
            wav = self.client.speech.create(text=text, voice_id=voice_id, output_format="wav", timeout=15).content
            if not 0 < len(wav) <= 25 * 1024 * 1024:
                raise ValueError("Invalid speech response size.")
            result = subprocess.run(
                ["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "pipe", "-f", "wav", "-i", "pipe:0",
                 "-map", "0:a:0", "-ac", "1", "-ar", "48000", "-codec:a", "libopus", "-b:a", "24k",
                 "-t", "300", "-f", "ogg", "pipe:1"],
                input=wav, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
                env={"PATH": os.environ.get("PATH", os.defpath)}, check=True,
            )
        except Exception as error:
            raise OSError("Voice reply synthesis failed.") from error
        if not result.stdout.startswith(b"OggS"):
            raise OSError("Voice reply conversion failed.")
        return result.stdout
