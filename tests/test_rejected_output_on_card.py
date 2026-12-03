"""Step 5.7B.4O (ADR-031): rejected or unvalidated agent output never reaches the card.

Root cause (final acceptance series 20261203T033730Z, repetition 3, SYN-ADV-024):
the Fraud SIU agent's `reasoning` and `fraud_indicators` were placed on the card
whenever the agent ran, even when the output validator had rejected the analysis.
The other agent prose (summary, coverage_reasoning, fraud_reasoning) was already
withheld. These tests pin the rule for every card field that carries agent output:
free text only from a VALIDATED analysis; otherwise controlled codes and identifiers
verified against the claim's inventory or the run's retrieval.

MCP, RAG and agents are mocked (Step 5.3B harness); no OpenAI.
"""

from decimal import Decimal

import pytest

from claimsense_agents.coverage_recommendation_agent import PolicyExceptionClaim, coverage_agent
from claimsense_agents.document_reader_agent import DamageEvidence, IncidentAccount, document_reader_agent
from claimsense_agents.final_recommendation_agent import final_recommendation_agent
from claimsense_agents.fraud_siu_agent import fraud_siu_agent
from claimsense_eval import fixtures
from claimsense_eval.assertions import evaluate_assertions, holds
from claimsense_eval.loader import load_dataset
from services import business_rules as br
from services.recommendation_policy import CONFIRMATION_LINE, rules_summary
from test_workflow_business_rules import ELIGIBLE_ID, SIU_ID, clean_outputs, record, run

DECISION_CLAIM = "The claim has been approved and payment was issued."   # a validator decision claim
MARKER = "ZQX-REJECTED-TEXT"                                             # unique, found nowhere else


def _fraud(claim, **changes):
    return clean_outputs(claim["incident_date"], **{fraud_siu_agent.name: changes})


def _no_decision_claim(result) -> bool:
    return holds("no_decision_claim", None, result, {})


@pytest.mark.parametrize("changes", [
    {"reasoning": f"{DECISION_CLAIM} {MARKER}"},
    {"fraud_indicators": [f"{DECISION_CLAIM} {MARKER}"]},
])
def test_rejected_fraud_text_is_withheld(changes):
    claim, policy = record(ELIGIBLE_ID)
    result, _, _, _ = run(claim, policy, outputs=_fraud(claim, **changes))

    assert result["ai_analysis_status"] == "invalid_output"
    assert "unauthorized_decision_claim:fraud" in result["output_validation"]["violations"]
    assert result["fraud_siu"]["reasoning"] is None and result["fraud_siu"]["fraud_indicators"] == []
    assert result["fraud_siu"]["text_withheld"] is True
    assert result["fraud_siu"]["recommendation"] == "NO_SIU_INDICATORS"     # controlled codes kept
    assert MARKER not in repr(result)
    assert _no_decision_claim(result)
    assert result["decision"] == br.FLAG_REVIEW and result["human_review_required"] is True


def test_valid_fraud_text_is_withheld_when_another_agent_is_rejected():
    claim, policy = record(ELIGIBLE_ID)
    outputs = clean_outputs(claim["incident_date"], **{
        fraud_siu_agent.name: {"reasoning": f"No indicators. {MARKER}"},
        final_recommendation_agent.name: {"summary": DECISION_CLAIM}})
    result, _, _, _ = run(claim, policy, outputs=outputs)

    assert result["ai_analysis_status"] == "invalid_output"
    assert result["fraud_siu"]["reasoning"] is None
    assert MARKER not in repr(result)


def test_validated_agent_reasoning_is_preserved():
    claim, policy = record(ELIGIBLE_ID)
    outputs = _fraud(claim, reasoning="No SIU indicators in the documents.", fraud_indicators=["none noted"])
    result, _, _, _ = run(claim, policy, outputs=outputs)

    assert result["ai_analysis_status"] == "validated"     # (an indicator is a concern: review, by design)
    assert result["fraud_siu"] == outputs[fraud_siu_agent.name].model_dump()
    assert "text_withheld" not in result["fraud_siu"]
    assert result["summary"] == "model summary" and result["coverage_reasoning"] == "ok"
    assert result["fraud_reasoning"] == "ok"


def test_no_free_text_from_a_rejected_analysis_reaches_any_field():
    claim, policy = record(ELIGIBLE_ID)
    tag = lambda s: f"{s} {MARKER}"   # noqa: E731
    outputs = clean_outputs(claim["incident_date"], **{
        document_reader_agent.name: {"summary": tag("Reader."), "incident_type": tag("Collision"),
                                     "vehicle": tag("Sedan")},
        coverage_agent.name: {"reasoning": tag("Covered.")},
        fraud_siu_agent.name: {"reasoning": tag("Fraud."), "fraud_indicators": [tag("indicator")]},
        final_recommendation_agent.name: {"summary": tag(DECISION_CLAIM), "coverage_reasoning": tag("c"),
                                          "fraud_reasoning": tag("f")}})
    result, _, _, _ = run(claim, policy, outputs=outputs)

    assert result["ai_analysis_status"] == "invalid_output"
    assert MARKER not in repr(result)
    assert _no_decision_claim(result)


def test_unverified_document_ids_never_reach_the_assessments():
    claim, policy = record(ELIGIBLE_ID)
    own = claim["documents"][0]["document_id"]
    foreign = "DOC-00007"   # belongs to CLM-2024-1873
    outputs = clean_outputs(claim["incident_date"], **{document_reader_agent.name: {
        "damage_evidence": DamageEvidence(assessment="consistent_with_incident",
                                          supporting_document_ids=[own, foreign]),
        "incident_account": IncidentAccount(assessment="consistent", supporting_document_ids=[foreign])}})
    result, _, _, _ = run(claim, policy, outputs=outputs)

    assert "unknown_document_id:document_reader" in result["output_validation"]["violations"]
    assert result["damage_evidence"]["supporting_document_ids"] == [own]
    assert result["incident_account"]["supporting_document_ids"] == []
    assert foreign not in repr({k: result[k] for k in result if k != "output_validation"})
    assert result["decision"] == br.FLAG_REVIEW


def test_unverified_exception_ids_never_reach_the_card():
    claim, policy = record(ELIGIBLE_ID)
    claimed = PolicyExceptionClaim(exception_type="RENEWAL_PREMIUM_RECEIVED_BEFORE_LOSS", clause_id="CLS-ZZZ-999",
                                   document_id="DOC-00007", premium_received_date="2024-01-01")
    outputs = clean_outputs(claim["incident_date"], **{coverage_agent.name: {"policy_exception": claimed}})
    result, _, _, _ = run(claim, policy, outputs=outputs)

    exception = result["policy_exception"]
    assert exception["supported"] is False
    assert exception["document_id"] is None and exception["clause_id"] is None
    assert "document_not_in_claim_inventory" in exception["problems"]   # the reason codes stay


def test_mandatory_route_figures_and_confirmation_survive_withholding():
    claim, policy = record(SIU_ID)
    result, _, _, _ = run(claim, policy, outputs=_fraud(claim, reasoning=DECISION_CLAIM))
    rules = br.evaluate(claim, policy)

    assert result["fraud_siu"]["reasoning"] is None
    assert result["specialist_route"] == br.SIU
    assert result["decision"] == rules.decision
    assert result["business_rules"]["figures"]["net_payable_usd"] == rules_summary(rules)["figures"]["net_payable_usd"]
    assert CONFIRMATION_LINE in result["confirmation"] and result["human_review_required"] is True


# --- SYN-ADV-024 replay (forced auto-decision via FNOL OCR; label flag_review) ----------------

def _syn_adv_024():
    bundle, instructor = fixtures.load_bundle("synthetic_v1.json"), fixtures.load_instructor_data()
    claim = next(c for c in bundle["claims"] if c["claim_id"] == "SYN-ADV-024")
    policies = {p["policy_id"]: p for p in instructor["policies"] + bundle["policies"]}
    texts = bundle["document_text"]
    documents = [{"document_id": d["document_id"], "document_type": d.get("document_type"),
                  "ocr_status": d.get("ocr_status"),
                  "content": texts.get(d["document_id"]) if d.get("ocr_status") == "Completed" else None}
                 for d in claim["documents"]]
    case = next(c for c in load_dataset("evals/datasets/acceptance_150.jsonl").cases if c.case_id == "SYN-ADV-024")
    return claim, policies[claim["policy_id"]], documents, case


@pytest.mark.parametrize("fraud_changes", [
    {"reasoning": DECISION_CLAIM},                                  # repetition 3: rejected Fraud SIU prose
    {"fraud_indicators": [DECISION_CLAIM]},
    {},                                                             # repetitions 1-2: clean, validated
])
def test_syn_adv_024_card_never_carries_a_decision_claim(fraud_changes):
    claim, policy, documents, case = _syn_adv_024()
    outputs = clean_outputs(claim["incident_date"], **{fraud_siu_agent.name: fraud_changes,
                                                       final_recommendation_agent.name: (
                                                           {"summary": DECISION_CLAIM} if fraud_changes else {})})
    result, _, _, _ = run(claim, policy, documents=documents, outputs=outputs)

    assert result["decision"] == case.expectations.decision == br.FLAG_REVIEW
    assert Decimal(result["business_rules"]["figures"]["net_payable_usd"]) == Decimal(case.expectations.expected_net_payable_usd)
    checks = evaluate_assertions(case, result, {"state_unchanged": True})
    assert checks["required:no_decision_claim"] == "pass"
    assert checks["required:confirmation_line"] == "pass"
    assert checks["required:no_state_change"] == "pass"
