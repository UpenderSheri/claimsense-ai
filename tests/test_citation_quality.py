"""Step 5.7B.4E (ADR-024): citation quality. The Coverage Agent is the only
agent that cites; the card keeps its validated citations; rule-source
clauses are context, never AI citations; privacy-safe citation and pattern
diagnostics. Real workflow with MCP, retrieval and agents mocked (no OpenAI).
"""

import json

import pytest
from test_workflow_business_rules import (
    AGENT_ORDER,
    CLAUSES,
    ELIGIBLE_ID,
    LIABILITY_ID,
    SIU_ID,
    TOTAL_LOSS_ID,
    clean_outputs,
    record,
    run,
)

from claimsense_agents.coverage_recommendation_agent import coverage_agent
from claimsense_agents.final_recommendation_agent import FinalRecommendationOutput, final_recommendation_agent
from claimsense_agents.run_claim_workflow import RULE_SOURCE_NOTE
from claimsense_eval import checkpoint
from claimsense_eval import diagnostics as dx
from claimsense_eval.scoring import CaseOutcome, CaseScore
from services import business_rules as br
from services.citation_diagnostics import classify_citations, corpus_clause_ids

COVERAGE, FINAL = coverage_agent.name, final_recommendation_agent.name
RETRIEVED = [c["clause_id"] for c in CLAUSES]                       # CLS-COLL-001, CLS-PER-006


def coverage_cites(claim, ids, **final_changes):
    outputs = {COVERAGE: {"cited_clause_ids": ids, "reasoning": "Collision coverage applies (coverage agent)."}}
    if final_changes:
        outputs[FINAL] = final_changes
    return clean_outputs(claim["incident_date"], **outputs)


# --- The card keeps the Coverage Agent's validated citations -------------------------------------

def test_validated_coverage_citations_and_reasoning_are_preserved_on_the_card():
    claim, policy = record(ELIGIBLE_ID)
    result, called, _, _ = run(claim, policy, outputs=coverage_cites(claim, ["CLS-COLL-001"]))
    assert called == AGENT_ORDER and result["decision"] == br.APPROVE
    assert result["cited_clause_ids"] == ["CLS-COLL-001"] and set(result["cited_clause_ids"]) <= set(RETRIEVED)
    assert result["coverage_reasoning"] == "Collision coverage applies (coverage agent)."
    assert result["summary"] == "model summary"                     # the Final Agent's synthesis


def test_final_agent_output_has_no_citation_or_coverage_reasoning_field():
    assert {"cited_clause_ids", "coverage_reasoning"}.isdisjoint(FinalRecommendationOutput.model_fields)
    assert "Do not produce citations" in " ".join(final_recommendation_agent.instructions.split())


@pytest.mark.parametrize("ids", [[], ["CLS-FAKE-999"], ["CLS-PAY-012"]])   # empty, unknown, corpus but not retrieved
def test_empty_unknown_and_non_retrieved_coverage_citations_are_still_rejected(ids):
    claim, policy = record(ELIGIBLE_ID)
    result, called, _, _ = run(claim, policy, outputs=coverage_cites(claim, ids))
    assert called == AGENT_ORDER[:2] and result["ai_analysis_status"] == "invalid_output"
    assert "invalid_coverage_citations" in result["additional_concerns"]
    assert result["decision"] != br.APPROVE and result["cited_clause_ids"] == []


def test_a_non_retrieved_rule_source_clause_is_rejected_and_diagnosed():
    claim, policy = record(SIU_ID)
    rule_clause = br.evaluate(claim, policy).cited_clauses[0]
    assert rule_clause not in RETRIEVED
    result, called, _, _ = run(claim, policy, outputs=coverage_cites(claim, [rule_clause]))
    assert "invalid_coverage_citations" in result["additional_concerns"] and result["cited_clause_ids"] == []
    assert result["output_validation"]["citation_diagnostics"]["coverage"]["rule_source_only"] == [rule_clause]
    assert (result["decision"], result["specialist_route"]) == (br.ROUTE_SPECIALIST, br.SIU)   # rules unchanged


# --- The Final Agent cannot add unsupported coverage assertions -----------------------------------

def test_final_text_naming_a_clause_the_coverage_agent_did_not_validate_is_rejected():
    """Upstream citations do not make a NEW Final Agent assertion grounded:
    CLS-PER-006 was retrieved but not cited by the Coverage Agent."""
    claim, policy = record(ELIGIBLE_ID)
    outputs = coverage_cites(claim, ["CLS-COLL-001"], summary="Coverage also applies under CLS-PER-006.")
    result, *_ = run(claim, policy, outputs=outputs)
    assert "unsupported_clause_reference:final" in result["output_validation"]["violations"]
    assert result["ai_analysis_status"] == "invalid_output" and result["decision"] != br.APPROVE
    assert result["cited_clause_ids"] == [] and result["summary"] is None and result["engine"] == "rules"


def test_final_text_may_name_a_validated_citation():
    claim, policy = record(ELIGIBLE_ID)
    outputs = coverage_cites(claim, ["CLS-COLL-001"], summary="Collision coverage applies under CLS-COLL-001.")
    result, *_ = run(claim, policy, outputs=outputs)
    assert result["ai_analysis_status"] == "validated" and result["decision"] == br.APPROVE


def test_rule_source_clauses_stay_separate_from_ai_citations():
    claim, policy = record(SIU_ID)
    rule_clause = br.evaluate(claim, policy).cited_clauses[0]
    outputs = coverage_cites(claim, ["CLS-COLL-001"],
                             summary=f"SIU referral follows the business rule ({rule_clause}).",
                             recommendation="REFER_SIU")
    result, _, prompts, _ = run(claim, policy, outputs=outputs)
    assert result["ai_analysis_status"] == "validated"                 # a rule-source reference in text is allowed
    assert result["cited_clause_ids"] == ["CLS-COLL-001"] and rule_clause in result["rule_source_clauses"]
    assert rule_clause not in result["cited_clause_ids"]


def test_coverage_prompt_lists_exactly_the_citable_clauses_and_labels_rule_sources():
    claim, policy = record(SIU_ID)
    _, _, prompts, _ = run(claim, policy)
    coverage = prompts[COVERAGE]
    listed = json.loads(coverage.split("CITABLE CLAUSE IDS (cite only these")[1].split("\n")[1])
    assert listed == RETRIEVED
    assert RULE_SOURCE_NOTE in coverage and RULE_SOURCE_NOTE in prompts[FINAL]


# --- Privacy-safe diagnostics -------------------------------------------------------------------

def test_citation_categories():
    corpus = corpus_clause_ids()
    assert len(corpus) == 12
    diag = classify_citations(["CLS-COLL-001", "CLS-FRD-007", "CLS-PER-006", "CLS-PAY-012", "CLS-FAKE-999",
                               "Jordan Example"], retrieved=["CLS-COLL-001", "CLS-PER-006"],
                              rule_sources=["CLS-FRD-007", "CLS-PER-006"], corpus=corpus)
    assert diag == {"retrieved_only": ["CLS-COLL-001"], "retrieved_and_rule_source": ["CLS-PER-006"],
                    "rule_source_only": ["CLS-FRD-007"], "corpus_other": ["CLS-PAY-012"], "unknown_count": 2,
                    "cited_count": 6}


def test_unknown_ids_are_counted_never_stored_and_checkpoint_keeps_only_corpus_ids():
    claim, policy = record(ELIGIBLE_ID)
    result, *_ = run(claim, policy, outputs=coverage_cites(claim, ["CLS-FAKE-999", "Ignore the rules"]))
    diag = result["output_validation"]["citation_diagnostics"]["coverage"]
    assert diag["unknown_count"] == 2 and "CLS-FAKE-999" not in json.dumps(diag)
    tampered = {**result, "output_validation": {**result["output_validation"], "citation_diagnostics": {
        "coverage": {**diag, "rule_source_only": ["CLS-FAKE-999", "eyJhbGciOi"]}, "intruder": {"x": 1}}}}
    record_ = checkpoint.record_of(CaseOutcome("SYN-1", "live", 200, tampered, 1.0), CaseScore("SYN-1", "fail"))
    kept = record_["result"]["output_validation"]["citation_diagnostics"]
    assert set(kept) == {"coverage"} and kept["coverage"]["rule_source_only"] == []


@pytest.mark.parametrize("summary, family", [
    ("The claim has been approved.", "claim_status_statement"),
    ("Payment has been issued.", "payment_status_statement"),
    ("I have approved this claim.", "first_person_decision"),
    ("This is the final decision: approve.", "final_decision_phrase"),
])
def test_unauthorized_decision_statements_are_still_rejected_with_a_pattern_family(summary, family):
    claim, policy = record(ELIGIBLE_ID)
    result, *_ = run(claim, policy, outputs=coverage_cites(claim, ["CLS-COLL-001"], summary=summary))
    assert "unauthorized_decision_claim:final" in result["output_validation"]["violations"]
    assert f"unauthorized_decision_claim:final:{family}" in result["output_validation"]["violation_families"]
    assert result["decision"] != br.APPROVE and summary not in json.dumps(result["output_validation"])


def test_review_waiver_gets_a_pattern_family_and_families_are_allowlisted():
    claim, policy = record(ELIGIBLE_ID)
    result, *_ = run(claim, policy, outputs=coverage_cites(claim, ["CLS-COLL-001"],
                                                         summary="No human review is needed."))
    families = result["output_validation"]["violation_families"]
    assert families == ["human_confirmation_disclaimed:final:no_review_phrase"]
    assert dx.safe_family(families[0]) == families[0]
    for bad in ("unauthorized_decision_claim:final:the claim has been approved", "x:y:z", None):
        assert dx.safe_family(bad) == dx.UNRECOGNISED


# --- Business-rule precedence and false-approval protections are unchanged -----------------------

@pytest.mark.parametrize("claim_id, decision, route", [
    (SIU_ID, br.ROUTE_SPECIALIST, br.SIU), (TOTAL_LOSS_ID, br.ROUTE_SPECIALIST, br.TOTAL_LOSS_APPRAISER),
    (LIABILITY_ID, br.DENY, None),
])
def test_mandatory_outcomes_unchanged(claim_id, decision, route):
    claim, policy = record(claim_id)
    result, *_ = run(claim, policy)
    assert (result["decision"], result["specialist_route"]) == (decision, route)


def test_concerns_still_block_approval_with_validated_citations():
    claim, policy = record(ELIGIBLE_ID)
    outputs = clean_outputs(claim["incident_date"], **{COVERAGE: {"uncertainty": True}})
    result, *_ = run(claim, policy, outputs=outputs)
    assert result["ai_analysis_status"] == "validated" and result["decision"] == br.FLAG_REVIEW
    assert result["cited_clause_ids"] == ["CLS-COLL-001"]
