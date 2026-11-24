"""Step 9B: Cognito-style JWT claims, no privilege elevation via group claims,
and per-request JWT isolation under concurrency.

No OpenAI calls (agents/RAG mocked). Assertions compare labels, never tokens.
"""

import base64
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import jwt
import pytest

import mcp_server.server as mcp_server
from services.auth import JWT_ISSUER, create_access_token, get_user, load_users
from services.request_context import (
    REQUEST_ID_META_KEY,
    TOKEN_META_KEY,
    current_access_token,
    request_context,
)

AC5_CLAIM = "CLM-2024-2019"   # bob allowed, alice denied
SHARED_CLAIM = "CLM-2024-1800"  # alice (assigned) and bob (senior) allowed


def decode(token, secret):
    return jwt.decode(token, secret, algorithms=["HS256"], issuer=JWT_ISSUER)


def signed(secret, **claims):
    now = datetime.now(timezone.utc)
    payload = {"iss": JWT_ISSUER, "iat": now, "exp": now + timedelta(minutes=5), **claims}
    return jwt.encode(payload, secret, algorithm="HS256")


def tamper_payload(token, **changes):
    """Change payload claims but keep the original signature (forgery attempt)."""
    header, payload, signature = token.split(".")
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    data.update(changes)
    new_payload = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    return f"{header}.{new_payload}.{signature}"


def mcp_call(tool, claim_id, token):
    ctx = SimpleNamespace(request_context=SimpleNamespace(meta={TOKEN_META_KEY: token}))
    return getattr(mcp_server, tool)(claim_id, ctx)


# --- 1-2. Cognito-style claims, existing claims unchanged ----------------------

@pytest.mark.parametrize("user_id", ["alice", "bob", "carol", "david", "eve"])
def test_token_has_cognito_groups_from_instructor_data(api_env, user_id):
    claims = decode(create_access_token(get_user(user_id)), api_env["jwt_secret"])
    expected_group = load_users()[user_id]["group"]

    assert claims["cognito:groups"] == [expected_group]
    assert claims["group"] == expected_group          # kept for compatibility
    assert claims["sub"] == user_id
    assert claims["iss"] == JWT_ISSUER
    assert claims["exp"] - claims["iat"] == 30 * 60


def test_login_endpoint_issues_cognito_groups(client, api_env):
    response = client.post("/token", data={"username": "bob", "password": api_env["passwords"]["bob"]})
    claims = decode(response.json()["access_token"], api_env["jwt_secret"])
    assert claims["cognito:groups"] == ["senior-adjuster"]


# --- 3-4. Group claims cannot elevate permissions ------------------------------

def test_validly_signed_elevated_group_claims_are_ignored(client, api_env, audit_records):
    """Even a correctly signed token claiming senior-adjuster gives alice nothing extra."""
    elevated = signed(api_env["jwt_secret"], sub="alice",
                      **{"cognito:groups": ["senior-adjuster"], "group": "senior-adjuster"})

    with patch("api.main.run_claim_workflow") as workflow:
        response = client.post(f"/claims/{AC5_CLAIM}/recommendation",
                               headers={"Authorization": f"Bearer {elevated}"})
    assert response.status_code == 403
    workflow.assert_not_called()
    [decision] = [r for r in audit_records() if r["event"] == "authorization"]
    assert decision["user_group"] == "adjuster"  # from instructor data, not the token

    for tool in ("get_claim", "get_policy", "get_documents"):
        assert mcp_call(tool, AC5_CLAIM, elevated)["error"]["code"] == "FORBIDDEN"


def test_tampered_group_claims_fail_signature_check(client, api_env, login):
    alice_token = login("alice")["Authorization"].split()[1]
    tampered = tamper_payload(alice_token, **{"cognito:groups": ["senior-adjuster"],
                                              "group": "senior-adjuster"})

    with patch("api.main.run_claim_workflow") as workflow:
        response = client.post(f"/claims/{AC5_CLAIM}/recommendation",
                               headers={"Authorization": f"Bearer {tampered}"})
    assert response.status_code == 401
    workflow.assert_not_called()
    assert mcp_call("get_claim", AC5_CLAIM, tampered)["error"]["code"] == "UNAUTHENTICATED"


def test_token_without_group_claims_still_authorizes_from_instructor_data(client, api_env):
    """Group claims are not required: bob's access comes from the instructor data."""
    bare = signed(api_env["jwt_secret"], sub="bob")
    with patch("api.main.run_claim_workflow", return_value={"recommendation": "NEEDS_REVIEW"}):
        response = client.post(f"/claims/{AC5_CLAIM}/recommendation",
                               headers={"Authorization": f"Bearer {bare}"})
    assert response.status_code == 200
    assert mcp_call("get_claim", AC5_CLAIM, bare)["claim_id"] == AC5_CLAIM


# --- 5. Concurrent requests never share or swap JWTs ---------------------------

def test_request_context_is_isolated_between_threads():
    barrier = threading.Barrier(2, timeout=10)

    def worker(token):
        with request_context(None, f"req-{token}", access_token=token):
            barrier.wait()  # both contexts active at the same time
            return current_access_token.get()

    with ThreadPoolExecutor(max_workers=2) as pool:
        seen = list(pool.map(worker, ["token-alice", "token-bob"]))

    assert seen == ["token-alice", "token-bob"]
    assert current_access_token.get() is None  # nothing leaks out of the context


def test_concurrent_api_requests_forward_only_their_own_jwt(client, login, audit_records, monkeypatch):
    """Alice and Bob call the API at the same time; both requests are held
    together inside their MCP calls. Each MCP call must carry its own caller's
    JWT: a swap would show up as the wrong user_id, or as FORBIDDEN for alice
    on Bob's claim."""
    import mcp_client.client as mcp_client_module

    alice, bob = login("alice"), login("bob")
    barrier = threading.Barrier(2, timeout=30)
    first_call = threading.local()
    real_request_meta = mcp_client_module.request_meta

    def overlapping_request_meta(*args, **kwargs):
        if not getattr(first_call, "done", False):
            first_call.done = True
            barrier.wait()  # both requests are now inside the workflow concurrently
        return real_request_meta(*args, **kwargs)

    monkeypatch.setattr(mcp_client_module, "request_meta", overlapping_request_meta)
    extracted = MagicMock()
    extracted.incident_date = None

    with (
        patch("claimsense_agents.run_claim_workflow.Runner.run_sync") as runner,
        patch("claimsense_agents.run_claim_workflow.search_policy"),
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        runner.return_value.final_output = extracted
        alice_future = pool.submit(client.post, f"/claims/{SHARED_CLAIM}/recommendation", headers=alice)
        bob_future = pool.submit(client.post, f"/claims/{AC5_CLAIM}/recommendation", headers=bob)
        alice_response, bob_response = alice_future.result(timeout=120), bob_future.result(timeout=120)

    assert (alice_response.status_code, bob_response.status_code) == (200, 200)

    by_request = {}
    for record in audit_records():
        if record["event"] == "mcp_call":
            by_request.setdefault(record["request_id"], []).append(record)

    request_ids = {alice_response.headers["X-Request-ID"], bob_response.headers["X-Request-ID"]}
    assert set(by_request) == request_ids, "MCP calls carried another request's metadata"
    alice_calls = by_request[alice_response.headers["X-Request-ID"]]
    bob_calls = by_request[bob_response.headers["X-Request-ID"]]
    assert [(r["tool"], r["user_id"], r["resource_id"], r["result"]) for r in alice_calls] == [
        (tool, "alice", SHARED_CLAIM, "allowed") for tool in ("get_claim", "get_policy", "get_documents")]
    assert [(r["tool"], r["user_id"], r["resource_id"], r["result"]) for r in bob_calls] == [
        (tool, "bob", AC5_CLAIM, "allowed") for tool in ("get_claim", "get_policy", "get_documents")]
