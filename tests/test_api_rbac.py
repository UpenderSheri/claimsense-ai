"""Milestone 4: API authorization (SoW AC-5 two-user RBAC test).

The workflow is mocked here; test_api_mcp_audit.py covers the real MCP path.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import jwt

from services.auth import JWT_ISSUER

AC5_URL = "/claims/CLM-2024-2019/recommendation"  # assigned to david
GENERIC_403 = "Access to this claim is denied."
FAKE_RESULT = {
    "claim_id": "CLM-2024-2019",
    "recommendation": "NEEDS_REVIEW",
    "decision_source": "DETERMINISTIC_FALLBACK",
    "human_review_required": True,
}


def test_ac5_alice_403_bob_200(client, login, audit_records):
    with patch("api.main.run_claim_workflow", return_value=FAKE_RESULT) as workflow:
        alice = client.post(AC5_URL, headers=login("alice"))
        assert alice.status_code == 403
        assert alice.json() == {"detail": GENERIC_403}
        workflow.assert_not_called()  # denied before MCP / RAG / agents

        bob = client.post(AC5_URL, headers=login("bob"))
        assert bob.status_code == 200
        assert bob.json() == FAKE_RESULT
        workflow.assert_called_once_with("CLM-2024-2019")

    decisions = [r for r in audit_records() if r["event"] == "authorization"]
    assert [(r["user_id"], r["result"]) for r in decisions] == [
        ("alice", "denied"),
        ("bob", "allowed"),
    ]
    # Detailed reason is audited but never returned to the client.
    assert decisions[0]["reason"] == "Claim is assigned to david, not alice."
    assert "david" not in alice.text


def test_forged_group_claim_is_ignored(client, api_env):
    """A validly signed token claiming senior-adjuster does not upgrade alice."""
    now = datetime.now(timezone.utc)
    token = jwt.encode(
        {
            "sub": "alice",
            "group": "senior-adjuster",
            "iss": JWT_ISSUER,
            "iat": now,
            "exp": now + timedelta(minutes=5),
        },
        api_env["jwt_secret"],
        algorithm="HS256",
    )

    with patch("api.main.run_claim_workflow") as workflow:
        response = client.post(AC5_URL, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 403
    workflow.assert_not_called()


def test_unknown_claim_gets_same_generic_403(client, login):
    with patch("api.main.run_claim_workflow") as workflow:
        response = client.post("/claims/CLM-9999-0000/recommendation", headers=login("bob"))

    assert response.status_code == 403
    assert response.json() == {"detail": GENERIC_403}
    workflow.assert_not_called()


def test_workflow_success_is_audited_with_request_id(client, login, audit_records):
    with patch("api.main.run_claim_workflow", return_value=FAKE_RESULT):
        response = client.post(AC5_URL, headers=login("bob"))

    request_id = response.headers["X-Request-ID"]
    [workflow_record] = [r for r in audit_records() if r["event"] == "workflow"]
    assert workflow_record["user_id"] == "bob"
    assert workflow_record["request_id"] == request_id
    assert workflow_record["result"] == "success"
    assert workflow_record["reason_code"] == "NEEDS_REVIEW"


def test_workflow_failure_returns_generic_500_and_is_audited(client, login, audit_records):
    with patch("api.main.run_claim_workflow", side_effect=RuntimeError("secret detail")):
        response = client.post(AC5_URL, headers=login("bob"))

    assert response.status_code == 500
    assert response.json() == {"detail": "Claim workflow failed."}
    assert "secret detail" not in response.text

    [workflow_record] = [r for r in audit_records() if r["event"] == "workflow"]
    assert workflow_record["result"] == "error"
    assert workflow_record["reason"] == "RuntimeError"


def test_health_needs_no_auth(client):
    assert client.get("/health").json() == {"status": "ok"}
