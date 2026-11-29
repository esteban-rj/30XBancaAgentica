import argparse
import http.client
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from local_setup import ROOT, configure


STAGING_KEYS = ("STAGING_OWNER_SECRET", "STAGING_MCP_TOKEN", "STAGING_MCP_SOL_TOKEN")


def setup(environment):
    if environment == "production":
        configure(ROOT, {})
        print("Production settings are in .env.")
        return
    path = ROOT / ".env.staging"
    try:
        with open(path, "x", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            for key in STAGING_KEYS:
                file.write(f"{key}={secrets.token_urlsafe(36)}\n")
            file.write("STAGING_TELEGRAM_BOT_TOKEN=\n")
    except FileExistsError:
        if path.is_symlink() or not path.is_file():
            raise SystemExit("Use a regular private .env.staging file.")
    print("Use .env.staging for the staging owner key and dedicated Telegram token.")


def configured(path, name):
    if name in os.environ:
        return bool(os.environ[name].strip())
    if path.exists():
        for line in path.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == name:
                return bool(value.strip().strip("'\""))
    return False


def compose(environment):
    staging = environment == "staging"
    command = ["docker", "compose"]
    if (ROOT / ".env").is_file():
        command += ["--env-file", str(ROOT / ".env")]
    if staging:
        command += ["--env-file", str(ROOT / ".env.staging")]
    return command + ["-p", "banca-30x-staging" if staging else "banca-30x-local",
                      "-f", str(ROOT / ("compose.staging.yaml" if staging else "compose.yaml"))]


def verify_owner_page(address):
    host, separator, port = address.strip().rpartition(":")
    if host != "127.0.0.1" or not separator or not port.isdecimal():
        raise RuntimeError("The staging dashboard must publish a loopback port.")
    deadline = time.monotonic() + 15
    while True:
        try:
            with closing(http.client.HTTPConnection(host, int(port), timeout=3)) as connection:
                connection.request("GET", "/", headers={"Host": "127.0.0.1:18080"})
                with connection.getresponse() as response:
                    if response.status != 200 or b'src="/dashboard.js"' not in response.read(32768):
                        raise RuntimeError("The published owner port did not serve the dashboard.")
            return
        except (OSError, http.client.HTTPException):
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)


def staging_checks():
    project = "banca-staging-test-" + secrets.token_hex(6)
    env = {key: value for key, value in os.environ.items()
           if key.startswith(("DOCKER_", "BUILDKIT_")) or key in ("PATH", "HOME", "TMPDIR", "XDG_RUNTIME_DIR")}
    env.update({k: secrets.token_urlsafe(32) for k in STAGING_KEYS})
    env.update(STAGING_TEST_RUN="1", STAGING_ANALYTICS_REFRESH_SECONDS="3")
    with tempfile.TemporaryDirectory() as directory:
        isolation = Path(directory) / "offline.yaml"
        isolation.write_text("services:\n  payments:\n    ports: !override ['127.0.0.1::8080']\nnetworks:\n  model_egress: {internal: true}\n  telegram_egress: {internal: true}\n  market_egress: {internal: true}\n")
        command = ["docker", "compose", "--env-file", os.devnull, "-p", project,
                   "-f", str(ROOT / "compose.staging.yaml"), "-f", str(isolation), "--profile", "checks"]

        def run(*args, **kwargs):
            return subprocess.run([*command, *args], cwd=ROOT, env=env, check=True, **kwargs)
        try:
            run("build", "provider", "hermes")
            run("up", "-d", "--no-build", "--wait", "--wait-timeout", "120", "provider", "hermes", "analytics", "payments")
            verify_owner_page(run("port", "payments", "8080", capture_output=True, text=True).stdout)
            run("run", "--rm", "--no-deps", "checks", "python", "-m", "unittest", "discover", "-s", "/checks")
            run("run", "--rm", "--no-deps", "checks")
            with (ROOT / "tests/staging/hermes_scenario.py").open("rb") as script:
                run("exec", "-T", "-e", "STAGING_TEST_RUN=1", "hermes", "python", "-", stdin=script)
        finally:
            subprocess.run([*command, "down", "--volumes", "--timeout", "3"], cwd=ROOT, env=env, check=False)
            subprocess.run(["docker", "image", "rm", project + "-app:dev", project + "-hermes:dev"], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def main():
    parser = argparse.ArgumentParser(description="Run a local Ana de Belo environment.")
    parser.add_argument("environment", choices=("production", "staging"))
    parser.add_argument("action", choices=("setup", "up", "status", "stop", "link", "account", "test"))
    parser.add_argument("value", nargs="?")
    args = parser.parse_args()
    if args.action == "link":
        if not args.value or not re.fullmatch(r"[1-9][0-9]{0,15}", args.value):
            parser.error("link needs the positive Telegram user ID shown by the bot.")
    elif args.action == "account":
        if args.environment != "staging" or args.value not in ("luna", "sol"):
            parser.error("account selects luna or sol in staging.")
    elif args.value:
        parser.error("An additional value is used only with link or account.")
    if args.action == "test":
        if args.environment != "staging":
            parser.error("Integration tests run only in disposable staging.")
        return staging_checks()
    if args.action == "setup":
        return setup(args.environment)
    base = compose(args.environment)
    staging = args.environment == "staging"
    token = "STAGING_TELEGRAM_BOT_TOKEN" if staging else "TELEGRAM_BOT_TOKEN"
    has_telegram = configured(ROOT / (".env.staging" if staging else ".env"), token)
    if has_telegram:
        base += ["--profile", "telegram"]
    if args.action == "up":
        build = ["provider", "hermes"] if staging else ["payments", "hermes"] + (["telegram"] if has_telegram else [])
        subprocess.run([*base, "build", *build], cwd=ROOT, check=True)
        operation = ["up", "-d", "--no-build", "--wait", "--wait-timeout", "150"]
    elif args.action == "link":
        operation = ["exec", "-T", "telegram", "python", "-m", "gateway.telegram", "link", args.value]
    elif args.action == "account":
        operation = ["run", "--rm", "--no-deps", "bootstrap", "python", "-m", "gateway.staging_owner", args.value]
    elif args.action == "status":
        operation = ["ps", "--all"]
    else:
        operation = ["stop"]
    subprocess.run([*base, *operation], cwd=ROOT, check=True)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        sys.exit(error.returncode)
