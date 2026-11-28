import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile


def aws(*args):
    return subprocess.run(["aws", "secretsmanager", *args, "--output", "json"],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def secret_ref(name, initial):
    lookup = aws("describe-secret", "--secret-id", name)
    if lookup.returncode and "ResourceNotFoundException" in lookup.stderr:
        value = initial()
        with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8") as payload:
            json.dump(value, payload)
            payload.flush()
            created = aws("create-secret", "--name", name, "--secret-string", "file://" + payload.name)
        if created.returncode and "ResourceExistsException" not in created.stderr:
            raise SystemExit(f"Could not create {name}. Check the AWS role and organization policy.")
        lookup = aws("describe-secret", "--secret-id", name)
    if lookup.returncode:
        raise SystemExit(f"Could not inspect {name}. Check the AWS role and organization policy.")
    data = json.loads(lookup.stdout)
    versions = [key for key, stages in data.get("VersionIdsToStages", {}).items() if "AWSCURRENT" in stages]
    if len(versions) != 1:
        raise SystemExit(f"Expected one current version for {name}.")
    return data["ARN"], versions[0]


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
                       stt_provider=os.environ.get("GATEWAY_STT_PROVIDER") or "hermes",
                       tts_provider=os.environ.get("GATEWAY_TTS_PROVIDER") or "off")
        if os.environ.get("HERMES_BEDROCK_MODEL"):
            options["hermes_bedrock_model"] = os.environ["HERMES_BEDROCK_MODEL"]
            options["bedrock_model_arns"] = json.loads(os.environ["BEDROCK_MODEL_ARNS"])
        config["gateway_deployment"] = options
    output = Path(os.environ["RUNNER_TEMP"]) / "runtime.tfvars.json"
    output.write_text(json.dumps(config), encoding="utf-8")


if __name__ == "__main__":
    main()
