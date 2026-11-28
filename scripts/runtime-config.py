import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile


OPENAI_KEY = "OPENAI_TRANSCRIPTION_API_KEY"
OPENAI_SECRET = "30x-banca-dev-gateway-openai"


def aws(*args):
    return subprocess.run(["aws", "secretsmanager", *args, "--output", "json"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def write_secret(operation, identity_flag, identity, value, *options):
    with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8") as payload:
        json.dump(value, payload)
        payload.flush()
        return aws(operation, identity_flag, identity, "--secret-string", "file://" + payload.name, *options)


def current_versions(secret):
    return [key for key, stages in secret.get("VersionIdsToStages", {}).items() if "AWSCURRENT" in stages]


def secret_ref(name, initial):
    lookup = aws("describe-secret", "--secret-id", name)
    if lookup.returncode and "ResourceNotFoundException" in lookup.stderr:
        created = write_secret("create-secret", "--name", name, initial())
        if created.returncode and "ResourceExistsException" not in created.stderr:
            raise SystemExit(f"Could not create {name}. Check the AWS role and organization policy.")
        lookup = aws("describe-secret", "--secret-id", name)
    if lookup.returncode:
        raise SystemExit(f"Could not inspect {name}. Check the AWS role and organization policy.")
    data = json.loads(lookup.stdout)
    versions = current_versions(data)
    if len(versions) != 1:
        raise SystemExit(f"Expected one current version for {name}.")
    return data["ARN"], versions[0]


def openai_secret_ref(key):
    value = {OPENAI_KEY: key}
    fingerprint = hashlib.sha256(f"{OPENAI_SECRET}\0{key}".encode()).hexdigest()[:32]
    lookup = aws("describe-secret", "--secret-id", OPENAI_SECRET)
    if lookup.returncode and "ResourceNotFoundException" in lookup.stderr:
        initial_version = fingerprint + hashlib.sha256(b"").hexdigest()[:32]
        created = write_secret("create-secret", "--name", OPENAI_SECRET, value,
                               "--client-request-token", initial_version)
        if not created.returncode:
            return json.loads(created.stdout)["ARN"], initial_version
        if "ResourceExistsException" not in created.stderr:
            raise SystemExit(f"Could not create {OPENAI_SECRET}. Check the AWS role and organization policy.")
        lookup = aws("describe-secret", "--secret-id", OPENAI_SECRET)
    if lookup.returncode:
        raise SystemExit(f"Could not inspect {OPENAI_SECRET}. Check the AWS role and organization policy.")

    data = json.loads(lookup.stdout)
    versions = current_versions(data)
    if data.get("DeletedDate") or (data.get("VersionIdsToStages") and len(versions) != 1):
        raise SystemExit(f"Expected an active {OPENAI_SECRET} secret with one current version or no versions.")
    current = versions[0] if versions else ""
    if current.startswith(fingerprint) and len(current) == 64:
        return data["ARN"], current

    version = fingerprint + hashlib.sha256(current.encode()).hexdigest()[:32]
    updated = write_secret("put-secret-value", "--secret-id", data["ARN"], value,
                           "--client-request-token", version)
    if updated.returncode:
        raise SystemExit(f"Could not update {OPENAI_SECRET}. Check the AWS role and organization policy.")
    return data["ARN"], version


def whatsapp_credentials():
    names = ("WHATSAPP_CLOUD_ACCESS_TOKEN", "WHATSAPP_CLOUD_APP_SECRET")
    values = {key: os.environ.get(key, "") for key in names}
    if not all(values.values()):
        raise SystemExit("Set the Meta app secret and access token in dev secrets before enabling WhatsApp.")
    values["WHATSAPP_CLOUD_VERIFY_TOKEN"] = os.environ.get("WHATSAPP_CLOUD_VERIFY_TOKEN") or secrets.token_urlsafe(40)
    if os.environ.get("SOL_API_KEY"):
        values["SOL_API_KEY"] = os.environ["SOL_API_KEY"]
    return values


def main():
    mode = os.environ["DEV_COMPONENTS"]
    if mode not in ("payments", "whatsapp"):
        raise SystemExit("Expected payments or whatsapp.")
    stt_provider = os.environ.get("GATEWAY_STT_PROVIDER") or "hermes"
    openai_key = os.environ.pop(OPENAI_KEY, "")
    if mode == "whatsapp" and stt_provider not in ("hermes", "sol", "openai"):
        raise SystemExit("Set GATEWAY_STT_PROVIDER to hermes, sol or openai.")
    if mode == "whatsapp" and stt_provider == "openai" and (not openai_key or openai_key.strip() != openai_key):
        raise SystemExit(f"Set the {OPENAI_KEY} dev secret before enabling OpenAI transcription.")
    if mode == "whatsapp" and not all(os.environ.get(k) for k in ("WHATSAPP_CLOUD_PHONE_NUMBER_ID", "WHATSAPP_GRAPH_VERSION")):
        raise SystemExit("Set the dev phone number ID and Graph API version before enabling WhatsApp.")
    payments, version = secret_ref("30x-banca-dev-payments-runtime",
                                   lambda: {key: secrets.token_urlsafe(48) for key in ("BANK_OWNER_SECRET", "BANK_SERVICE_TOKEN")})
    bank = dict(image_digest=os.environ["PAYMENTS_DIGEST"], secret_arn=payments, secret_version_id=version)
    if os.environ.get("BELO_CLIENT_ID"):
        owner_secret, _ = secret_ref("30x-banca-dev-belo-user-owner", lambda: {})
        bank.update(belo_client_id=os.environ["BELO_CLIENT_ID"], belo_owner_secret_arn=owner_secret)
    config = {"aws_managed_endpoint": True, "payments_deployment": bank}
    if mode == "whatsapp":
        gateway, version = secret_ref("30x-banca-dev-gateway-runtime", whatsapp_credentials)
        options = dict(image_digest=os.environ["GATEWAY_DIGEST"], secret_arn=gateway, secret_version_id=version,
                       whatsapp_phone_number_id=os.environ["WHATSAPP_CLOUD_PHONE_NUMBER_ID"],
                       whatsapp_graph_version=os.environ["WHATSAPP_GRAPH_VERSION"],
                       stt_provider=stt_provider,
                       tts_provider=os.environ.get("GATEWAY_TTS_PROVIDER") or "off")
        if stt_provider == "openai":
            openai_arn, openai_version = openai_secret_ref(openai_key)
            options.update(openai_secret_arn=openai_arn, openai_secret_version_id=openai_version)
        if os.environ.get("HERMES_BEDROCK_MODEL"):
            options["hermes_bedrock_model"] = os.environ["HERMES_BEDROCK_MODEL"]
            options["bedrock_model_arns"] = json.loads(os.environ["BEDROCK_MODEL_ARNS"])
        config["gateway_deployment"] = options
    output = Path(os.environ["RUNNER_TEMP"]) / "runtime.tfvars.json"
    output.write_text(json.dumps(config), encoding="utf-8")


if __name__ == "__main__":
    main()
