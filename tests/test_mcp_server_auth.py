"""Step 9A-1: JWT verification and claim-level RBAC inside the MCP server.

Calls the MCP tool functions directly with a stub MCP context whose
request metadata carries the JWT (claimsense/access_token) - the same
place the real server reads it from. No subprocess, no OpenAI.

Assertions compare labels/booleans only, so a failure cannot print a token
or claim content.
"""

import inspect
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest

import mcp_server.server as server
from mcp_server.access import REQUEST_ID_META_KEY, TOKEN_META_KEY
from services.access_audit import CONTRACT_VERSION
from services.auth import JWT_ISSUER, create_access_token, get_user

TOOLS = {"get_claim": server.get_claim, "get_policy": server.get_policy,
         "get_documents": server.get_documents}
AC5_CLAIM = "CLM-2024-2019"   # assigned to david: alice denied, bob allowed
ALICE_CLAIM = "CLM-2024-1800"  # assigned to alice


def ctx_with(token=None, request_id=None, raw_meta=None):
    meta = raw_meta
    if meta is None:
        meta = {k: v for k, v in {TOKEN_META_KEY: token, REQUEST_ID_META_KEY: request_id}.items() if v}
    return SimpleNamespace(request_context=SimpleNamespace(meta=meta or None))


def call(tool, claim_id, token=None, request_id="req-test", **ctx_kwargs):
    return TOOLS[tool](claim_id, ctx_with(token, request_id, **ctx_kwargs))


@pytest.fixture
def mcp_env(tmp_path, monkeypatch):
    audit = tmp_path / "access_audit.jsonl"
    secret = "mcp-test-secret-" + "s" * 32
    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET", secret)
    monkeypatch.setenv("CLAIMSENSE_ACCESS_AUDIT_FILE", str(audit))

    def records():
        return [json.loads(line) for line in audit.read_text().splitlines()] if audit.exists() else []

    return {"secret": secret, "audit": audit, "records": records,
            "token": lambda user: create_access_token(get_user(user))}


def make_token(secret, algorithm="HS256", drop=(), **overrides):
    now = datetime.now(timezone.utc)
    payload = {"sub": "bob", "iss": JWT_ISSUER, "iat": now, "exp": now + timedelta(minutes=30)}
    payload.update(overrides)
    for claim in drop:
        payload.pop(claim)
    return jwt.encode(payload, secret, algorithm=algorithm)


BAD_TOKENS = {
    "missing_token": lambda s: None,
    "token_expired": lambda s: make_token(s, iat=datetime.now(timezone.utc) - timedelta(hours=2),
                                          exp=datetime.now(timezone.utc) - timedelta(hours=1)),
    "invalid_signature": lambda s: make_token("another-secret-that-is-at-least-32-bytes"),
    "invalid_algorithm": lambda s: make_token(None, algorithm="none"),
    "invalid_issuer": lambda s: make_token(s, iss="someone-else"),
    "unknown_user": lambda s: make_token(s, sub="mallory"),
}


def is_error(result, code):
    payload = result.get("result", result) if isinstance(result, dict) else result
    return (isinstance(payload, dict) and set(payload) == {"error"}
            and payload["error"]["code"] == code and payload["error"]["retryable"] is False)


# --- Authentication -----------------------------------------------------------

@pytest.mark.parametrize("tool", list(TOOLS))
@pytest.mark.parametrize("reason_code", list(BAD_TOKENS))
def test_bad_tokens_are_unauthenticated(mcp_env, tool, reason_code):
    token = BAD_TOKENS[reason_code](mcp_env["secret"])

    result = call(tool, AC5_CLAIM, token)

    assert is_error(result, "UNAUTHENTICATED")
    assert result["error"]["message"] == "Authentication required."
    [record] = mcp_env["records"]()  # exactly one audit record for the call
    assert (record["event"], record["tool"], record["resource_id"]) == ("mcp_call", tool, AC5_CLAIM)
    assert (record["result"], record["user_id"], record["reason_code"]) == ("denied", None, reason_code)
    assert record["request_id"] == "req-test"
    if token:
        assert (token in mcp_env["audit"].read_text()) is False, "token written to audit log"
        assert (token in json.dumps(result)) is False, "token echoed in response"


@pytest.mark.parametrize("raw_meta", [{}, {TOKEN_META_KEY: 12345}, {TOKEN_META_KEY: ""}])
def test_missing_or_malformed_meta_is_unauthenticated(mcp_env, raw_meta):
    result = call("get_claim", AC5_CLAIM, raw_meta=raw_meta)
    assert is_error(result, "UNAUTHENTICATED")
    assert mcp_env["records"]()[-1]["reason_code"] == "missing_token"


def test_unconfigured_jwt_secret_fails_closed(mcp_env, monkeypatch):
    token = mcp_env["token"]("bob")
    monkeypatch.delenv("CLAIMSENSE_JWT_SECRET")

    result = call("get_claim", AC5_CLAIM, token)

    assert is_error(result, "INTERNAL")
    [record] = mcp_env["records"]()
    assert (record["result"], record["reason_code"]) == ("error", "auth_unavailable")


def test_token_and_identity_are_not_tool_arguments():
    for tool in TOOLS.values():
        assert list(inspect.signature(tool).parameters) == ["claim_id", "ctx"]


# --- Authorization --------------------------------------------------------------

@pytest.mark.parametrize("tool", list(TOOLS))
def test_unauthorized_claim_is_forbidden_with_generic_message(mcp_env, tool):
    result = call(tool, AC5_CLAIM, mcp_env["token"]("alice"))

    assert is_error(result, "FORBIDDEN")
    assert result["error"]["message"] == f"Claim {AC5_CLAIM} is not available to you."
    [record] = mcp_env["records"]()
    assert (record["user_id"], record["user_group"], record["result"]) == ("alice", "adjuster", "denied")
    assert record["reason_code"] == "denied_by_claim_rule"
    assert record["reason"] == "Claim is assigned to david, not alice."  # detail in audit only


@pytest.mark.parametrize("tool", list(TOOLS))
def test_unknown_claim_is_forbidden(mcp_env, tool):
    result = call(tool, "CLM-9999-0000", mcp_env["token"]("bob"))
    assert is_error(result, "FORBIDDEN")
    assert mcp_env["records"]()[-1]["reason_code"] == "unknown_claim"


def test_policy_is_only_reachable_through_a_readable_claim(mcp_env):
    """DEC-013: alice can read her own claim's policy, but not one via an unreadable claim."""
    alice = mcp_env["token"]("alice")
    data = json.loads(server.DATA_FILE.read_text())
    own_policy_id = next(c["policy_id"] for c in data["claims"] if c["claim_id"] == ALICE_CLAIM)

    assert call("get_policy", ALICE_CLAIM, alice)["policy_id"] == own_policy_id
    assert is_error(call("get_policy", AC5_CLAIM, alice), "FORBIDDEN")
    assert [r["result"] for r in mcp_env["records"]()] == ["allowed", "denied"]


def test_authorized_user_gets_data_and_one_audit_record_per_call(mcp_env):
    bob = mcp_env["token"]("bob")
    data = json.loads(server.DATA_FILE.read_text())
    expected_policy_id = next(c["policy_id"] for c in data["claims"] if c["claim_id"] == AC5_CLAIM)

    claim = call("get_claim", AC5_CLAIM, bob, request_id="r1")
    policy = call("get_policy", AC5_CLAIM, bob, request_id="r2")
    documents = call("get_documents", AC5_CLAIM, bob, request_id="r3")

    assert claim["claim_id"] == AC5_CLAIM
    assert policy["policy_id"] == expected_policy_id
    # Contract v2 envelope; the inventory is listed even without the PDFs (CI).
    assert documents["contract_version"] == CONTRACT_VERSION
    assert documents["count"] == len(documents["documents"]) > 0

    records = mcp_env["records"]()
    assert [(r["tool"], r["request_id"], r["result"]) for r in records] == [
        ("get_claim", "r1", "allowed"), ("get_policy", "r2", "allowed"), ("get_documents", "r3", "allowed"),
    ]
    assert all((r["user_id"], r["user_group"]) == ("bob", "senior-adjuster") for r in records)


def test_missing_request_id_gets_generated(mcp_env):
    call("get_claim", AC5_CLAIM, mcp_env["token"]("bob"), request_id=None)
    assert len(mcp_env["records"]()[-1]["request_id"]) == 32


def test_data_errors_return_generic_internal_error(mcp_env, monkeypatch):
    def broken(claim_id):
        raise ValueError("detail that must not leak")

    monkeypatch.setattr(server, "_read_claim", broken)
    result = call("get_claim", AC5_CLAIM, mcp_env["token"]("bob"))

    assert is_error(result, "INTERNAL")
    assert ("must not leak" in json.dumps(result)) is False
    [record] = mcp_env["records"]()
    assert (record["result"], record["reason_code"], record["reason"]) == ("error", "tool_failed", "ValueError")


def test_audit_never_contains_claim_content(mcp_env):
    bob = mcp_env["token"]("bob")
    for tool in TOOLS:
        call(tool, AC5_CLAIM, bob)

    data = json.loads(server.DATA_FILE.read_text())
    claim = next(c for c in data["claims"] if c["claim_id"] == AC5_CLAIM)
    policy = next(p for p in data["policies"] if p["policy_id"] == claim["policy_id"])
    sensitive = {"holder": claim["holder"], "holder_first": policy["holder_first"],
                 "holder_last": policy["holder_last"], "vin": claim["vehicle_vin"],
                 "incident": claim["incident_description"], "token": bob}
    text = mcp_env["audit"].read_text().lower()
    assert [label for label, value in sensitive.items() if value.lower() in text] == []
