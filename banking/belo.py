import http.client
import json
import os
import re
import signal
import sys
import time
from contextlib import closing
from decimal import Decimal


HOST = "b2b.belo.app"
PATH = "/mcp"
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
TIMEOUT = 10
DEADLINE = 30
MAX_BYTES = 1024 * 1024
MAX_PAGES = 32
MAX_TOOLS = 4096
BALANCE_TOOL = "account.balances"
LOCAL_BALANCE_TOOLS = ("belo_get_balances", BALANCE_TOOL)
NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
BEARER = re.compile(r"[A-Za-z0-9._~+/=-]{1,8192}")


class DiscoveryError(Exception):
    pass


class UnsupportedBalanceTool(DiscoveryError):
    pass


class AuthorizationRejected(DiscoveryError):
    pass


def parse_json(raw):
    try:
        return json.loads(raw.decode("utf-8"), parse_float=Decimal)
    except (ValueError, UnicodeError, RecursionError):
        raise DiscoveryError("Invalid JSON from provider.") from None


def result_for(message, request_id):
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise DiscoveryError("Invalid JSON-RPC response.")
    if type(message.get("id")) is not int or message["id"] != request_id or "method" in message:
        raise DiscoveryError("Unexpected JSON-RPC response ID or method.")
    if "error" in message or not isinstance(message.get("result"), dict):
        raise DiscoveryError("The provider did not return a successful result.")
    return message["result"]


def remaining_time(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise DiscoveryError("Discovery timed out.")
    return min(TIMEOUT, seconds)


def chunks(response, deadline):
    total = 0
    while True:
        remaining_time(deadline)
        block = response.read1(min(16384, MAX_BYTES - total + 1))
        if not block:
            return
        total += len(block)
        if total > MAX_BYTES:
            raise DiscoveryError("Provider response exceeded the size limit.")
        yield block


def event_lines(response, deadline):
    pending = bytearray()
    after_cr = False
    for block in chunks(response, deadline):
        if after_cr and block.startswith(b"\n"):
            block = block[1:]
        if not block:
            after_cr = False
            continue
        after_cr = block.endswith(b"\r")
        start = 0
        for match in re.finditer(rb"\r\n?|\n", block):
            pending.extend(block[start:match.start()])
            yield bytes(pending)
            pending.clear()
            start = match.end()
        pending.extend(block[start:])


def stream_result(response, request_id, deadline):
    data = []
    event = b"message"
    first_line = True
    for line in event_lines(response, deadline):
        if first_line:
            line = line.removeprefix(b"\xef\xbb\xbf")
            first_line = False
        if not line:
            if any(data) and event == b"message":
                message = parse_json(b"\n".join(data))
                if isinstance(message, dict) and "method" in message and "id" not in message:
                    data.clear()
                    event = b"message"
                    continue
                return result_for(message, request_id)
            data.clear()
            event = b"message"
        else:
            key, _, value = line.partition(b":")
            value = value.removeprefix(b" ")
            if key == b"data":
                data.append(value)
            elif key == b"event":
                event = value
    raise DiscoveryError("Provider stream ended before the result.")


def exchange(token, message, deadline, version=None, session=None):
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    if version:
        headers["MCP-Protocol-Version"] = version
    if session:
        headers["Mcp-Session-Id"] = session
    with closing(http.client.HTTPSConnection(HOST, timeout=remaining_time(deadline))) as connection:
        connection.request("POST", PATH, body=json.dumps(message).encode("utf-8"), headers=headers)
        with connection.getresponse() as response:
            if response.status in (401, 403):
                raise AuthorizationRejected(f"Provider rejected access (HTTP {response.status}).")
            if "id" not in message:
                if response.status != 202:
                    raise DiscoveryError(f"Provider returned HTTP {response.status} for initialization notification.")
                return {}, None
            if response.status != 200:
                raise DiscoveryError(f"Provider returned HTTP {response.status} for discovery.")
            kind = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
            if kind == "application/json":
                result = result_for(parse_json(b"".join(chunks(response, deadline))), message["id"])
            elif kind == "text/event-stream":
                result = stream_result(response, message["id"], deadline)
            else:
                raise DiscoveryError("Unsupported provider response type.")
            return result, response.getheader("Mcp-Session-Id")


def permits_balance_check(tool):
    annotations = tool.get("annotations")
    if not isinstance(annotations, dict) or annotations.get("readOnlyHint") is not True:
        return False
    if annotations.get("destructiveHint", False) is not False:
        return False
    execution = tool.get("execution", {})
    if not isinstance(execution, dict) or execution.get("taskSupport") == "required":
        return False
    schema = tool.get("inputSchema")
    allowed = {"type", "properties", "required", "additionalProperties", "$schema", "description", "title"}
    return (isinstance(schema, dict) and not set(schema).difference(allowed) and schema.get("type") == "object"
            and ("properties" in schema or schema.get("additionalProperties") is False)
            and schema.get("properties", {}) == {} and schema.get("required", []) == []
            and schema.get("additionalProperties", False) is False)


def discover(token):
    return _catalog(token)


def discover_specs(token):
    return _catalog(token, include_specs=True)


def compatible_tool(spec, mode):
    annotations = spec.get("annotations", {})
    execution = spec.get("execution", {})
    schema = spec.get("inputSchema", {})
    if not all(isinstance(item, dict) for item in (annotations, execution, schema)):
        return False
    return (mode in ("read", "preview", "confirm") and annotations.get("readOnlyHint") is (mode == "read")
            and annotations.get("destructiveHint") is (mode == "confirm")
            and execution.get("taskSupport") != "required" and schema.get("type") == "object"
            and isinstance(schema.get("properties"), dict))


def call_advertised(token, name, arguments, *, mode):
    reply = _catalog(token, seconds=9, operation=(name, arguments, mode))
    if reply.get("isError", False) is not False or not isinstance(reply.get("content"), list):
        raise DiscoveryError("The provider rejected this request.")
    payload = reply.get("structuredContent")
    if payload is None and len(reply["content"]) == 1:
        item = reply["content"][0]
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
            payload = parse_json(item["text"].encode())
    if not isinstance(payload, dict):
        raise DiscoveryError("The provider returned an unsupported result.")
    return payload


def verify_balance_tool(token):
    _catalog(token, balance="verify", tool_names=LOCAL_BALANCE_TOOLS)


def discover_balance_tool(token):
    return _catalog(token, balance="verify", tool_names=LOCAL_BALANCE_TOOLS, seconds=6)


def check_balance_access(token):
    _catalog(token, balance="read")
    return {"confirmed": True}


def read_balances(token, *, expected_tool=None):
    from .balance_data import balances_from_mcp

    return balances_from_mcp(_catalog(token, balance="read", tool_names=LOCAL_BALANCE_TOOLS, seconds=6,
                                      expected_tool=expected_tool))


def _catalog(token, *, balance=None, tool_names=(BALANCE_TOOL,), seconds=DEADLINE, expected_tool=None,
             include_specs=False, operation=None):
    if not isinstance(token, str) or not BEARER.fullmatch(token):
        raise DiscoveryError("Set BELO_ACCESS_TOKEN to a valid authorized token.")
    initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": VERSIONS[0], "capabilities": {},
        "clientInfo": {"name": "30x-capability-discovery", "version": "1.0"}}}
    deadline = time.monotonic() + seconds
    info, session = exchange(token, initialize, deadline)
    version = info.get("protocolVersion")
    if version not in VERSIONS:
        raise DiscoveryError("Unsupported provider protocol version.")
    if session is not None and not re.fullmatch(r"[!-~]{1,1024}", session):
        raise DiscoveryError("Invalid provider session.")
    capabilities = info.get("capabilities")
    if not isinstance(capabilities, dict) or not isinstance(capabilities.get("tools"), dict):
        raise DiscoveryError("Provider did not advertise tool discovery.")
    exchange(token, {"jsonrpc": "2.0", "method": "notifications/initialized"}, deadline, version, session)
    names = set()
    specs = {}
    compatible_tools = set()
    cursors = set()
    params = {}
    for page in range(MAX_PAGES):
        message = {"jsonrpc": "2.0", "id": page + 2, "method": "tools/list", "params": params}
        result, _ = exchange(token, message, deadline, version, session)
        items = result.get("tools")
        if not isinstance(items, list) or len(names) + len(items) > MAX_TOOLS:
            raise DiscoveryError("Invalid or oversized provider catalog.")
        for item in items:
            name = item.get("name") if isinstance(item, dict) else None
            if not isinstance(name, str) or not NAME.fullmatch(name) or token in name or name == session:
                raise DiscoveryError("Provider returned an invalid tool name.")
            if balance and name in tool_names:
                if name in names:
                    raise UnsupportedBalanceTool("Provider catalog contains an ambiguous balance tool.")
                if permits_balance_check(item):
                    compatible_tools.add(name)
            if include_specs or operation is not None:
                if name in specs:
                    raise DiscoveryError("The provider catalog contains duplicate tools.")
                specs[name] = item
            names.add(name)
        cursor = result.get("nextCursor")
        if cursor is None:
            if include_specs:
                return specs
            if operation is not None:
                name, arguments, mode = operation
                spec = specs.get(name, {})
                if not compatible_tool(spec, mode):
                    raise DiscoveryError("The authorized tool contract changed.")
                schema = spec["inputSchema"]
                required = schema.get("required", [])
                if (not isinstance(arguments, dict) or not isinstance(required, list)
                        or not all(isinstance(field, str) for field in required)
                        or not set(required) <= arguments.keys() <= schema["properties"].keys()):
                    raise DiscoveryError("The arguments do not match the authorized tool contract.")
                call = {"jsonrpc": "2.0", "id": page + 3, "method": "tools/call",
                        "params": {"name": name, "arguments": arguments}}
                reply, _ = exchange(token, call, deadline, version, session)
                return reply
            if balance is None:
                return sorted(names)
            if not names.intersection(tool_names):
                raise UnsupportedBalanceTool("The authenticated belo catalog does not include a supported balance tool.")
            selected = next((name for name in tool_names if name in compatible_tools), None)
            if selected is None:
                raise UnsupportedBalanceTool("The advertised balance tool lacks a compatible read-only, no-argument contract.")
            if expected_tool is not None and selected != expected_tool:
                raise UnsupportedBalanceTool("The authorized balance tool changed.")
            if balance == "verify":
                return selected
            call = {"jsonrpc": "2.0", "id": page + 3, "method": "tools/call",
                    "params": {"name": selected, "arguments": {}}}
            reply, _ = exchange(token, call, deadline, version, session)
            if reply.get("isError", False) is not False or not isinstance(reply.get("content"), list):
                raise DiscoveryError("The provider did not confirm the balance read.")
            has_text = any(isinstance(part, dict) and part.get("type") == "text" and
                           isinstance(part.get("text"), str) and part["text"].strip() for part in reply["content"])
            if not has_text and not isinstance(reply.get("structuredContent"), dict):
                raise DiscoveryError("The provider returned no balance result.")
            return reply
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 4096 or cursor in cursors:
            raise DiscoveryError("Invalid or repeated provider pagination cursor.")
        cursors.add(cursor)
        params = {"cursor": cursor}
    raise DiscoveryError("Provider catalog exceeded the pagination limit.")


def deadline_expired(signum, frame):
    raise DiscoveryError("Discovery timed out.")


def main():
    previous = signal.signal(signal.SIGALRM, deadline_expired)
    signal.alarm(DEADLINE)
    try:
        names = discover(os.environ.get("BELO_ACCESS_TOKEN"))
        print(json.dumps(names))
    except DiscoveryError as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, http.client.HTTPException):
        print("Cannot reach the provider over HTTPS.", file=sys.stderr)
        return 1
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)
    return 0


if __name__ == "__main__":
    sys.exit(main())
