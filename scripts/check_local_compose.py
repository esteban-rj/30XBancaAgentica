import hashlib
import hmac
import http.client
import json
import os
import secrets
import subprocess
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from local_webhook import ROOT, verify_endpoint


def ingress_response(method, path, body=None, headers=None):
    with closing(http.client.HTTPConnection("ingress", 8082, timeout=4)) as conn:
        conn.request(method, path, body, headers or {})
        with conn.getresponse() as response:
            return response.status, response.read(2048)


def probe_hermes():
    if os.environ.get("HERMES_INTENT_URL") != "http://hermes:8090":
        raise ValueError("The gateway is not configured to use the Compose Hermes service.")
    with closing(http.client.HTTPConnection("hermes", 8090, timeout=5)) as conn:
        conn.request("GET", "/health")
        with conn.getresponse() as response:
            if response.status != 200 or json.loads(response.read(2048)) != {"status": "ok"}:
                raise ValueError("Hermes is unavailable on the private gateway connection.")
        body = json.dumps({"text": "What is my balance?"})
        headers = {"Content-Type": "application/json"}
        conn.request("POST", "/interpret", body, headers)
        with conn.getresponse() as response:
            if response.status != 503:
                raise ValueError("Hermes must report provider unavailability without an API key.")
    if ingress_response("POST", "/interpret", body, headers)[0] != 404:
        raise ValueError("The public webhook ingress exposed the Hermes endpoint.")


def hermes_provider_contract():
    import httpx
    from agent.auxiliary_client import call_llm
    from gateway.hermes_intent_service import InterpretationUnavailable, interpret

    if not callable(call_llm) or os.getenv("OPENAI_API_KEY"):
        raise ValueError("Use the real Hermes runtime with empty provider credentials for this test.")
    key = "synthetic-openai-credential"
    model = "gpt-5.4-mini"
    message = "Mi saldo de bitcoin"
    intent = {"action": "asset_balance", "currency": "BTC", "reference": None, "language": "es"}
    chunk = {"id": "synthetic", "object": "chat.completion.chunk", "created": 1, "model": model,
             "choices": [{"index": 0, "delta": {"content": json.dumps(intent)}, "finish_reason": "stop"}]}
    stream = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
    requests = []

    def transport(_transport, request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(200, content=stream, headers={"Content-Type": "text/event-stream"})
        return httpx.Response(401, json={"error": {"message": "Synthetic credential rejected"}})

    with patch.dict(os.environ, {"OPENAI_API_KEY": key, "HERMES_OPENAI_MODEL": model}), \
            patch.object(httpx.HTTPTransport, "handle_request", transport):
        try:
            result = interpret(message)
        except InterpretationUnavailable as error:
            detail = f"Hermes rejected the synthetic success response after {len(requests)} requests."
            raise ValueError(detail) from error.__context__
        if result != intent:
            raise ValueError("Hermes did not decode the streamed synthetic intent.")
        try:
            interpret(message)
        except InterpretationUnavailable:
            pass
        else:
            raise ValueError("Hermes must report unavailability after a provider denial.")
    if len(requests) != 2:
        raise ValueError("Expected one OpenAI request per interpretation.")
    for request in requests:
        body = json.loads(request.content)
        schema = body["response_format"]["json_schema"]
        if (request.method != "POST" or str(request.url) != "https://api.openai.com/v1/chat/completions"
                or request.headers.get("Authorization") != "Bearer " + key or body["model"] != model
                or body.get("stream") is not True or body.get("store") is not False or body.get("tools")
                or body.get("max_completion_tokens") != 180 or body["messages"][-1] != {"role": "user", "content": message}
                or body["response_format"]["type"] != "json_schema" or schema["strict"] is not True
                or set(schema["schema"]["properties"]) != set(intent)):
            raise ValueError("Unexpected request from Hermes to the OpenAI transport.")


def probe():
    phone = os.environ["WHATSAPP_CLOUD_PHONE_NUMBER_ID"]
    body = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [
        {"field": "messages", "value": {"metadata": {"phone_number_id": phone}, "messages": []}}]}]})
    secret = os.environ["WHATSAPP_CLOUD_APP_SECRET"].encode()
    signature = "sha256=" + hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()
    deadline = time.monotonic() + 15
    while True:
        try:
            verify_endpoint(ingress_response, os.environ["WHATSAPP_CLOUD_VERIFY_TOKEN"], (body, signature))
            probe_hermes()
            return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.25)


def main():
    project = "banca-smoke-" + secrets.token_hex(8)
    app_image = project + ":local"
    hermes_image = project + ":hermes"
    env = {key: value for key, value in os.environ.items()
           if key.startswith(("DOCKER_", "BUILDKIT_")) or key in ("PATH", "HOME", "TMPDIR", "XDG_RUNTIME_DIR")}
    env.update(BANK_OWNER_SECRET=secrets.token_urlsafe(32), BANK_SERVICE_TOKEN=secrets.token_urlsafe(32),
               WHATSAPP_CLOUD_VERIFY_TOKEN=secrets.token_urlsafe(32), WHATSAPP_CLOUD_APP_SECRET=secrets.token_hex(16),
               WHATSAPP_CLOUD_PHONE_NUMBER_ID="12345", WHATSAPP_GRAPH_VERSION="v25.0",
               WHATSAPP_CLOUD_ACCESS_TOKEN="synthetic", GATEWAY_STT_PROVIDER="off")
    with tempfile.TemporaryDirectory() as tmp:
        override = Path(tmp) / "isolated.yaml"
        override.write_text(f"""services:
  payments:
    image: {app_image}
    ports: !reset []
  gateway:
    image: {app_image}
    ports: !reset []
    volumes: [./scripts:/checks:ro]
  hermes:
    image: {hermes_image}
    pull_policy: never
    environment:
      OPENAI_API_KEY: ""
    volumes: [./scripts:/checks:ro]
networks:
  wallet: {{internal: true}}
  connector: {{internal: true}}
  edge: {{internal: true}}
  model_egress: {{internal: true}}
""")
        compose = ["docker", "compose", "--env-file", os.devnull, "-p", project,
                   "-f", str(ROOT / "compose.yaml"), "-f", str(override)]

        def run(*args):
            subprocess.run([*compose, *args], cwd=ROOT, env=env, check=True)

        try:
            run("build", "payments", "hermes")
            run("up", "--detach", "--no-build", "--wait", "--wait-timeout", "120", "hermes", "ingress")
            run("exec", "-T", "hermes", "python", "-B", "-c", "import sys; sys.path.insert(0,'/checks'); "
                "from check_local_compose import hermes_provider_contract; hermes_provider_contract()")
            run("exec", "-T", "payments", "python", "-c", "import json,urllib.request; "
                "data=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=4)); "
                "assert data == {'status':'ok','mode':'simulator'}")
            run("exec", "-T", "gateway", "python", "-B", "-c", "import sys; sys.path.insert(0,'/checks'); "
                "from check_local_compose import probe; probe()")
        finally:
            run("down", "--volumes", "--timeout", "3")
            subprocess.run(["docker", "image", "rm", app_image, hermes_image], cwd=ROOT, env=env,
                           stdout=subprocess.DEVNULL, check=False)
    print("Compose payments, private Hermes and webhook ingress checks passed.")


if __name__ == "__main__":
    main()
