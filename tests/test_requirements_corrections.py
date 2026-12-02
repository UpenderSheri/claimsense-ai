"""Step 5.3E: senior confirmation for denials (G-05) and pending OCR documents
on the card (G-06). Real workflow with MCP, RAG and agents mocked; no OpenAI.
"""

from services import business_rules as br
from services import recommendation_policy as rp
from test_workflow_business_rules import (  # noqa: F401  (isolated_audit is a fixture)
    ELIGIBLE_ID,
    LIABILITY_ID,
    PERIOD_ID,
    clean_outputs,
    isolated_audit,
    record,
    run,
)


# --- G-05: senior confirmation ---------------------------------------------------

def test_every_denial_requires_senior_confirmation():
    for claim_id in (LIABILITY_ID, PERIOD_ID):
        claim, policy = record(claim_id)
        result, _, _, _ = run(claim, policy)
        assert result["decision"] == br.DENY
        assert result["requires_senior_confirmation"] is True
        assert result["senior_confirmation_reasons"] == [rp.SENIOR_FOR_DENIAL]
        assert rp.SENIOR_DENIAL_LINE in result["confirmation"]
        assert rp.CONFIRMATION_LINE in result["confirmation"]


def test_approval_at_or_below_25000_needs_no_senior():
    claim, policy = record(ELIGIBLE_ID)
    result, _, _, _ = run(claim, policy)
    assert result["decision"] == br.APPROVE
    assert result["requires_senior_confirmation"] is False
    assert result["senior_confirmation_reasons"] == []
    assert result["confirmation"] == rp.CONFIRMATION_LINE


def test_net_payable_above_25000_still_requires_senior():
    claim, policy = record(ELIGIBLE_ID)  # SYNTHETIC: larger estimate and ACV, below the TL ratio
    claim["vehicle_acv_usd"], claim["repair_estimate_usd"] = "100000", "40000"
    result, _, _, _ = run(claim, policy)
    assert result["senior_confirmation_reasons"] == [rp.SENIOR_FOR_AMOUNT]
    assert rp.SENIOR_CONFIRMATION_LINE in result["confirmation"]


def test_policy_period_denial_sent_to_review_is_not_labelled_a_denial():
    claim, policy = record(PERIOD_ID)
    result, _, _, _ = run(claim, policy, documents=[])  # date cannot be verified -> flag_review
    assert result["decision"] == br.FLAG_REVIEW
    assert rp.SENIOR_FOR_DENIAL not in result["senior_confirmation_reasons"]


def test_senior_reasons_unit():
    figures = br.Figures(senior_confirmation_required=True)
    rule = br.RuleResult(br.DENY, None, br.GATE_COVERAGE, (), figures)
    assert rp.senior_confirmation_reasons(rule, br.DENY) == [rp.SENIOR_FOR_DENIAL, rp.SENIOR_FOR_AMOUNT]
    assert rp.senior_confirmation_reasons(rule, br.FLAG_REVIEW) == [rp.SENIOR_FOR_AMOUNT]


# --- G-06: pending OCR documents on the card -----------------------------------------

def test_pending_documents_are_named_with_type_and_reason_but_no_text():
    claim, policy = record("CLM-2024-2749")  # instructor claim with a Pending DAMAGE_PHOTOS document
    pending = [d for d in claim["documents"] if d["ocr_status"] != "Completed"]
    assert pending
    # As served by a v2 MCP server: Completed documents carry text, pending ones never do.
    documents = [{"document_id": d["document_id"], "document_type": d["document_type"],
                  "ocr_status": d["ocr_status"],
                  "content": None if d in pending else f"Loss on {claim['incident_date']}."}
                 for d in claim["documents"]]
    result, _, prompts, _ = run(claim, policy, documents=documents)

    assert [(p["document_id"], p["document_type"], p["ocr_status"]) for p in result["pending_documents"]] == [
        (d["document_id"], d["document_type"], d["ocr_status"]) for d in pending]
    for item in result["pending_documents"]:
        # no text field; blocks_approval (Step 5.7B.4I, PA-DOC-1) is a flag, not document content
        assert set(item) == {"document_id", "document_type", "ocr_status", "why", "blocks_approval"}
        assert "CLS-DOC-009" in item["why"]
    reader_prompt = next(iter(prompts.values()))
    for d in pending:
        assert f"DOCUMENT ID: {d['document_id']}\nDOCUMENT TYPE: {d['document_type']}\nOCR STATUS: Pending" \
            in reader_prompt


def test_pending_estimate_is_named_in_the_rule_reason_and_card():
    claim, policy = record(ELIGIBLE_ID)  # SYNTHETIC: the repair estimate is still pending OCR
    estimate = next(d for d in claim["documents"] if d["document_type"] == "REPAIR_ESTIMATE")
    estimate["ocr_status"] = "Pending"
    result, _, _, _ = run(claim, policy)

    assert result["gate_fired"] == br.GATE_DOCUMENTATION and result["decision"] == br.FLAG_REVIEW
    reason = result["business_rules"]["reasons"][0]
    assert reason["code"] == "repair_estimate_pending_ocr" and estimate["document_id"] in reason["detail"]
    item = next(p for p in result["pending_documents"] if p["document_id"] == estimate["document_id"])
    assert item["document_type"] == "REPAIR_ESTIMATE"
    assert "cannot support payment authorization" in item["why"]


def test_no_pending_documents_gives_an_empty_list():
    claim, policy = record(ELIGIBLE_ID)
    assert run(claim, policy)[0]["pending_documents"] == []
