"""Step 5.3D: the legacy decision log (logs/claim_audit.jsonl) holds structured
metadata only - never model text, document content, JWTs or personal data.

Runs the real workflow with MCP, RAG and agents mocked (no OpenAI), planting
unique markers in every untrusted or sensitive input and output.
"""

import json

import pytest

from claimsense_agents.coverage_recommendation_agent import coverage_agent
from claimsense_agents.final_recommendation_agent import final_recommendation_agent
from claimsense_agents.fraud_siu_agent import fraud_siu_agent
from services import audit_logger
from services.request_context import request_context
from test_workflow_business_rules import (  # noqa: F401  (isolated_audit is a fixture)
    ELIGIBLE_ID,
    SIU_ID,
    clean_outputs,
    isolated_audit,
    record,
    run,
)

FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhbGljZSJ9.decision-log-test-signature"
MODEL_MARKER = "MODEL-PROSE-MARKER"
DOC_MARKER = "DOCUMENT-CONTENT-MARKER"


def log_lines(path):
    return path.read_text(encoding="utf-8")


def marker_outputs(claim, **final_changes):
    return clean_outputs(claim["incident_date"], **{
        coverage_agent.name: {"reasoning": f"{MODEL_MARKER} coverage"},
        fraud_siu_agent.name: {"reasoning": f"{MODEL_MARKER} fraud", "fraud_indicators": []},
        final_recommendation_agent.name: {"summary": f"{MODEL_MARKER} summary",
                                          "coverage_reasoning": f"{MODEL_MARKER} cr",
                                          "fraud_reasoning": f"{MODEL_MARKER} fr", **final_changes},
    })


@pytest.mark.parametrize("claim_id, final_changes", [
    (ELIGIBLE_ID, {}),                                                     # validated -> approve
    (ELIGIBLE_ID, {"summary": f"{MODEL_MARKER} The claim has been approved."}),  # invalid output
    (SIU_ID, {}),                                                          # mandatory route
])
def test_decision_log_contains_no_model_text_documents_tokens_or_personal_data(
        isolated_audit, claim_id, final_changes):
    claim, policy = record(claim_id)
    documents = [{"document_id": d["document_id"], "content": f"{DOC_MARKER} {claim['incident_date']}"}
                 for d in claim["documents"][:2]]
    with request_context("alice", "req-decision-log", "adjuster", access_token=FAKE_JWT):
        result, _, _, _ = run(claim, policy, documents=documents, outputs=marker_outputs(claim, **final_changes))

    text = log_lines(isolated_audit)
    for forbidden in (MODEL_MARKER, DOC_MARKER, FAKE_JWT, "req-decision-log", claim["holder"],
                      policy["holder_first"], policy["holder_last"], claim["incident_description"],
                      claim["damage_description"]):
        assert forbidden not in text
    for user in claim["access"]:
        assert f'"{user}"' not in text

    entry = json.loads(text.splitlines()[-1])
    assert entry["claim_id"] == claim_id
    assert entry["decision"] == result["decision"]
    assert entry["engine"] == result["engine"]
    assert entry["gate_fired"] == result["gate_fired"]
    assert entry["rule_reason_codes"] == [r["code"] for r in result["business_rules"]["reasons"]]
    assert entry["reason"] == ";".join(entry["rule_reason_codes"])
    assert entry["output_validation_status"] == result["output_validation"]["status"]
    assert entry["agent_model"] == result["model_config"]["agent_model"]
    assert entry["human_review_required"] is True


def test_free_text_in_code_fields_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(audit_logger, "AUDIT_FILE", tmp_path / "claim_audit.jsonl")
    entry = audit_logger.log_claim_decision({
        "claim_id": "CLM-2024-1800",
        "decision": "approve because the insured Jane Doe said so",   # prose in a code field
        "engine": "rules",
        "summary": "Jane Doe summary",                                   # never logged
        "reason": "free text reason",                                    # never logged
        "fraud_siu": {"reasoning": "free text"},
        "cited_clause_ids": ["CLS-COLL-001", "not a clause id at all"],
        "additional_concerns": ["fraud_agent:REFER_SIU", f"{FAKE_JWT} " * 3],
        "uncertainty": "yes",
    })
    text = (tmp_path / "claim_audit.jsonl").read_text()
    assert "Jane Doe" not in text and "free text" not in text and FAKE_JWT not in text
    assert entry["decision"] is None and entry["engine"] == "rules"
    assert entry["cited_clause_ids"] == ["CLS-COLL-001"]
    assert entry["additional_concerns"] == ["fraud_agent:REFER_SIU"]
    assert entry["uncertainty"] is None and entry["reason"] is None


def test_legacy_minimal_result_still_logs(tmp_path, monkeypatch):
    """Existing callers that pass the Milestone 3 shape keep working."""
    monkeypatch.setattr(audit_logger, "AUDIT_FILE", tmp_path / "claim_audit.jsonl")
    entry = audit_logger.log_claim_decision({"claim_id": "CLM-2024-1800", "recommendation": "NEEDS_REVIEW",
                                             "decision_source": "DETERMINISTIC_FALLBACK",
                                             "summary": "model text", "human_review_required": True})
    assert entry["recommendation"] == "NEEDS_REVIEW"
    assert entry["decision_source"] == "DETERMINISTIC_FALLBACK"
    assert entry["human_review_required"] is True
    assert "model text" not in (tmp_path / "claim_audit.jsonl").read_text()
