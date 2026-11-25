"""Step 5.3C: the API access-audit record carries the recommendation outcome
(decision, specialist_route, engine, gate_fired) - codes only, never prompts,
model prose, document text or tokens. The workflow is patched: no MCP/OpenAI."""

import json
from unittest.mock import patch

from services.access_audit import log_access_event

CLAIM_URL = "/claims/CLM-2024-1800/recommendation"
PROSE = "MODEL-PROSE-MUST-NOT-BE-AUDITED"
DOC_TEXT = "DOCUMENT-TEXT-MUST-NOT-BE-AUDITED"

FAKE_RESULT = {
    "claim_id": "CLM-2024-1800",
    "recommendation": "NEEDS_REVIEW",
    "decision": "route_specialist",
    "specialist_route": "TOTAL_LOSS_APPRAISER",
    "engine": "model_assisted",
    "gate_fired": "total_loss",
    "decision_source": "MODEL_WITH_DETERMINISTIC_VALIDATION",
    "summary": PROSE,
    "reason": f"{PROSE} {DOC_TEXT}",
    "human_review_required": True,
}


def workflow_record(audit_records):
    return next(r for r in audit_records() if r["event"] == "workflow")


def test_success_record_has_decision_fields_and_existing_fields(client, login, audit_records):
    headers = login("alice")
    with patch("api.main.run_claim_workflow", return_value=FAKE_RESULT):
        response = client.post(CLAIM_URL, headers=headers)
    assert response.status_code == 200

    record = workflow_record(audit_records)
    assert record["decision"] == "route_specialist"
    assert record["specialist_route"] == "TOTAL_LOSS_APPRAISER"
    assert record["engine"] == "model_assisted"
    assert record["gate_fired"] == "total_loss"
    # Existing fields are unchanged.
    assert record["reason_code"] == "NEEDS_REVIEW"
    assert record["reason"] == "MODEL_WITH_DETERMINISTIC_VALIDATION"
    assert record["result"] == "success" and record["user_id"] == "alice"

    raw = json.dumps(audit_records())
    token = headers["Authorization"].split()[1]
    for forbidden in (PROSE, DOC_TEXT, token):
        assert forbidden not in raw


def test_failures_keep_decision_fields_empty(client, login, audit_records):
    with patch("api.main.run_claim_workflow", side_effect=RuntimeError("secret detail")):
        response = client.post(CLAIM_URL, headers=login("alice"))
    assert response.status_code == 500
    record = workflow_record(audit_records)
    assert (record["decision"], record["specialist_route"], record["engine"], record["gate_fired"]) == (None,) * 4
    assert "secret detail" not in json.dumps(audit_records())


def test_other_events_have_the_fields_present_but_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_ACCESS_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    record = log_access_event("login", action="login", result="success", user_id="alice")
    assert {"decision", "specialist_route", "engine", "gate_fired"} <= set(record)
    assert record["decision"] is None
