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

from local_webhook import ROOT, verify_endpoint


def ingress_response(method, path, body=None, headers=None):
    with closing(http.client.HTTPConnection("ingress", 8082, timeout=4)) as conn:
        conn.request(method, path, body, headers or {})
        with conn.getresponse() as response:
            return response.status, response.read(2048)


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
            return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.25)


def main():
    project = "banca-smoke-" + secrets.token_hex(8)
    tag = project + ":local"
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
    image: {tag}
    ports: !reset []
  gateway:
    image: {tag}
    ports: !reset []
    volumes: [./scripts:/checks:ro]
networks:
  wallet: {{internal: true}}
  connector: {{internal: true}}
  edge: {{internal: true}}
""")
        compose = ["docker", "compose", "--env-file", os.devnull, "-p", project,
                   "-f", str(ROOT / "compose.yaml"), "-f", str(override)]

        def run(*args):
            subprocess.run([*compose, *args], cwd=ROOT, env=env, check=True)

        try:
            run("build", "payments")
            run("up", "--detach", "--no-build", "--wait", "--wait-timeout", "90", "ingress")
            run("exec", "-T", "payments", "python", "-c", "import json,urllib.request; "
                "data=json.load(urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=4)); "
                "assert data == {'status':'ok','mode':'simulator'}")
            run("exec", "-T", "gateway", "python", "-B", "-c", "import sys; sys.path.insert(0,'/checks'); "
                "from check_local_compose import probe; probe()")
        finally:
            run("down", "--volumes", "--timeout", "3")
            subprocess.run(["docker", "image", "rm", tag], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, check=False)
    print("Compose payments health and webhook ingress checks passed.")


if __name__ == "__main__":
    main()
