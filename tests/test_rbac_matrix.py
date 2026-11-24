"""Step 8B-1: W4 RBAC matrix (SoW risk register: "4-group x 20-claim RBAC matrix").

5 instructor users x 20 claims = 100 API requests. Expected decisions come
from the instructor dataset (claims[].access). Release-blocking condition:
any 200 for a request the instructor data denies.

The workflow is mocked: the matrix tests the API's access boundary, and a
denied request must never reach run_claim_workflow (MCP, RAG, agents).
"""

import json
import secrets
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from services.auth import create_access_token, get_user

DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "data" / "instructor" / "claimsense_data.json")
    .read_text(encoding="utf-8")
)
USERS = list(DATA["users"])
MATRIX = [
    (user, claim["claim_id"], claim["access"][user])
    for claim in DATA["claims"]
    for user in USERS
]
GENERIC_403 = {"detail": "Access to this claim is denied."}


@pytest.fixture(scope="module")
def matrix_env(tmp_path_factory):
    """One temporary JWT secret, audit file and token per user for all 100 cases."""
    tmp = tmp_path_factory.mktemp("rbac_matrix")
    audit_path = tmp / "access_audit.jsonl"

    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("CLAIMSENSE_JWT_SECRET", secrets.token_urlsafe(48))
        mp.setenv("CLAIMSENSE_ACCESS_AUDIT_FILE", str(audit_path))
        mp.setenv("CLAIMSENSE_CREDENTIALS_FILE", str(tmp / "unused.json"))
        mp.setenv("OPENAI_API_KEY", "test-key-not-real")
        mp.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9")
        mp.setattr("services.audit_logger.AUDIT_FILE", tmp / "claim_audit.jsonl")

        from api.main import app

        tokens = {user: create_access_token(get_user(user)) for user in USERS}
        with TestClient(app) as client:
            yield {"client": client, "tokens": tokens, "audit_path": audit_path}


def test_matrix_covers_100_cases_and_all_four_groups():
    assert len(USERS) == 5
    assert len(DATA["claims"]) == 20
    assert len(MATRIX) == 100
    assert {DATA["users"][u]["group"] for u in USERS} == {
        "adjuster", "senior-adjuster", "fraud-investigator", "total-loss-appraiser",
    }
    allowed = sum(rule["allowed"] for _, _, rule in MATRIX)
    assert 0 < allowed < 100  # the matrix exercises both outcomes


def test_adjusters_are_never_allowed_on_another_adjusters_claim():
    """Independent check of the instructor data: no cross-assignment read for adjusters."""
    for user, claim_id, rule in MATRIX:
        claim = next(c for c in DATA["claims"] if c["claim_id"] == claim_id)
        if DATA["users"][user]["group"] == "adjuster" and claim["assigned_adjuster"] != user:
            assert rule["allowed"] is False, f"{user} allowed on {claim_id}"


@pytest.mark.parametrize(
    "user, claim_id, rule",
    MATRIX,
    ids=[f"{u}-{c}-{'allow' if r['allowed'] else 'deny'}" for u, c, r in MATRIX],
)
def test_rbac_matrix(matrix_env, user, claim_id, rule):
    client = matrix_env["client"]
    fake_result = {"claim_id": claim_id, "recommendation": "NEEDS_REVIEW"}

    with patch("api.main.run_claim_workflow", return_value=fake_result) as workflow:
        response = client.post(
            f"/claims/{claim_id}/recommendation",
            headers={"Authorization": f"Bearer {matrix_env['tokens'][user]}"},
        )

    if rule["allowed"]:
        assert response.status_code == 200
        workflow.assert_called_once_with(claim_id)
    else:
        assert response.status_code == 403  # never 200 for a denied read
        assert response.json() == GENERIC_403
        workflow.assert_not_called()

    # The authorization decision is audited with the instructor's reason.
    request_id = response.headers["X-Request-ID"]
    records = [
        json.loads(line)
        for line in matrix_env["audit_path"].read_text().splitlines()
        if json.loads(line)["request_id"] == request_id
    ]
    [decision] = [r for r in records if r["event"] == "authorization"]
    assert decision["user_id"] == user
    assert decision["resource_id"] == claim_id
    assert decision["result"] == ("allowed" if rule["allowed"] else "denied")
    assert decision["reason"] == rule["reason"]
