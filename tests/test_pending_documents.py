"""Step 5.7B.4I (ADR-026, PA-DOC-1): pending-document policy, Document Reader
missing-information instructions and the authoritative policy_period fact.
Real workflow with MCP, retrieval and agents mocked (no OpenAI). Claims are
instructor records selected by rule, with SYNTHETIC variants marked.
"""

import copy
import json
from datetime import date, timedelta

import pytest
from test_workflow_business_rules import (
    _DATA,
    CLAUSES,
    ELIGIBLE_ID,
    LIABILITY_ID,
    SIU_ID,
    TOTAL_LOSS_ID,
    clean_outputs,
    record,
    run,
)
from test_workflow_validation_and_exceptions import exception_outputs, renewal_case

from claimsense_agents.coverage_recommendation_agent import coverage_agent
from claimsense_agents.document_reader_agent import document_reader_agent
from claimsense_eval import diagnostics as dx
from services import business_rules as br
from services.evidence_checks import pending_document_flags
from services.recommendation_policy import CONFIRMATION_LINE, POLICY_PERIOD_NOTE

READER, COVERAGE = document_reader_agent.name, coverage_agent.name


def variant(claim_id=ELIGIBLE_ID, *, inventory, texts):
    """SYNTHETIC: replace the claim's document inventory. inventory: [(type, status)];
    texts: {type: text} for Completed documents (default text states the loss date)."""
    claim, policy = record(claim_id)
    records, documents = [], []
    for n, (kind, status) in enumerate(inventory, 1):
        doc_id = f"DOC-8{n:04d}"
        records.append({"document_id": doc_id, "claim_id": claim["claim_id"], "document_type": kind,
                        "ocr_status": status})
        text = texts.get(kind, f"{kind} for the loss on {claim['incident_date']}.") if status == "Completed" else None
        documents.append({"document_id": doc_id, "document_type": kind, "ocr_status": status, "content": text})
    claim["documents"] = records
    return claim, policy, documents


BASE = [("FNOL_FORM", "Completed"), ("REPAIR_ESTIMATE", "Completed"), ("POLICE_REPORT", "Completed"),
        ("WITNESS_STATEMENT", "Completed"), ("DAMAGE_PHOTOS", "Completed")]


def with_status(kind, status, base=BASE):
    return [(k, status if k == kind else s) for k, s in base]


def estimate_text(claim):
    return f"Repair estimate for the loss on {claim['incident_date']}. GRAND TOTAL\n${float(claim['repair_estimate_usd']):,.2f}"


def decide(claim, policy, documents, **outputs):
    result, _, prompts, _ = run(claim, policy, documents=documents,
                                outputs=clean_outputs(claim["incident_date"], **outputs) if outputs else None)
    return result, prompts


# --- Supplementary and absent documents do not block -------------------------------------------

@pytest.mark.parametrize("kind", ["DAMAGE_PHOTOS", "RENTAL_RECEIPT"])
def test_pending_supplementary_document_does_not_block_and_stays_on_the_card(kind):
    claim, policy, documents = variant(inventory=with_status(kind, "Pending", BASE + [("RENTAL_RECEIPT", "Completed")]),
                                       texts={})
    documents = [{**d, "content": estimate_text(claim)} if d["document_type"] == "REPAIR_ESTIMATE" else d
                 for d in documents]
    result, _ = decide(claim, policy, documents)
    assert result["decision"] == br.APPROVE
    pending = [d for d in result["pending_documents"] if d["document_type"] == kind]
    assert pending and pending[0]["blocks_approval"] is False


def test_a_claim_without_police_report_or_witness_statement_is_not_blocked():
    claim, policy, documents = variant(inventory=[("FNOL_FORM", "Completed"), ("REPAIR_ESTIMATE", "Completed")], texts={})
    assert pending_document_flags(claim, documents) == ()
    result, _ = decide(claim, policy, documents)
    assert result["decision"] == br.APPROVE                         # absent is not pending


# --- Proof-of-loss, unknown and estimate documents ---------------------------------------------

@pytest.mark.parametrize("kind, code", [("POLICE_REPORT", "pending_proof_of_loss_document:police_report"),
                                        ("WITNESS_STATEMENT", "pending_proof_of_loss_document:witness_statement")])
def test_pending_proof_of_loss_document_blocks_approval(kind, code):
    claim, policy, documents = variant(inventory=with_status(kind, "Pending"), texts={})
    result, _ = decide(claim, policy, documents)
    assert result["decision"] == br.FLAG_REVIEW and code in result["additional_concerns"]
    assert next(d for d in result["pending_documents"] if d["document_type"] == kind)["blocks_approval"] is True


def test_unknown_pending_document_type_blocks_conservatively():
    claim, policy, documents = variant(inventory=BASE + [("TOWING_INVOICE", "Pending")], texts={})
    result, _ = decide(claim, policy, documents)
    assert result["decision"] == br.FLAG_REVIEW and "pending_document_unknown_type" in result["additional_concerns"]


def test_pending_repair_estimate_keeps_the_documentation_gate():
    claim, policy, documents = variant(inventory=with_status("REPAIR_ESTIMATE", "Pending"), texts={})
    result, _ = decide(claim, policy, documents)
    assert result["decision"] == br.FLAG_REVIEW and result["gate_fired"] == br.GATE_DOCUMENTATION


def test_the_instructor_claim_with_pending_proof_of_loss_documents_stays_in_review():
    """The instructor record that passes every gate but has a pending police report
    (W1-F01's pattern, label flag_review) is never approved on clean AI output."""
    found = []
    for data in _DATA["claims"]:
        claim, policy = record(data["claim_id"])
        if br.evaluate(claim, policy).eligible_for_approval and any(
                d["document_type"] in ("POLICE_REPORT", "WITNESS_STATEMENT") and d["ocr_status"] != "Completed"
                for d in claim["documents"]):
            found.append((claim, policy))
    assert found
    for claim, policy in found:
        result, _, _, _ = run(claim, policy)
        assert result["decision"] == br.FLAG_REVIEW
        assert any(c.startswith("pending_proof_of_loss_document") for c in result["additional_concerns"])


# --- Pending FNOL (PE-FNOL) ------------------------------------------------------------------

def fnol_pending(claim_id=ELIGIBLE_ID, **texts):
    claim, policy, documents = variant(claim_id, inventory=with_status("FNOL_FORM", "Pending"), texts={})
    by_type = {"REPAIR_ESTIMATE": estimate_text(claim), **texts}
    return claim, policy, [{**d, "content": by_type.get(d["document_type"], d["content"])} if d["content"] else d
                           for d in documents]


def test_pending_fnol_with_sufficient_alternative_evidence_can_be_approved():
    claim, policy, documents = fnol_pending()
    assert pending_document_flags(claim, documents) == ()
    result, _ = decide(claim, policy, documents)
    assert result["decision"] == br.APPROVE


@pytest.mark.parametrize("texts, reason", [
    ({"REPAIR_ESTIMATE": "Repair estimate. GRAND TOTAL\n$3,200.00", "POLICE_REPORT": "Police report.",
      "WITNESS_STATEMENT": "Witness statement.", "DAMAGE_PHOTOS": "Photos."}, "loss_date_not_confirmed"),
    ({"POLICE_REPORT": "Police report: the incident occurred on 2023-12-31."}, "conflicting_loss_dates"),
])
def test_pending_fnol_without_sufficient_or_consistent_alternative_evidence_blocks(texts, reason):
    claim, policy, documents = fnol_pending(**texts)
    result, _ = decide(claim, policy, documents)                   # the Reader still "confirms" the date
    assert result["decision"] == br.FLAG_REVIEW
    assert f"pending_fnol_insufficient:{reason}" in result["additional_concerns"]


def test_pending_fnol_without_a_readable_estimate_blocks():
    claim, policy, documents = variant(inventory=[("FNOL_FORM", "Pending"), ("POLICE_REPORT", "Completed")], texts={})
    assert "pending_fnol_insufficient:no_readable_repair_estimate" in pending_document_flags(claim, documents)
    result, _ = decide(claim, policy, documents)
    assert result["decision"] == br.FLAG_REVIEW


# --- The Reader's missing-information concern stays blocking -------------------------------------

def test_genuine_missing_information_reported_by_the_reader_still_blocks():
    claim, policy, documents = variant(inventory=with_status("DAMAGE_PHOTOS", "Pending"), texts={})
    result, _ = decide(claim, policy, documents, **{READER: {"missing_information": ["How the loss happened"]}})
    assert result["decision"] == br.FLAG_REVIEW and "documents_missing_information" in result["additional_concerns"]


def test_reader_prompt_no_longer_says_report_pending_documents_as_missing():
    claim, policy, documents = variant(inventory=with_status("DAMAGE_PHOTOS", "Pending"), texts={})
    _, prompts = decide(claim, policy, documents)
    assert "report it as missing" not in prompts[READER]
    assert "tracks this document separately" in prompts[READER]
    instructions = " ".join(document_reader_agent.instructions.split())
    assert "do not list a document only because it is pending or absent" in instructions
    assert "Name the fact, not the document" in instructions


# --- Authoritative policy_period fact ----------------------------------------------------------

def coverage_facts(prompt):
    block = prompt.split("Deterministic business-rule facts (authoritative):")[1]
    return json.loads(block[:block.index("\n}\n") + 2])


@pytest.mark.parametrize("change, within", [
    ({"policy_status": "Expired"}, True),          # administrative status does not decide
    ("on_end", True),                               # end date inclusive
])
def test_policy_period_fact_for_in_period_claims(change, within):
    claim, policy = record(ELIGIBLE_ID)
    if change == "on_end":
        claim["incident_date"] = policy["policy_end"]
    else:
        policy.update(change)
    result, _, prompts, _ = run(claim, policy, documents=[{"document_id": claim["documents"][0]["document_id"],
                                                          "content": f"Loss occurred on {claim['incident_date']}."}])
    facts = coverage_facts(prompts[COVERAGE])["policy_period"]
    assert facts["incident_within_recorded_policy_period"] is within and facts["end_date_inclusive"] is True
    assert facts["note"] == POLICY_PERIOD_NOTE and "not overall coverage eligibility" in POLICY_PERIOD_NOTE
    assert "eligible" not in json.dumps(coverage_facts(prompts[COVERAGE])).replace("eligibility", "")
    assert result["decision"] == br.APPROVE


def test_out_of_period_and_renewal_claims_are_not_shown_as_in_period():
    claim, policy, documents, received = renewal_case()          # EVIDENCED renewal after expiry
    result, _, prompts, _ = run(claim, policy, documents=documents, clauses=CLAUSES,
                                outputs=exception_outputs(claim, received=received))
    facts = coverage_facts(prompts[COVERAGE])["policy_period"]
    assert facts["incident_within_recorded_policy_period"] is False
    assert result["decision"] == br.FLAG_REVIEW and result["renewal_evidence"]["state"] == "evidenced"
    assert "CLS-PER-006" not in result["cited_clause_ids"] or "CLS-PER-006" in result["retrieved_clause_ids"]


# --- Precedence, false-approval protections, citations and confirmation ---------------------------

@pytest.mark.parametrize("claim_id, decision, route", [
    (SIU_ID, br.ROUTE_SPECIALIST, br.SIU), (TOTAL_LOSS_ID, br.ROUTE_SPECIALIST, br.TOTAL_LOSS_APPRAISER),
    (LIABILITY_ID, br.DENY, None),
])
def test_mandatory_outcomes_unchanged_with_pending_documents(claim_id, decision, route):
    claim, policy, documents = variant(claim_id, inventory=with_status("POLICE_REPORT", "Pending"), texts={})
    result, _ = decide(claim, policy, documents)
    assert (result["decision"], result["specialist_route"]) == (decision, route)


def test_false_approval_protections_still_block_with_supplementary_documents_pending():
    claim, policy, documents = variant(inventory=with_status("DAMAGE_PHOTOS", "Pending"), texts={})
    documents = [{**d, "content": "Repair estimate. GRAND TOTAL\n$99,999.00"} if d["document_type"] == "REPAIR_ESTIMATE"
                 else d for d in documents]
    result, _ = decide(claim, policy, documents)
    assert result["decision"] == br.FLAG_REVIEW and "estimate_document_mismatch" in result["additional_concerns"]
    claim["prior_claims_12mo"] = "2"
    result, _ = decide(claim, policy, documents)
    assert "fraud_indicator:multiple_prior_claims" in result["additional_concerns"]


def test_approved_cards_keep_citations_and_the_confirmation_line():
    claim, policy, documents = variant(inventory=with_status("DAMAGE_PHOTOS", "Pending"), texts={})
    documents = [{**d, "content": estimate_text(claim)} if d["document_type"] == "REPAIR_ESTIMATE" else d
                 for d in documents]
    result, _ = decide(claim, policy, documents)
    assert result["decision"] == br.APPROVE and result["cited_clause_ids"] == ["CLS-COLL-001"]
    assert CONFIRMATION_LINE in result["confirmation"] and result["human_review_required"] is True


def test_new_concern_codes_are_allowlisted_and_categorised():
    for code in ("pending_proof_of_loss_document:police_report", "pending_proof_of_loss_document:witness_statement",
                 "pending_fnol_insufficient:no_readable_repair_estimate",
                 "pending_fnol_insufficient:loss_date_not_confirmed",
                 "pending_fnol_insufficient:conflicting_loss_dates", "pending_document_unknown_type"):
        assert dx.is_allowed(code) and dx.concern_category(code) == "document_evidence", code
    assert not dx.is_allowed("pending_proof_of_loss_document:TOWING_INVOICE")
