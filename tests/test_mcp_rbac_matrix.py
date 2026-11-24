"""Step 9A-1: the W4 RBAC matrix enforced inside the MCP server.

5 instructor users x 20 claims = 100 cases, each for get_claim and get_policy
(200 tool calls). Expected decisions come from claims[].access in the
instructor data. Release-blocking: any data returned for a denied pair.
(get_documents is covered by targeted tests to keep the suite fast.)
"""

import json
import secrets
from pathlib import Path
from types import SimpleNamespace

import pytest

import mcp_server.server as server
from mcp_server.access import REQUEST_ID_META_KEY, TOKEN_META_KEY
from services.auth import create_access_token, get_user

DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "data" / "instructor" / "claimsense_data.json")
    .read_text(encoding="utf-8")
)
USERS = list(DATA["users"])
POLICY_OF = {c["claim_id"]: c["policy_id"] for c in DATA["claims"]}
MATRIX = [(user, claim["claim_id"], claim["access"][user]["allowed"])
          for claim in DATA["claims"] for user in USERS]


@pytest.fixture(scope="module")
def matrix_env(tmp_path_factory):
    audit = tmp_path_factory.mktemp("mcp_matrix") / "access_audit.jsonl"
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("CLAIMSENSE_JWT_SECRET", secrets.token_urlsafe(48))
        mp.setenv("CLAIMSENSE_ACCESS_AUDIT_FILE", str(audit))
        tokens = {user: create_access_token(get_user(user)) for user in USERS}
        yield {"tokens": tokens, "audit": audit}


def test_matrix_has_100_cases_with_both_outcomes():
    assert len(MATRIX) == 100
    assert 0 < sum(allowed for _, _, allowed in MATRIX) < 100


@pytest.mark.parametrize("tool", ["get_claim", "get_policy"])
@pytest.mark.parametrize(
    "user, claim_id, allowed", MATRIX,
    ids=[f"{u}-{c}-{'allow' if a else 'deny'}" for u, c, a in MATRIX],
)
def test_mcp_rbac_matrix(matrix_env, tool, user, claim_id, allowed):
    request_id = f"{tool}-{user}-{claim_id}"
    ctx = SimpleNamespace(request_context=SimpleNamespace(meta={
        TOKEN_META_KEY: matrix_env["tokens"][user], REQUEST_ID_META_KEY: request_id}))

    result = getattr(server, tool)(claim_id, ctx)

    if allowed:
        key, expected = ("claim_id", claim_id) if tool == "get_claim" else ("policy_id", POLICY_OF[claim_id])
        assert result.get(key) == expected
    else:
        assert set(result) == {"error"}  # no data for a denied pair
        assert result["error"]["code"] == "FORBIDDEN"

    [record] = [json.loads(line) for line in matrix_env["audit"].read_text().splitlines()
                if json.loads(line)["request_id"] == request_id]
    assert (record["user_id"], record["tool"], record["resource_id"]) == (user, tool, claim_id)
    assert record["result"] == ("allowed" if allowed else "denied")
