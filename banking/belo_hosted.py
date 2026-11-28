import base64
import hashlib
import hmac
import json
import re
import secrets
import time

from .belo import BALANCE_TOOL, UnsupportedBalanceTool, check_balance_access, discover
from .belo_oauth import RESOURCE, SCOPE, exchange_code, make_authorization
from .owner import RequestError


STATE_KEY = {"pk": {"S": "BANK#BELO#OWNER"}, "sk": {"S": "PENDING"}}


def digest(text):
    return hashlib.sha256(text.encode("ascii")).hexdigest()


class HostedBelo:
    def __init__(self, client_id, redirect_uri, signing_key, table, secret_arn, vault, clock=time.time):
        self.client_id = client_id
        self.redirect_uri = redirect_uri
        self.signing_key = signing_key
        self.table = table
        self.vault = vault
        self.secret_arn = secret_arn
        self.clock = clock

    def verifier(self, session, state):
        text = ("belo-pkce-v1." + session + "." + state).encode("ascii")
        signature = hmac.new(self.signing_key, text, hashlib.sha384).digest()
        return base64.urlsafe_b64encode(signature).decode("ascii")

    def begin(self, session):
        state = secrets.token_urlsafe(48)
        item = dict(STATE_KEY, owner_session={"S": digest(session)}, challenge={"S": digest(state)},
                    expires_at={"N": str(int(self.clock()) + 300)})
        try:
            self.table.client.put_item(TableName=self.table.name, Item=item)
        except Exception:
            raise RequestError(503, "Cannot start authorization. Try again.") from None
        return {"authorization_url": make_authorization(self.client_id, self.redirect_uri, state,
                                                       self.verifier(session, state))}

    def complete(self, session, state, code):
        if (not isinstance(state, str) or not re.fullmatch(r"[A-Za-z0-9_-]{64}", state) or
                not isinstance(code, str) or not 0 < len(code) <= 4096 or not code.isascii() or not code.isprintable()):
            raise RequestError(400, "Invalid authorization response.")
        try:
            self.table.client.delete_item(
                TableName=self.table.name, Key=STATE_KEY,
                ConditionExpression="owner_session = :session AND challenge = :state AND expires_at > :now",
                ExpressionAttributeValues={":session": {"S": digest(session)}, ":state": {"S": digest(state)},
                                           ":now": {"N": str(int(self.clock()))}})
        except self.table.client.exceptions.ConditionalCheckFailedException:
            raise RequestError(403, "This authorization expired or belongs to another session. Connect again.") from None
        except Exception:
            raise RequestError(503, "Cannot verify the pending authorization.") from None
        try:
            result = exchange_code(self.client_id, self.redirect_uri, code, self.verifier(session, state))
            token = result.get("access_token")
            if (not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,8192}", token)
                    or result.get("scope", SCOPE).split() != [SCOPE]):
                raise ValueError()
            lifetime = result.get("expires_in", 900)
            if type(lifetime) is not int or lifetime <= 0:
                raise ValueError()
            credential = {"access_token": token, "expires_at": int(self.clock()) + min(lifetime, 900),
                          "scope": SCOPE, "resource": RESOURCE, "client_id": self.client_id,
                          "redirect_uri": self.redirect_uri}
        except Exception:
            raise RequestError(502, "The provider could not confirm read-only access. Connect again.") from None
        try:
            self.vault.put_secret_value(SecretId=self.secret_arn, SecretString=json.dumps(credential))
        except Exception:
            raise RequestError(503, "Could not save the provider connection. Connect again.") from None
        return {"connected": True}

    def _credential(self, *, require_grant=False):
        try:
            stored = self.vault.get_secret_value(SecretId=self.secret_arn)
        except self.vault.exceptions.ResourceNotFoundException:
            raise RequestError(409, "Connect your belo account first.") from None
        except Exception:
            raise RequestError(503, "Cannot read the provider connection.") from None
        try:
            credential = json.loads(stored["SecretString"])
            if not isinstance(credential, dict) or not credential.get("access_token"):
                raise ValueError()
            if type(credential["expires_at"]) is not int or credential["expires_at"] <= self.clock():
                raise ValueError()
            binding = {"scope": SCOPE, "resource": RESOURCE, "client_id": self.client_id,
                       "redirect_uri": self.redirect_uri}
            if require_grant or any(key in credential for key in binding):
                if any(credential.get(key) != value for key, value in binding.items()):
                    raise ValueError()
        except (KeyError, ValueError, TypeError, RecursionError):
            raise RequestError(409, "The provider connection is missing or expired. Connect again.") from None
        return credential["access_token"]

    def capabilities(self):
        token = self._credential()
        try:
            return {"tools": discover(token)}
        except Exception:
            raise RequestError(502, "Could not read the provider catalog. Reconnect if access expired.") from None


    def check_balance(self, name):
        if name != BALANCE_TOOL:
            raise RequestError(400, "Enter the documented balance operation name to request the check.")
        token = self._credential(require_grant=True)
        try:
            return check_balance_access(token)
        except UnsupportedBalanceTool:
            raise RequestError(409, "Your provider catalog does not offer a compatible read-only balance tool.") from None
        except Exception:
            raise RequestError(502, "The provider did not confirm a compatible read-only balance check.") from None


def configure(env, access, table, host):
    client_id = env.get("BELO_CLIENT_ID", "")
    arn = env.get("BELO_OWNER_SECRET_ARN", "")
    if not client_id and not arn:
        return None
    if (not client_id or len(client_id) > 512 or not client_id.isascii() or not client_id.isprintable()
            or not re.fullmatch(r"arn:aws[a-z-]*:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:30x-banca-dev-belo-user-[A-Za-z0-9/_+=.@-]+", arn)):
        raise ValueError("Configure a registered BELO_CLIENT_ID and a dedicated owner-scoped BELO_OWNER_SECRET_ARN")
    import boto3
    from botocore.config import Config
    vault = boto3.client("secretsmanager", config=Config(connect_timeout=3, read_timeout=5,
                                                         retries={"mode": "standard", "total_max_attempts": 3}))
    return HostedBelo(client_id, "https://" + host + "/belo/callback", access.secret, table, arn, vault)
