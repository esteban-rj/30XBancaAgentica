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
from unittest.mock import Mock, patch

from local_webhook import ROOT, verify_endpoint


def ingress_response(method, path, body=None, headers=None):
    with closing(http.client.HTTPConnection("ingress", 8082, timeout=4)) as conn:
        conn.request(method, path, body, headers or {})
        with conn.getresponse() as response:
            return response.status, response.read(2048)


def probe_hermes():
    if os.environ.get("HERMES_AGENT_URL") != "http://hermes:8090":
        raise ValueError("The gateway is not configured to use the Compose Hermes service.")
    with closing(http.client.HTTPConnection("hermes", 8090, timeout=5)) as conn:
        conn.request("GET", "/health")
        with conn.getresponse() as response:
            if response.status != 200 or json.loads(response.read(2048)) != {"status": "ok"}:
                raise ValueError("Hermes is unavailable on the private gateway connection.")
        body = json.dumps({"text": "What is my balance?", "binding": "", "profile": "1" * 64, "turn": "2" * 64})
        headers = {"Content-Type": "application/json"}
        conn.request("POST", "/respond", body, headers)
        with conn.getresponse() as response:
            if response.status != 503:
                raise ValueError("Hermes must report provider unavailability without an API key.")
    for path in ("/respond", "/interpret", "/income-notification", "/whatsapp/agent/linked-balances"):
        if ingress_response("POST", path, body, headers)[0] != 404:
            raise ValueError("The public webhook ingress exposed a private agent endpoint.")


def hermes_provider_contract():
    import httpx
    from gateway.belocito import respond
    from gateway.belocito_memory import FinancialMemory
    from gateway.hermes_intent_service import InterpretationUnavailable, interpret

    key = "synthetic-openai-credential"
    model = "gpt-6.1-terra"
    if os.getenv("OPENAI_API_KEY") or os.getenv("HERMES_OPENAI_MODEL", model) != model:
        raise ValueError("Run the isolated Hermes smoke test with Terra and empty provider credentials.")
    message = "Remember rent 12 USD monthly"
    profile, turn = "1" * 64, "2" * 64
    fields = {"label": "rent", "amount": "12", "currency": "USD", "recurrence": "monthly"}
    tool = {"id": "call_smoke", "type": "function",
            "function": {"name": "save_obligation", "arguments": json.dumps(fields)}}
    answer = "I saved your monthly rent obligation."
    first_message = "I am comparing plans Cedar and Maple."
    first_answer = "We can compare those two plans."
    followup_message = "What was the second one called?"
    asset_request = "Wie stehe ich bei Ether und Solana?"
    asset_tool = {"id": "selected_assets", "type": "function", "function": {"name": "belo_get_balances",
                  "arguments": json.dumps({"scope": "assets", "assets": ["ETH", "SOL"]})}}
    intent_message = "Mi saldo de bitcoin"
    intent = {"action": "asset_balance", "currency": "BTC", "reference": None, "language": "es"}

    def stream(delta, reason):
        chunk = {"id": "synthetic", "object": "chat.completion.chunk", "created": 1, "model": model,
                 "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())

    responses = iter([stream({"tool_calls": [{**tool, "index": 0}]}, "tool_calls"),
                      stream({"content": answer}, "stop"), stream({"content": json.dumps(intent)}, "stop"),
                      httpx.Response(401, json={"error": {"message": "Synthetic credential rejected"}}),
                      stream({"content": first_answer}, "stop"), stream({"content": "Maple."}, "stop"),
                      stream({"tool_calls": [{**asset_tool, "index": 0}]}, "tool_calls")])
    requests = []

    def transport(_transport, request):
        body = json.loads(request.content)
        if (request.method != "POST" or str(request.url) != "https://api.openai.com/v1/chat/completions"
                or request.headers.get("Authorization") != "Bearer " + key or body.get("model") != model
                or body.get("stream") is not True or body.get("store") is not False):
            raise ValueError("Unexpected model, credential, or transport settings for Hermes.")
        requests.append(body)
        if any(m.get("content") == asset_request for m in body["messages"]) and body["messages"][-1]["role"] == "tool":
            evidence = json.loads(body["messages"][-1]["content"])
            return stream({"content": evidence["display"]}, "stop")
        return next(responses)

    with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {
            "OPENAI_API_KEY": key, "HERMES_OPENAI_MODEL": model, "BELOCITO_DB": str(Path(directory) / "memory.sqlite3")}), \
            patch.object(httpx.HTTPTransport, "handle_request", transport):
        if respond(message, "", profile, turn) != answer or len(requests) != 2:
            raise ValueError("Hermes did not use a tool and return its final reply.")
        initial, follow_up = requests
        functions = {spec["function"]["name"] for spec in initial.get("tools", [])}
        if ("save_obligation" not in functions or "belo_get_balances" in functions
                or initial["messages"][-1] != {"role": "user", "content": message}
                or initial.get("parallel_tool_calls") is not False):
            raise ValueError("Hermes advertised an unexpected set of capabilities for this unlinked request.")
        assistant, result = follow_up["messages"][-2:]
        if (assistant.get("role") != "assistant" or assistant.get("tool_calls") != [tool]
                or result.get("role") != "tool" or result.get("tool_call_id") != tool["id"]):
            raise ValueError("Hermes did not correlate the memory result with the provider tool call.")
        saved = json.loads(result["content"])
        memory = FinancialMemory(profile, turn)
        rows = memory.call("list_obligations", {})["obligations"]
        if (saved.get("saved") is not True or not saved.get("id")
                or rows != [{**fields, "due_date": None, "id": saved["id"]}]):
            raise ValueError("The provider did not receive the result of the real isolated financial memory tool.")

        if interpret(intent_message) != intent:
            raise ValueError("Hermes did not decode the streamed synthetic intent.")
        try:
            interpret(intent_message)
        except InterpretationUnavailable:
            pass
        else:
            raise ValueError("Hermes must report unavailability after a provider denial.")
        if (respond(first_message, "", profile, "3" * 64, session="a" * 64) != first_answer
                or respond(followup_message, "", profile, "4" * 64, session="a" * 64) != "Maple."):
            raise ValueError("Hermes did not complete a two-turn conversation.")
        history = [
            {"role": "user", "content": first_message},
            {"role": "assistant", "content": first_answer},
            {"role": "user", "content": followup_message},
        ]
        if [m for m in requests[-1]["messages"] if m["role"] != "system"] != history:
            raise ValueError("The model did not receive the previous exchange with the current request.")
        account = Mock()
        account.tools.return_value = [{"name": "belo_get_balances", "description": "Read balances",
                                       "inputSchema": {"type": "object", "properties": {}}}]
        account.call.return_value = {"balances": [{"currency": "ETH", "amount": "1.23457"},
                                                 {"currency": "BTC", "amount": "3.98765"},
                                                 {"currency": "SOL", "amount": "8.12345"}]}
        reply = respond(asset_request, "b" * 64, profile, "5" * 64, belo=account)
        account.call.assert_called_once_with("belo_get_balances", {})
        if ("ETH 1.23457" not in reply or "SOL 8.12345" not in reply or "BTC" in reply
                or any(row["amount"] in json.dumps(requests[-2:]) for row in account.call.return_value["balances"])):
            raise ValueError("Hermes must render only the selected assets locally and keep provider amounts out of Terra.")
    if len(requests) != 8:
        raise ValueError("Unexpected number of model requests from the agent and intent classifier.")
    for body in requests[2:4]:
        schema = body["response_format"]["json_schema"]
        if (body.get("tools") or body.get("max_completion_tokens") != 180
                or body["messages"][-1] != {"role": "user", "content": intent_message}
                or body["response_format"]["type"] != "json_schema" or schema["strict"] is not True
                or set(schema["schema"]["properties"]) != set(intent)):
            raise ValueError("Unexpected legacy structured intent request.")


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
    project = "banca-staging-smoke-" + secrets.token_hex(8)
    app_image = project + ":local"
    hermes_image = project + ":hermes"
    env = {key: value for key, value in os.environ.items()
           if key.startswith(("DOCKER_", "BUILDKIT_")) or key in ("PATH", "HOME", "TMPDIR", "XDG_RUNTIME_DIR")}
    env.update(BANK_OWNER_SECRET=secrets.token_urlsafe(32),
               WHATSAPP_CLOUD_VERIFY_TOKEN=secrets.token_urlsafe(32), WHATSAPP_CLOUD_APP_SECRET=secrets.token_hex(16),
               WHATSAPP_CLOUD_PHONE_NUMBER_ID="12345", WHATSAPP_GRAPH_VERSION="v25.0",
               WHATSAPP_CLOUD_ACCESS_TOKEN="synthetic", GATEWAY_STT_PROVIDER="off")
    with tempfile.TemporaryDirectory() as tmp:
        override = Path(tmp) / "isolated.yaml"
        override.write_text(f"""services:
  payments:
    image: {app_image}
    ports: !override ["127.0.0.1::8080"]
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
            run("up", "--detach", "--no-build", "--wait", "--wait-timeout", "120", "payments", "hermes", "ingress")
            published = subprocess.check_output([*compose, "port", "payments", "8080"], cwd=ROOT, env=env,
                                                text=True).strip()
            address, port = published.rsplit(":", 1)
            if address != "127.0.0.1":
                raise ValueError("The owner UI requires a Mac loopback port.")
            with closing(http.client.HTTPConnection(address, int(port), timeout=4)) as client:
                client.request("GET", "/api/session", headers={"Host": "127.0.0.1:8080"})
                with client.getresponse() as response:
                    if response.status != 401:
                        raise ValueError("The owner UI must be reachable on loopback and require a sign-in.")
            run("exec", "-T", "hermes", "python", "-B", "-c", "import sys; sys.path.insert(0,'/checks'); "
                "from check_local_compose import hermes_provider_contract; hermes_provider_contract()")
            run("exec", "-T", "payments", "python", "-c", "import json,urllib.request; "
                "data=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=4)); "
                "assert data == {'status':'ok'}")
            run("exec", "-T", "gateway", "python", "-B", "-c", "import sys; sys.path.insert(0,'/checks'); "
                "from check_local_compose import probe; probe()")
        finally:
            run("down", "--volumes", "--timeout", "3")
            subprocess.run(["docker", "image", "rm", app_image, hermes_image], cwd=ROOT, env=env,
                           stdout=subprocess.DEVNULL, check=False)
    print("Compose payments, private Hermes and webhook ingress checks passed.")


if __name__ == "__main__":
    main()
