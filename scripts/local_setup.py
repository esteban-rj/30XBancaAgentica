import fcntl
import os
import re
import secrets
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GENERATED = ("BANK_OWNER_SECRET", "BANK_SERVICE_TOKEN", "WHATSAPP_CLOUD_VERIFY_TOKEN")


def configure(root, public_defaults):
    path = root / ".env"
    state = root / "var"
    state.mkdir(mode=0o700, exist_ok=True)
    with (state / "local-setup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.is_symlink():
            raise SystemExit("Use a regular .env file in the project directory.")
        lines = path.read_text().splitlines() if path.exists() else []
        known = {}
        for index, line in enumerate(lines):
            name, separator, value = line.partition("=")
            if separator and re.fullmatch(r"[A-Z_][A-Z0-9_]*", name):
                if name in known:
                    raise SystemExit(f"Remove the duplicate setting {name} from .env.")
                known[name] = (index, value)
        for line in (root / ".env.example").read_text().splitlines():
            name, _, default = line.partition("=")
            index, current = known.get(name, (len(lines), ""))
            if current.strip() not in ("", "''", '""'):
                continue
            value = secrets.token_urlsafe(36) if name in GENERATED else public_defaults.get(name, default)
            if index == len(lines):
                lines.append(f"{name}={value}")
            elif value:
                lines[index] = f"{name}={value}"
        with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as stream:
            pending = Path(stream.name)
            try:
                stream.write("\n".join(lines) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(pending, path)
            finally:
                pending.unlink(missing_ok=True)


def main():
    defaults = {}
    public_client = Path.home() / "Library/Application Support/30X Agentic Banking/belo-client-id"
    if public_client.is_file():
        client_id = public_client.read_text().strip()
        if re.fullmatch(r"[A-Za-z0-9._~:-]{1,512}", client_id):
            defaults["BELO_CLIENT_ID"] = client_id
    phone = os.environ.get("WHATSAPP_CLOUD_PHONE_NUMBER_ID", "")
    if re.fullmatch(r"[0-9]{5,32}", phone):
        defaults["WHATSAPP_CLOUD_PHONE_NUMBER_ID"] = phone
    configure(ROOT, defaults)
    print("Local configuration is ready in .env. Enter the Meta credentials there and recreate the gateway.")


if __name__ == "__main__":
    main()
