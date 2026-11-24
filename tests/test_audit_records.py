"""Step 8B-2: audit record shape (SoW MCP contract AuditRecord) and content safety.

AuditRecord fields: timestamp, request_id, user_id, user_group, tool,
resource_id, result (allowed|denied|error), reason, contract_version.
Audit logs hold ids, not content: no passwords, JWTs or claim data.
"""

import json
import re
from unittest.mock import MagicMock, patch

import pytest

from services.access_audit import CONTRACT_VERSION, log_access_event

SOW_AUDIT_FIELDS = {
    "timestamp", "request_id", "user_id", "user_group", "tool",
    "resource_id", "result", "reason", "contract_version",
}
JWT_PATTERN = re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+")
AC5_URL = "/claims/CLM-2024-2019/recommendation"


# --- Unit tests ----------------------------------------------------------------

def test_every_record_has_sow_fields_and_contract_version(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_ACCESS_AUDIT_FILE", str(tmp_path / "audit.jsonl"))

    record = log_access_event(
        "mcp_call", action="get_claim", tool="get_claim", user_id="bob",
        user_group="senior-adjuster", resource_id="CLM-2024-2019", result="allowed",
    )

    assert SOW_AUDIT_FIELDS <= set(record)
    assert record["contract_version"] == CONTRACT_VERSION
    assert json.loads((tmp_path / "audit.jsonl").read_text()) == record


@pytest.mark.parametrize("result", ["allowed", "denied", "error"])
def test_mcp_results_allowed(tmp_path, monkeypatch, result):
    monkeypatch.setenv("CLAIMSENSE_ACCESS_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    assert log_access_event("mcp_call", action="get_claim", result=result)["result"] == result


def test_mcp_result_success_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_ACCESS_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    with pytest.raises(ValueError):
        log_access_event("mcp_call", action="get_claim", result="success")


# --- End-to-end: real login, real MCP subprocess, agents/RAG mocked -------------

@pytest.fixture
def full_flow_log(client, api_env, login, audit_records):
    """Run logins (good and bad), a bad token, and the AC-5 requests; return log text."""
    alice_headers = login("alice")
    bob_headers = login("bob")
    client.post("/token", data={"username": "bob", "password": "WrongPassword-123!"})
    client.post(AC5_URL, headers={"Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.e30.forged"})

    extracted = MagicMock()
    extracted.incident_date = None
    with (
        patch("claimsense_agents.run_claim_workflow.Runner.run_sync") as runner,
        patch("claimsense_agents.run_claim_workflow.search_policy"),
    ):
        runner.return_value.final_output = extracted
        assert client.post(AC5_URL, headers=alice_headers).status_code == 403
        assert client.post(AC5_URL, headers=bob_headers).status_code == 200

    return {
        "text": api_env["access_audit_path"].read_text(encoding="utf-8"),
        "records": audit_records(),
        "tokens": [h["Authorization"].split()[1] for h in (alice_headers, bob_headers)],
    }


def test_full_flow_records_have_sow_fields(full_flow_log):
    records = full_flow_log["records"]
    assert {r["event"] for r in records} == {
        "login", "token_validation", "authorization", "workflow", "mcp_call",
    }
    for record in records:
        assert SOW_AUDIT_FIELDS <= set(record)
        assert record["contract_version"] == CONTRACT_VERSION

    mcp = [r for r in records if r["event"] == "mcp_call"]
    assert len(mcp) == 3
    assert all(r["result"] in {"allowed", "denied", "error"} for r in mcp)
    assert all(r["user_group"] == "senior-adjuster" for r in mcp)

    groups = {(r["event"], r["user_id"]): r["user_group"] for r in records if r["user_id"]}
    assert groups[("authorization", "alice")] == "adjuster"
    assert groups[("authorization", "bob")] == "senior-adjuster"


def test_audit_log_contains_no_passwords_jwts_or_claim_content(full_flow_log, api_env):
    # Assertions compare only labels, so a failure never prints a sensitive value.
    text = full_flow_log["text"]

    with open("data/instructor/claimsense_data.json", encoding="utf-8") as file:
        data = json.load(file)
    claim = next(c for c in data["claims"] if c["claim_id"] == "CLM-2024-2019")
    policy = next(p for p in data["policies"] if p["policy_id"] == claim["policy_id"])

    sensitive = {
        **{f"password:{user}": pw for user, pw in api_env["passwords"].items()},
        "password:wrong": "WrongPassword-123!",
        **{f"jwt:{i}": token for i, token in enumerate(full_flow_log["tokens"])},
        "jwt_secret": api_env["jwt_secret"],
        "holder": claim["holder"],
        "holder_first": policy["holder_first"],
        "holder_last": policy["holder_last"],
        "vehicle_vin": claim["vehicle_vin"],
        "incident_description": claim["incident_description"],
        "damage_description": claim["damage_description"],
    }
    leaked = [label for label, value in sensitive.items() if str(value).lower() in text.lower()]
    assert leaked == [], "sensitive values found in audit log"
    assert JWT_PATTERN.search(text) is None, "JWT-shaped string found in audit log"
