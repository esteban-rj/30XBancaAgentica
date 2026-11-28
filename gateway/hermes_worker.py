import contextlib
import json
import logging
import os
import sys


def main():
    root, action = sys.argv[1:]
    sys.path.insert(0, root)
    data = json.load(sys.stdin)
    with contextlib.redirect_stdout(sys.stderr):
        if action == "transcribe":
            from tools.transcription_tools import transcribe_audio

            response = transcribe_audio(data["file"])
            answer = response.get("transcript") if response.get("success") else None
        elif action == "transcribe_openai":
            logging.disable(logging.CRITICAL)
            from tools.transcription_cloud import _transcribe_openai

            response = _transcribe_openai(
                data["file"], "gpt-transcribe", api_key=os.environ["OPENAI_TRANSCRIPTION_API_KEY"],
                base_url="https://api.openai.com/v1", language="es",
            )
            answer = response.get("transcript") if response.get("success") and response.get("provider") == "openai" else None
        elif action == "classify":
            from agent.auxiliary_client import call_llm

            response = call_llm(
                provider="bedrock", model=data["model"], tools=[], timeout=30,
                messages=[
                    {"role": "system", "content": "Classify this wallet query as balance, payment or help. Reply only with one label."},
                    {"role": "user", "content": data["text"]},
                ],
            )
            answer = response.choices[0].message.content.strip().lower()
            if answer not in ("payment", "balance"):
                answer = "help"
        else:
            raise ValueError("Unknown Hermes task.")
    print(json.dumps(answer))


if __name__ == "__main__":
    main()
