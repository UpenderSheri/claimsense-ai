"""Step 5.7B.4G (ADR-025, PA-REN-1): deterministic CLS-PER-006 renewal evidence.
Classifier unit tests and workflow tests (MCP, retrieval and agents mocked;
no OpenAI). Fixtures are SYNTHETIC; no case id, amount or label is used by the
application.
"""

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from test_workflow_business_rules import CLAUSES, ELIGIBLE_ID, clean_outputs, record, run
from test_workflow_validation_and_exceptions import RECEIPT_ID, exception_outputs, renewal_case

from claimsense_agents.document_reader_agent import document_reader_agent
from claimsense_eval import checkpoint
from claimsense_eval import diagnostics as dx
from claimsense_eval.scoring import CaseOutcome, CaseScore
from services import business_rules as br
from services.policy_exceptions import (
    EVIDENCED,
    INCOMPLETE,
    INVALID,
    NONE,
    classify_renewal_evidence,
)

POLICY = {"policy_id": "POL-TST-00001", "policy_start": "2023-04-25", "policy_end": "2024-04-25"}
LOSS = "2024-05-03"


def receipt_claim(*receipts, incident=LOSS):
    """receipts: (text_or_None, ocr_status, claim_id_override_or_None)"""
    docs, inventory = [], []
    for n, (text, status, owner) in enumerate(receipts, 1):
        doc_id = f"DOC-9{n:04d}"
        inventory.append({"document_id": doc_id, "claim_id": owner or "SYN-TST-0001",
                          "document_type": "PREMIUM_RECEIPT", "ocr_status": status})
        docs.append({"document_id": doc_id, "content": text if status == "Completed" else None})
    claim = {"claim_id": "SYN-TST-0001", "policy_id": POLICY["policy_id"], "incident_date": incident,
             "documents": inventory}
    return classify_renewal_evidence(claim, POLICY, docs)


def one(text, status="Completed"):
    return receipt_claim((text, status, None))


OWN = POLICY["policy_id"]


# --- Classifier -------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    f"Renewal premium for policy {OWN} received 2024-04-20.",
    f"Renewal premium for policy {OWN} received April 20, 2024. Processing status: not yet processed.",
    f"Policy {OWN}: renewal premium paid on 20 April 2024.",
    f"Renewal premium, policy {OWN}. Received Apr 20, 2024.",
])
def test_valid_pre_loss_renewal_receipt_is_evidenced(text):
    evidence = one(text)
    assert (evidence.state, evidence.reasons) == (EVIDENCED, ("received_before_loss",))


@pytest.mark.parametrize("text, status, reason", [
    (None, "Pending", "receipt_text_unavailable"),
    (None, "Failed", "receipt_text_unavailable"),
    ("   ", "Completed", "receipt_text_unavailable"),
    (f"Premium for policy {OWN} received 2024-04-20.", "Completed", "renewal_wording_missing"),
    ("Renewal premium received 2024-04-20.", "Completed", "policy_not_identified"),
    (f"Renewal premium for policy {OWN} and POL-OTH-00002 received 2024-04-20.", "Completed",
     "policy_ownership_conflict"),
    (f"Renewal premium for policy {OWN}. Date received: illegible.", "Completed", "received_date_missing"),
    (f"Renewal premium for policy {OWN} received 04/20/2024.", "Completed", "received_date_missing"),  # ambiguous
    (f"Renewal premium for policy {OWN} received 2024-04-20. Second payment received 2024-04-28.", "Completed",
     "received_dates_conflict"),
    (f"Renewal premium for policy {OWN}. Amount due by 2024-04-20.", "Completed", "received_date_missing"),
    (f"Renewal premium for policy {OWN}. Payment scheduled to be received 2024-04-20.", "Completed",
     "received_date_missing"),
    (f"Renewal premium for policy {OWN}. Receipt created 2024-04-20.", "Completed", "received_date_missing"),
    (f"Renewal premium for policy {OWN} received 2024-04-20. The payment was returned unpaid.", "Completed",
     "payment_failure_reported"),
    (f"Renewal premium for policy {OWN}: payment attempt on 2024-04-20 was declined.", "Completed",
     "payment_failure_reported"),
    (f"Renewal premium for policy {OWN} received 2022-04-20.", "Completed", "received_before_policy_start"),
])
def test_incomplete_receipt_evidence(text, status, reason):
    evidence = one(text, status)
    assert (evidence.state, evidence.reasons) == (INCOMPLETE, (reason,))


@pytest.mark.parametrize("text, reason", [
    (f"Renewal premium for policy {OWN} received {LOSS}.", "received_on_or_after_loss"),        # same day
    (f"Renewal premium for policy {OWN} received 2024-05-05.", "received_on_or_after_loss"),    # after
    ("Renewal premium for policy POL-OTH-00002 received 2024-04-20.", "receipt_for_another_policy"),
])
def test_contradictory_receipt_evidence_is_invalid(text, reason):
    evidence = one(text)
    assert (evidence.state, evidence.reasons) == (INVALID, (reason,))


def test_several_receipts():
    good = (f"Renewal premium for policy {OWN} received 2024-04-20.", "Completed", None)
    late = (f"Renewal premium for policy {OWN} received 2024-05-05.", "Completed", None)
    assert receipt_claim(good, good).state == EVIDENCED
    assert receipt_claim(late, late).state == INVALID
    mixed = receipt_claim(good, late)
    assert mixed.state == INCOMPLETE and mixed.reasons[0] == "receipts_conflict"
    assert receipt_claim(good, (None, "Pending", None)).state == INCOMPLETE


def test_only_receipts_of_this_claims_inventory_count():
    foreign = (f"Renewal premium for policy {OWN} received 2024-04-20.", "Completed", "CLM-OTHER-0001")
    assert receipt_claim(foreign).state == NONE
    assert receipt_claim().state == NONE


# --- Workflow ---------------------------------------------------------------------------------

def test_expired_policy_without_a_receipt_is_denied():
    claim, policy = record(ELIGIBLE_ID)
    end = date.fromisoformat(policy["policy_end"])
    claim["incident_date"] = (end + timedelta(days=15)).isoformat()                 # SYNTHETIC variant
    documents = [{"document_id": "DOC-00001", "content": f"Loss occurred on {claim['incident_date']}."}]
    result, *_ = run(claim, policy, documents=documents)
    assert result["decision"] == br.DENY and result["renewal_evidence"]["state"] == NONE
    assert result["business_rules_with_exception"] is None


def test_evidenced_renewal_gives_review_with_a_conditional_deterministic_figure():
    claim, policy, documents, received = renewal_case()
    result, *_ = run(claim, policy, documents=documents, clauses=CLAUSES,
                     outputs=exception_outputs(claim, received=received))
    assert result["decision"] == br.FLAG_REVIEW                                   # never approval
    evidence = result["renewal_evidence"]
    assert evidence["state"] == EVIDENCED and evidence["payable_conditional_on_adjuster_confirmation"] is True
    assert "conditional on the adjuster confirming" in result["reason"]
    # The figure is the deterministic formula: max(min(estimate, ACV) - deductible, 0).
    expected = br.evaluate(claim, policy, renewal_premium_evidenced=True).figures.net_payable_usd
    deductible = Decimal(policy["collision_deductible_usd"])
    formula = max(min(Decimal(claim["repair_estimate_usd"]), Decimal(claim["vehicle_acv_usd"])) - deductible, 0)
    assert Decimal(result["business_rules_with_exception"]["figures"]["net_payable_usd"]) == expected == formula
    assert result["business_rules"]["figures"]["net_payable_usd"] is None           # the denial computed none


def test_incomplete_evidence_reviews_without_a_figure_and_never_approves():
    claim, policy, documents, received = renewal_case(names_policy=False)          # ownership not shown
    result, *_ = run(claim, policy, documents=documents, clauses=CLAUSES,
                     outputs=exception_outputs(claim, received=received))
    assert result["decision"] == br.FLAG_REVIEW and result["renewal_evidence"]["state"] == INCOMPLETE
    assert result["business_rules_with_exception"] is None
    assert "policy_exception_agent_disagrees:reported_by_agent" in result["additional_concerns"]


def test_an_unverified_incident_date_never_establishes_the_renewal():
    claim, policy, documents, received = renewal_case()
    outputs = exception_outputs(claim, received=received)
    outputs[document_reader_agent.name] = outputs[document_reader_agent.name].model_copy(
        update={"incident_date": "1999-01-01"})
    result, *_ = run(claim, policy, documents=documents, clauses=CLAUSES, outputs=outputs)
    assert result["decision"] == br.FLAG_REVIEW
    assert result["renewal_evidence"]["applied"] is False and result["business_rules_with_exception"] is None


def test_incomplete_evidence_does_not_lift_a_liability_only_denial():
    claim, policy, documents, _ = renewal_case(receipt_status="Pending")
    policy["coverage_type"] = "Liability Only"
    result, *_ = run(claim, policy, documents=documents, clauses=CLAUSES)
    assert result["decision"] == br.DENY and result["renewal_evidence"]["state"] == INCOMPLETE
    assert "liability_only_first_party" in result["reason"]


@pytest.mark.parametrize("changes, decision, route", [
    ({"fraud_risk_score": "0.91"}, br.ROUTE_SPECIALIST, br.SIU),                  # gate 1 before gate 2
    ({"repair_estimate_usd": "24000", "vehicle_acv_usd": "25000"}, br.ROUTE_SPECIALIST, br.TOTAL_LOSS_APPRAISER),
])
def test_mandatory_specialist_precedence(changes, decision, route):
    claim, policy, documents, received = renewal_case(**changes)
    result, *_ = run(claim, policy, documents=documents, clauses=CLAUSES,
                     outputs=exception_outputs(claim, received=received))
    assert (result["decision"], result["specialist_route"]) == (decision, route)


def test_in_period_claims_are_not_classified_and_still_approve():
    claim, policy = record(ELIGIBLE_ID)
    result, *_ = run(claim, policy)
    assert result["decision"] == br.APPROVE and result["renewal_evidence"] is None


# --- Diagnostics and privacy ---------------------------------------------------------------------

def test_renewal_codes_are_allowlisted_and_the_card_holds_no_receipt_text():
    claim, policy, documents, received = renewal_case()
    result, *_ = run(claim, policy, documents=documents, clauses=CLAUSES,
                     outputs=exception_outputs(claim, received=received))
    codes = [c for c in result["additional_concerns"] if c.startswith(("renewal_evidence", "policy_exception"))]
    assert codes and all(dx.is_allowed(c) for c in codes)
    assert "renewal_evidence:evidenced:received_before_loss" in codes
    assert "Amount paid" not in json.dumps(result["renewal_evidence"])
    for bad in ("renewal_evidence:evidenced:the receipt says paid", "policy_exception_agent_disagrees:maybe"):
        assert not dx.is_allowed(bad)


def test_checkpoint_keeps_only_controlled_renewal_fields():
    tampered = {"renewal_evidence": {"state": "evidenced", "reasons": ["received_before_loss", "free text"],
                                     "document_ids": [RECEIPT_ID, "Jordan Example"], "applied": True,
                                     "payable_conditional_on_adjuster_confirmation": True, "quote": "paid"}}
    record_ = checkpoint.record_of(CaseOutcome("SYN-1", "live", 200, tampered, 1.0), CaseScore("SYN-1", "pass"))
    assert record_["result"]["renewal_evidence"] == {
        "state": "evidenced", "reasons": ["received_before_loss"], "document_ids": [RECEIPT_ID], "applied": True,
        "payable_conditional_on_adjuster_confirmation": True}


def test_evidence_the_agent_did_not_report_is_recorded_as_a_disagreement():
    claim, policy, documents, _ = renewal_case()
    result, *_ = run(claim, policy, documents=documents, clauses=CLAUSES)           # agent reports nothing
    assert result["renewal_evidence"]["state"] == EVIDENCED and result["decision"] == br.FLAG_REVIEW
    assert "policy_exception_agent_disagrees:not_reported_by_agent" in result["additional_concerns"]
