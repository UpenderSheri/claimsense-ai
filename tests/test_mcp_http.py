"""Step 9C-1: the ClaimSense MCP server over MCP Streamable HTTP (local).

Starts the real ASGI app (mcp_server.http_app) under uvicorn on a random
localhost port, with audit records on stdout (the Lambda/CloudWatch mode).
Exercises tools/list and tools/call over real HTTP with the MCP SDK client,
the project's client (CLAIMSENSE_MCP_URL), raw HTTP requests, the API and
the smoke-test CLI. No AWS, no OpenAI (agents/RAG mocked; OpenAI blocked).

Assertions compare labels/booleans, never tokens or claim content.
"""

import asyncio
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import jwt
import pytest

import mcp_client.client as mcp_client_module
from mcp_client.client import MCPToolError, call_tool_checked, get_claim_data, open_session
from scripts import scan_logs
from services.access_audit import log_access_event
from services.auth import JWT_ISSUER, create_access_token, get_user
from services.request_context import TOKEN_META_KEY, request_context

ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads((ROOT / "data" / "instructor" / "claimsense_data.json").read_text(encoding="utf-8"))
AC5_CLAIM = "CLM-2024-2019"     # bob allowed, alice denied
SHARED_CLAIM = "CLM-2024-1800"  # alice and bob allowed
TOOLS = ["get_claim", "get_policy", "get_documents"]          # the workflow's three tools
# Step 5.9 (contract 2.1): the full listing adds the console's read-only PDF tool.
LISTED_TOOLS = TOOLS + ["get_document_pdf"]
TOOL_PARAMETERS = {tool: ["claim_id"] for tool in TOOLS} | {"get_document_pdf": ["claim_id", "document_id"]}


# --- Real HTTP server fixture -----------------------------------------------------

def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def http_mcp(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("mcp_http")
    port = _free_port()
    secret = secrets.token_urlsafe(48)
    stdout_path = tmp / "server_stdout.log"

    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAIMSENSE_ACCESS_AUDIT_FILE", "CLAIMSENSE_MCP_URL")}
    env.update({
        "CLAIMSENSE_JWT_SECRET": secret,
        "CLAIMSENSE_ACCESS_AUDIT_SINK": "stdout",
        "CLAIMSENSE_MCP_ALLOWED_HOSTS": f"127.0.0.1:{port}",
        "OPENAI_API_KEY": "test-key-not-real",
        "OPENAI_BASE_URL": "http://127.0.0.1:9",
    })
    with open(stdout_path, "w") as out:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "mcp_server.http_app:app",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)

    try:
        deadline = time.monotonic() + 30
        while True:
            if proc.poll() is not None:
                pytest.fail("MCP HTTP server exited during startup")
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if time.monotonic() > deadline:
                    pytest.fail("MCP HTTP server did not start within 30 s")
                time.sleep(0.1)

        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("CLAIMSENSE_JWT_SECRET", secret)  # tokens minted in-process
            yield {
                "port": port,
                "url": f"http://127.0.0.1:{port}/mcp",
                "secret": secret,
                "stdout": stdout_path,
                "token": lambda user: create_access_token(get_user(user)),
            }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def server_audit(http_mcp, request_id=None):
    """MCP audit records the server wrote to stdout (JSON lines only)."""
    records = []
    for line in http_mcp["stdout"].read_text().splitlines():
        if line.startswith("{"):
            record = json.loads(line)
            if record.get("event") == "mcp_call" and (request_id is None or record["request_id"] == request_id):
                records.append(record)
    return records


def raw_post(http_mcp, body, headers=(), host=None):
    """Raw HTTP POST to /mcp (no MCP client). Headers may repeat."""
    conn = http.client.HTTPConnection("127.0.0.1", http_mcp["port"], timeout=15)
    conn.putrequest("POST", "/mcp", skip_host=True)
    conn.putheader("Host", host or f"127.0.0.1:{http_mcp['port']}")
    for name, value in [("Content-Type", "application/json"),
                        ("Accept", "application/json, text/event-stream"), *headers]:
        conn.putheader(name, value)
    data = json.dumps(body).encode()
    conn.putheader("Content-Length", str(len(data)))
    conn.endheaders(data)
    response = conn.getresponse()
    return response.status, response.read().decode()


def raw_tool_call(http_mcp, tool, claim_id, headers=(), meta=None, request_id=None):
    """tools/call over raw HTTP; returns (status, tool payload or None, body text)."""
    params = {"name": tool, "arguments": {"claim_id": claim_id}}
    meta = dict(meta or {})
    if request_id:
        meta["claimsense/request_id"] = request_id
    if meta:
        params["_meta"] = meta
    status, text = raw_post(http_mcp, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
                            headers)
    payload = None
    if status == 200:
        result = json.loads(text)["result"]
        payload = result.get("structuredContent")
        if payload is None:
            payload = json.loads(result["content"][0]["text"])
        if isinstance(payload, dict) and set(payload) == {"result"}:
            payload = payload["result"]
    return status, payload, text


def bearer(token):
    return [("Authorization", f"Bearer {token}")]


def error_code(payload):
    return payload["error"]["code"] if isinstance(payload, dict) and "error" in payload else None


def sensitive_values(claim_id=AC5_CLAIM):
    claim = next(c for c in DATA["claims"] if c["claim_id"] == claim_id)
    policy = next(p for p in DATA["policies"] if p["policy_id"] == claim["policy_id"])
    return {"holder": claim["holder"], "holder_first": policy["holder_first"],
            "holder_last": policy["holder_last"], "vin": claim["vehicle_vin"],
            "incident": claim["incident_description"][:40]}


def leaked(text, values):
    lowered = text.lower()
    return [label for label, value in values.items() if value.lower() in lowered]


def unescaped(text):
    """Raw JSON-RPC bodies nest JSON in strings; decode escapes before searching."""
    return text.encode().decode("unicode_escape", errors="ignore")


# --- tools/list and tools/call over real HTTP (MCP SDK client) ---------------------

def test_tools_list_over_http_exposes_no_token_parameter(http_mcp, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_MCP_URL", http_mcp["url"])

    async def list_tools():
        with request_context(None, "req-list", access_token=http_mcp["token"]("bob")):
            async with open_session() as session:
                return (await session.list_tools()).tools

    tools = asyncio.run(asyncio.wait_for(list_tools(), timeout=30))
    assert [tool.name for tool in tools] == LISTED_TOOLS
    for tool in tools:   # identity comes only from the Authorization header, never a parameter
        assert list(tool.input_schema.get("properties", {})) == TOOL_PARAMETERS[tool.name]


def test_tools_call_over_http_with_project_client(http_mcp, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_MCP_URL", http_mcp["url"])
    bob = http_mcp["token"]("bob")

    with request_context(None, "req-http-bob", access_token=bob):
        data = asyncio.run(asyncio.wait_for(get_claim_data(AC5_CLAIM), timeout=60))

    expected_policy = next(c["policy_id"] for c in DATA["claims"] if c["claim_id"] == AC5_CLAIM)
    assert data["claim"]["claim_id"] == AC5_CLAIM
    assert data["policy"]["policy_id"] == expected_policy
    assert isinstance(data["documents"], list)

    records = server_audit(http_mcp, "req-http-bob")
    assert [(r["tool"], r["user_id"], r["user_group"], r["result"]) for r in records] == [
        (tool, "bob", "senior-adjuster", "allowed") for tool in TOOLS]  # exactly one per call
    assert all(r["contract_version"] for r in records)


def test_http_client_sends_token_in_header_not_meta(http_mcp, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_MCP_URL", http_mcp["url"])
    with request_context(None, "req-x", access_token="tok"):
        meta = mcp_client_module.request_meta(include_token=mcp_client_module.mcp_url() is None)
    assert meta == {"claimsense/request_id": "req-x"}


@pytest.mark.parametrize("tool", TOOLS)
def test_unauthorized_user_forbidden_over_http(http_mcp, tool):
    status, payload, text = raw_tool_call(http_mcp, tool, AC5_CLAIM, bearer(http_mcp["token"]("alice")),
                                          request_id=f"req-alice-{tool}")
    assert status == 200 and error_code(payload) == "FORBIDDEN"
    assert leaked(unescaped(text), sensitive_values()) == []
    [record] = server_audit(http_mcp, f"req-alice-{tool}")
    assert (record["user_id"], record["result"], record["reason_code"]) == (
        "alice", "denied", "denied_by_claim_rule")


def test_policy_only_through_readable_claim_over_http(http_mcp):
    alice = bearer(http_mcp["token"]("alice"))
    own_policy = next(c["policy_id"] for c in DATA["claims"] if c["claim_id"] == SHARED_CLAIM)
    assert raw_tool_call(http_mcp, "get_policy", SHARED_CLAIM, alice)[1]["policy_id"] == own_policy
    assert error_code(raw_tool_call(http_mcp, "get_policy", AC5_CLAIM, alice)[1]) == "FORBIDDEN"


# --- Missing, malformed, conflicting and invalid credentials -----------------------

def _forged(secret_unused=None):
    return jwt.encode({"sub": "bob", "iss": JWT_ISSUER, "iat": 1, "exp": 4102444800},
                      "attacker-secret-that-is-long-enough-32b", algorithm="HS256")


CREDENTIAL_CASES = {
    "no_header": (lambda t: [], None, "missing_token"),
    "token_only_in_meta": (lambda t: [], lambda t: {TOKEN_META_KEY: t["bob"]}, "missing_token"),
    "basic_scheme": (lambda t: [("Authorization", "Basic Ym9iOnBhc3M=")], None, "malformed_authorization"),
    "bearer_empty": (lambda t: [("Authorization", "Bearer")], None, "malformed_authorization"),
    "bearer_two_values": (lambda t: [("Authorization", f"Bearer {t['bob']} extra")], None,
                          "malformed_authorization"),
    "no_scheme": (lambda t: [("Authorization", t["bob"])], None, "malformed_authorization"),
    "duplicate_headers": (lambda t: bearer(t["bob"]) + bearer(t["bob"]), None, "malformed_authorization"),
    "conflicting_meta_token": (lambda t: bearer(t["bob"]), lambda t: {TOKEN_META_KEY: t["alice"]},
                               "conflicting_credentials"),
    "forged_signature": (lambda t: bearer(_forged()), None, "invalid_signature"),
    "expired": (lambda t: bearer(t["expired"]), None, "token_expired"),
    "alg_none": (lambda t: bearer(t["alg_none"]), None, "invalid_algorithm"),
}


@pytest.fixture(scope="module")
def tokens(http_mcp):
    now = datetime.now(timezone.utc)
    return {
        "bob": http_mcp["token"]("bob"),
        "alice": http_mcp["token"]("alice"),
        "expired": jwt.encode({"sub": "bob", "iss": JWT_ISSUER, "iat": now - timedelta(hours=2),
                               "exp": now - timedelta(hours=1)}, http_mcp["secret"], algorithm="HS256"),
        "alg_none": jwt.encode({"sub": "bob", "iss": JWT_ISSUER, "iat": now,
                                "exp": now + timedelta(minutes=5)}, None, algorithm="none"),
    }


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("case", list(CREDENTIAL_CASES))
def test_bad_credentials_rejected_over_http(http_mcp, tokens, case, tool):
    headers_fn, meta_fn, reason_code = CREDENTIAL_CASES[case]
    request_id = f"req-{case}-{tool}"

    status, payload, text = raw_tool_call(http_mcp, tool, AC5_CLAIM, headers_fn(tokens),
                                          meta_fn(tokens) if meta_fn else None, request_id)

    assert status == 200 and error_code(payload) == "UNAUTHENTICATED"
    assert set(payload) == {"error"}  # no claim data at all
    assert leaked(unescaped(text), sensitive_values()) == []
    [record] = server_audit(http_mcp, request_id)
    assert (record["result"], record["user_id"], record["reason_code"]) == ("denied", None, reason_code)


def test_matching_header_and_meta_token_is_accepted(http_mcp, tokens):
    _, payload, _ = raw_tool_call(http_mcp, "get_claim", AC5_CLAIM, bearer(tokens["bob"]),
                                  {TOKEN_META_KEY: tokens["bob"]})
    assert payload["claim_id"] == AC5_CLAIM


# --- Unauthenticated endpoints and transport protections --------------------------

def test_unauthenticated_endpoints_expose_no_claim_data(http_mcp):
    values = {**sensitive_values(AC5_CLAIM), **{f"{k}2": v for k, v in sensitive_values(SHARED_CLAIM).items()}}
    probes = [
        raw_post(http_mcp, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
        raw_post(http_mcp, {"jsonrpc": "2.0", "id": 1, "method": "resources/list"}),
        raw_post(http_mcp, {"jsonrpc": "2.0", "id": 1, "method": "prompts/list"}),
        raw_post(http_mcp, {"not": "json-rpc"}),
    ]
    for path in ("/mcp", "/", "/docs", "/health"):
        conn = http.client.HTTPConnection("127.0.0.1", http_mcp["port"], timeout=10)
        conn.request("GET", path)
        response = conn.getresponse()
        probes.append((response.status, response.read().decode()))

    for status, text in probes:
        assert leaked(unescaped(text), values) == []

    tools = json.loads(probes[0][1])["result"]["tools"]
    assert [tool["name"] for tool in tools] == LISTED_TOOLS  # metadata only


def test_wrong_host_header_rejected_before_any_tool_runs(http_mcp, tokens):
    status, text = raw_post(
        http_mcp,
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
         "params": {"name": "get_claim", "arguments": {"claim_id": AC5_CLAIM},
                    "_meta": {"claimsense/request_id": "req-bad-host"}}},
        bearer(tokens["bob"]), host="evil.example.com")
    assert status == 421
    assert leaked(unescaped(text), sensitive_values()) == []
    assert server_audit(http_mcp, "req-bad-host") == []  # never reached the tool


def test_browser_origin_rejected(http_mcp, tokens):
    status, _ = raw_post(http_mcp, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                         [("Origin", "https://evil.example.com")])
    assert status == 403


def test_client_refuses_plain_http_to_non_local_hosts(monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_MCP_URL", "http://mcp.example.com/mcp")
    with pytest.raises(ValueError):
        mcp_client_module.mcp_url()
    monkeypatch.setenv("CLAIMSENSE_MCP_URL", "https://abc.lambda-url.us-east-1.on.aws/mcp")
    assert mcp_client_module.mcp_url().startswith("https://")


# --- Concurrency: per-request isolation over HTTP ----------------------------------

def test_concurrent_raw_requests_are_isolated(http_mcp, tokens):
    """20 overlapping requests, alternating alice and bob, all for AC5_CLAIM."""
    jobs = [("alice" if i % 2 else "bob", f"req-conc-{i}") for i in range(20)]

    def run(job):
        user, request_id = job
        return raw_tool_call(http_mcp, "get_claim", AC5_CLAIM, bearer(tokens[user]), request_id=request_id)[1]

    with ThreadPoolExecutor(max_workers=10) as pool:
        payloads = list(pool.map(run, jobs))

    for (user, request_id), payload in zip(jobs, payloads):
        if user == "bob":
            assert payload.get("claim_id") == AC5_CLAIM
        else:
            assert error_code(payload) == "FORBIDDEN"
        [record] = server_audit(http_mcp, request_id)
        assert record["user_id"] == user


def test_concurrent_project_client_sessions_forward_only_their_own_jwt(http_mcp, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_MCP_URL", http_mcp["url"])
    barrier = threading.Barrier(2, timeout=30)
    first = threading.local()
    real_request_meta = mcp_client_module.request_meta

    def overlapping(*args, **kwargs):
        if not getattr(first, "done", False):
            first.done = True
            barrier.wait()  # both HTTP sessions are open at the same time
        return real_request_meta(*args, **kwargs)

    monkeypatch.setattr(mcp_client_module, "request_meta", overlapping)

    def fetch(user, claim_id, request_id):
        with request_context(None, request_id, access_token=http_mcp["token"](user)):
            return asyncio.run(asyncio.wait_for(get_claim_data(claim_id), timeout=60))

    with ThreadPoolExecutor(max_workers=2) as pool:
        alice = pool.submit(fetch, "alice", SHARED_CLAIM, "req-iso-alice")
        bob = pool.submit(fetch, "bob", AC5_CLAIM, "req-iso-bob")
        assert alice.result(timeout=90)["claim"]["claim_id"] == SHARED_CLAIM
        assert bob.result(timeout=90)["claim"]["claim_id"] == AC5_CLAIM

    assert {r["user_id"] for r in server_audit(http_mcp, "req-iso-alice")} == {"alice"}
    assert {r["user_id"] for r in server_audit(http_mcp, "req-iso-bob")} == {"bob"}
    assert len(server_audit(http_mcp, "req-iso-alice")) == len(server_audit(http_mcp, "req-iso-bob")) == 3


# --- End to end: API and smoke CLI over HTTP --------------------------------------

def test_api_over_http_ac5_and_ac6(http_mcp, client, api_env, login, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_MCP_URL", http_mcp["url"])
    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET", http_mcp["secret"])  # API and MCP share one secret
    extracted = MagicMock()
    extracted.incident_date = None

    with (
        patch("claimsense_agents.run_claim_workflow.Runner.run_sync") as runner,
        patch("claimsense_agents.run_claim_workflow.search_policy"),
    ):
        runner.return_value.final_output = extracted
        alice = client.post(f"/claims/{AC5_CLAIM}/recommendation", headers=login("alice"))
        bob = client.post(f"/claims/{AC5_CLAIM}/recommendation", headers=login("bob"))

    assert (alice.status_code, bob.status_code) == (403, 200)  # AC-5
    assert server_audit(http_mcp, alice.headers["X-Request-ID"]) == []  # denied before MCP
    records = server_audit(http_mcp, bob.headers["X-Request-ID"])      # AC-6
    assert [(r["tool"], r["user_id"], r["resource_id"], r["result"]) for r in records] == [
        (tool, "bob", AC5_CLAIM, "allowed") for tool in TOOLS]


def test_smoke_client_over_http(http_mcp):
    env = {k: v for k, v in os.environ.items() if k != "CLAIMSENSE_ACCESS_AUDIT_FILE"}
    env.update({"CLAIMSENSE_MCP_URL": http_mcp["url"],
                "CLAIMSENSE_ACCESS_TOKEN": http_mcp["token"]("bob"),
                "OPENAI_API_KEY": "test-key-not-real", "OPENAI_BASE_URL": "http://127.0.0.1:9"})
    result = subprocess.run([sys.executable, "-m", "mcp_client.test_client"], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-400:]
    assert "Claim ID: CLM-2024-1800" in result.stdout
    assert (env["CLAIMSENSE_ACCESS_TOKEN"] in result.stdout + result.stderr) is False


def test_client_raises_mcp_tool_error_over_http(http_mcp, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_MCP_URL", http_mcp["url"])
    with request_context(None, "req-err", access_token=http_mcp["token"]("alice")):
        with pytest.raises(MCPToolError) as error:
            asyncio.run(asyncio.wait_for(get_claim_data(AC5_CLAIM), timeout=60))
    assert error.value.code == "FORBIDDEN"


# --- Audit output: structured, on stdout, no secrets -------------------------------

def test_server_stdout_audit_is_structured_and_clean(http_mcp, tokens):
    """Runs last in this module (alphabetical order is not relied on: it makes
    its own calls first), then scans everything the server wrote to stdout."""
    raw_tool_call(http_mcp, "get_claim", AC5_CLAIM, bearer(tokens["bob"]), request_id="req-final")
    text = http_mcp["stdout"].read_text()
    records = [json.loads(line) for line in text.splitlines() if line.startswith("{")]

    assert records and all(r["event"] == "mcp_call" for r in records)
    assert all({"timestamp", "request_id", "user_id", "user_group", "tool", "resource_id",
                "result", "reason", "contract_version"} <= set(r) for r in records)

    all_tokens = {name: value for name, value in tokens.items()}
    assert [name for name, value in all_tokens.items() if value in text] == []
    assert (http_mcp["secret"] in text) is False
    findings = scan_logs.scan_file(http_mcp["stdout"], scan_logs.load_rules(DATA))
    assert [(f.category, f.ref) for f in findings] == []


def test_stdout_sink_and_invalid_sink(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CLAIMSENSE_ACCESS_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("CLAIMSENSE_ACCESS_AUDIT_SINK", "stdout")
    record = log_access_event("mcp_call", action="get_claim", tool="get_claim", result="allowed")
    assert json.loads(capsys.readouterr().out) == record
    assert not (tmp_path / "audit.jsonl").exists()

    monkeypatch.setenv("CLAIMSENSE_ACCESS_AUDIT_SINK", "syslog")
    with pytest.raises(ValueError):
        log_access_event("mcp_call", action="get_claim", result="allowed")


def test_stdio_mode_unaffected_by_stdout_sink_setting(api_env, monkeypatch, audit_records):
    """stdio stays the default, and its protocol channel is never used for audit."""
    monkeypatch.delenv("CLAIMSENSE_MCP_URL", raising=False)
    monkeypatch.setenv("CLAIMSENSE_ACCESS_AUDIT_SINK", "stdout")
    assert "CLAIMSENSE_ACCESS_AUDIT_SINK" not in mcp_client_module.SERVER_ENV_KEYS

    with request_context(None, "req-stdio", access_token=create_access_token(get_user("bob"))):
        data = asyncio.run(asyncio.wait_for(get_claim_data(AC5_CLAIM), timeout=60))

    assert data["claim"]["claim_id"] == AC5_CLAIM
    assert [r["tool"] for r in audit_records() if r["request_id"] == "req-stdio"] == TOOLS
