"""Step 5.3B: unit tests for the deterministic decision-combination policy.

Pure functions only: no agents, MCP, RAG or OpenAI.
"""

import itertools
from decimal import Decimal

import pytest

from claimsense_agents.coverage_recommendation_agent import CoverageOutput
from claimsense_agents.document_reader_agent import DamageEvidence, DocumentReaderOutput, IncidentAccount
from claimsense_agents.final_recommendation_agent import FinalRecommendationOutput
from claimsense_agents.fraud_siu_agent import FraudSIUOutput
from services import business_rules as br
from services import recommendation_policy as rp

DATE = "2024-02-12"
CLAUSES = ["CLS-COLL-001", "CLS-PER-006"]


READABLE = ["DOC-00001"]         # Step 5.7B.4L: the documents the Reader could read


def reader(**overrides):
    values = dict(incident_date=DATE, incident_type=None, vehicle=None,
                  missing_information=[], conflicting_information=[], summary="ok",
                  incident_account=IncidentAccount(assessment="consistent", supporting_document_ids=READABLE),
                  damage_evidence=DamageEvidence(assessment="consistent_with_incident",
                                                 supporting_document_ids=READABLE))
    return DocumentReaderOutput(**{**values, **overrides})


def coverage(**overrides):
    values = dict(recommendation="COVERAGE_SUPPORTED", reasoning="ok",
                  cited_clause_ids=["CLS-COLL-001"], uncertainty=False)
    return CoverageOutput(**{**values, **overrides})


def fraud(**overrides):
    values = dict(siu_referral_recommended=False, fraud_indicators=[], reasoning="ok",
                  uncertainty=False, recommendation="NO_SIU_INDICATORS")
    return FraudSIUOutput(**{**values, **overrides})


def final(**overrides):
    values = dict(recommendation="COVERAGE_SUPPORTED", summary="ok", coverage_reasoning="ok",
                  fraud_reasoning="ok", cited_clause_ids=["CLS-COLL-001"], uncertainty=False)
    return FinalRecommendationOutput(**{**values, **overrides})


def full(**overrides):
    outputs = dict(extracted=reader(), retrieved_ids=CLAUSES, coverage=coverage(),
                   fraud=fraud(), final=final(), readable_document_ids=READABLE)
    return rp.assess_ai(system_incident_date=DATE, **{**outputs, **overrides})


def rule(decision, gate, *, route=None, eligible=False, code=None, net="1000.00", senior=False):
    figures = br.Figures(loss_category="collision", deductible_usd=Decimal("500"),
                         covered_amount_usd=Decimal(net) + 500, net_payable_usd=Decimal(net),
                         total_loss_ratio=Decimal("0.1"), senior_confirmation_required=senior)
    return br.RuleResult(decision=decision, specialist_route=route, gate_fired=gate,
                         reasons=(br.Reason(code or gate, None, "detail"),), figures=figures,
                         eligible_for_approval=eligible)


ELIGIBLE = rule(br.FLAG_REVIEW, br.GATE_FIRST_PASS_BAND_UNRESOLVED, eligible=True,
                code="first_pass_band_unresolved")
SIU_ROUTE = rule(br.ROUTE_SPECIALIST, br.GATE_FRAUD, route=br.SIU, code="fraud_score_at_or_above_threshold")
TL_ROUTE = rule(br.ROUTE_SPECIALIST, br.GATE_TOTAL_LOSS, route=br.TOTAL_LOSS_APPRAISER,
                code="total_loss_candidate")
PERIOD_DENY = rule(br.DENY, br.GATE_COVERAGE, code="outside_policy_period")
LIABILITY_DENY = rule(br.DENY, br.GATE_COVERAGE, code="liability_only_first_party")
CATEGORY_DENY = rule(br.DENY, br.GATE_COVERAGE, code="loss_category_not_covered")
REVIEWS = [rule(br.FLAG_REVIEW, gate) for gate in (
    br.GATE_INJURY, br.GATE_DOCUMENTATION, br.GATE_UNKNOWN_LOSS_CATEGORY, br.GATE_INVALID_INPUT)]


# --- assess_ai ------------------------------------------------------------------

def test_clean_full_analysis_is_validated_without_concerns():
    ai = full()
    assert ai.status == rp.VALIDATED and ai.date_verified is True and ai.concerns == ()


@pytest.mark.parametrize("overrides, concern", [
    ({"extracted": reader(missing_information=["police report"])}, "documents_missing_information"),
    ({"extracted": reader(conflicting_information=["speed"])}, "documents_conflicting_information"),
    ({"coverage": coverage(recommendation="COVERAGE_ISSUE")}, "coverage_agent:COVERAGE_ISSUE"),
    ({"coverage": coverage(recommendation="NEEDS_REVIEW")}, "coverage_agent:NEEDS_REVIEW"),
    ({"coverage": coverage(uncertainty=True)}, "coverage_agent_uncertain"),
    ({"fraud": fraud(recommendation="REFER_SIU", siu_referral_recommended=True)}, "fraud_agent:REFER_SIU"),
    ({"fraud": fraud(recommendation="NEEDS_REVIEW")}, "fraud_agent:NEEDS_REVIEW"),
    ({"fraud": fraud(siu_referral_recommended=True)}, "fraud_agent:NO_SIU_INDICATORS"),
    ({"fraud": fraud(fraud_indicators=["late report"])}, "fraud_indicators_noted"),
    ({"fraud": fraud(uncertainty=True)}, "fraud_agent_uncertain"),
    ({"final": final(recommendation="NEEDS_REVIEW")}, "final_agent:NEEDS_REVIEW"),
    ({"final": final(recommendation="REFER_SIU")}, "final_agent:REFER_SIU"),
    ({"final": final(uncertainty=True)}, "final_agent_uncertain"),
])
def test_agent_concerns_are_detected_on_validated_output(overrides, concern):
    ai = full(**overrides)
    assert ai.status == rp.VALIDATED
    assert concern in ai.concerns


@pytest.mark.parametrize("overrides, problem", [
    ({"retrieved_ids": []}, "no_policy_clauses_retrieved"),
    ({"coverage": coverage(cited_clause_ids=[])}, "invalid_coverage_citations"),
    ({"coverage": coverage(cited_clause_ids=["CLS-INVENTED-999"])}, "invalid_coverage_citations"),
    ({"final": final(human_review_required=False)}, "final_agent_disclaimed_human_review"),
])
def test_invalid_outputs_are_never_validated(overrides, problem):
    ai = full(**overrides)
    assert ai.status == rp.INVALID_OUTPUT
    assert problem in ai.concerns


@pytest.mark.parametrize("extracted_date", [None, "", "2024-02-13"])
def test_unverified_incident_date_is_a_concern(extracted_date):
    ai = full(extracted=reader(incident_date=extracted_date))
    assert ai.date_verified is False
    assert "incident_date_not_verified_by_documents" in ai.concerns


def test_failure_skip_stop_and_partial_states():
    failed = rp.assess_ai(system_incident_date=DATE, failure="RuntimeError")
    assert failed.status == rp.FAILED and failed.concerns == ("ai_analysis_failed:RuntimeError",)

    skipped = rp.assess_ai(system_incident_date=DATE, skipped="claim_documents_missing")
    assert skipped.status == rp.NOT_RUN and skipped.date_verified is None

    date_only = rp.assess_ai(system_incident_date=DATE, extracted=reader())
    assert date_only.status == rp.INCOMPLETE and date_only.date_verified is True

    stopped = rp.assess_ai(system_incident_date=DATE, extracted=reader(), stopped="no_policy_clauses_retrieved")
    assert stopped.status == rp.INCOMPLETE and "no_policy_clauses_retrieved" in stopped.concerns

    no_fraud = rp.assess_ai(system_incident_date=DATE, extracted=reader(), retrieved_ids=CLAUSES,
                            coverage=coverage())
    assert no_fraud.status == rp.INCOMPLETE


# --- combine: approval eligibility ---------------------------------------------

def test_eligible_with_validated_clean_analysis_recommends_approval():
    decided = rp.combine(ELIGIBLE, full())
    assert decided.decision == br.APPROVE and decided.specialist_route is None
    assert decided.engine == rp.ENGINE_MODEL_ASSISTED
    assert decided.decision_source == "MODEL_WITH_DETERMINISTIC_VALIDATION"


@pytest.mark.parametrize("ai", [
    full(coverage=coverage(recommendation="COVERAGE_ISSUE")),
    full(fraud=fraud(recommendation="REFER_SIU", siu_referral_recommended=True)),
    full(final=final(uncertainty=True)),
    full(extracted=reader(missing_information=["x"])),
], ids=["coverage-issue", "fraud-below-threshold", "final-uncertain", "missing-info"])
def test_eligible_with_concerns_flags_for_review(ai):
    decided = rp.combine(ELIGIBLE, ai)
    assert decided.decision == br.FLAG_REVIEW and decided.specialist_route is None
    assert decided.engine == rp.ENGINE_MODEL_ASSISTED
    assert decided.concerns


@pytest.mark.parametrize("ai", [
    rp.assess_ai(system_incident_date=DATE, failure="RuntimeError"),
    rp.assess_ai(system_incident_date=DATE, skipped="claim_documents_missing"),
    rp.assess_ai(system_incident_date=DATE, extracted=reader(), stopped="no_policy_clauses_retrieved"),
    full(coverage=coverage(cited_clause_ids=["CLS-INVENTED-999"])),
    full(final=final(human_review_required=False)),
    full(extracted=reader(incident_date="2024-02-13")),
    rp.AIAssessment(rp.VALIDATED, date_verified=None),  # validated but date never checked
], ids=["failure", "not-run", "incomplete", "invalid-citation", "disclaimed-review", "date-mismatch",
        "date-unchecked"])
def test_fallback_failure_or_invalid_output_never_turns_eligibility_into_approval(ai):
    decided = rp.combine(ELIGIBLE, ai)
    assert decided.decision == br.FLAG_REVIEW


# --- combine: mandatory outcomes ------------------------------------------------

AI_STATES = [
    full(),
    full(coverage=coverage(recommendation="COVERAGE_ISSUE")),
    full(fraud=fraud(recommendation="REFER_SIU", siu_referral_recommended=True)),
    rp.assess_ai(system_incident_date=DATE, failure="TimeoutError"),
    rp.assess_ai(system_incident_date=DATE, skipped="claim_documents_missing"),
    full(final=final(cited_clause_ids=["CLS-INVENTED-999"])),
]


@pytest.mark.parametrize("route_rule, ai", list(itertools.product([SIU_ROUTE, TL_ROUTE], AI_STATES)))
def test_mandatory_routes_are_never_overridden(route_rule, ai):
    decided = rp.combine(route_rule, ai)
    assert decided.decision == br.ROUTE_SPECIALIST
    assert decided.specialist_route == route_rule.specialist_route


@pytest.mark.parametrize("review_rule, ai", list(itertools.product(REVIEWS, AI_STATES)))
def test_mandatory_reviews_are_never_upgraded(review_rule, ai):
    assert rp.combine(review_rule, ai).decision == br.FLAG_REVIEW


@pytest.mark.parametrize("deny_rule, ai", list(itertools.product([LIABILITY_DENY, CATEGORY_DENY], AI_STATES)))
def test_date_independent_denials_stand(deny_rule, ai):
    decided = rp.combine(deny_rule, ai)
    assert decided.decision == br.DENY
    assert decided.engine == rp.ENGINE_RULES


def test_policy_period_denial_stands_only_when_documents_confirm_the_date():
    verified = rp.assess_ai(system_incident_date=DATE, extracted=reader())
    assert rp.combine(PERIOD_DENY, verified).decision == br.DENY

    for ai in (rp.assess_ai(system_incident_date=DATE, extracted=reader(incident_date="2024-01-01")),
               rp.assess_ai(system_incident_date=DATE, extracted=reader(incident_date=None)),
               rp.assess_ai(system_incident_date=DATE, skipped="claim_documents_missing"),
               rp.assess_ai(system_incident_date=DATE, failure="RuntimeError")):
        decided = rp.combine(PERIOD_DENY, ai)
        assert decided.decision == br.FLAG_REVIEW  # never approve, never a silent denial
        assert decided.engine == rp.ENGINE_RULES


def test_no_combination_outside_eligibility_ever_approves():
    rules = [SIU_ROUTE, TL_ROUTE, PERIOD_DENY, LIABILITY_DENY, CATEGORY_DENY, *REVIEWS]
    for rule_result, ai in itertools.product(rules, AI_STATES):
        assert rp.combine(rule_result, ai).decision != br.APPROVE


# --- output contract ------------------------------------------------------------

@pytest.mark.parametrize("decision, route, legacy", [
    (br.APPROVE, None, "COVERAGE_SUPPORTED"),
    (br.DENY, None, "COVERAGE_ISSUE"),
    (br.FLAG_REVIEW, None, "NEEDS_REVIEW"),
    (br.ROUTE_SPECIALIST, br.SIU, "REFER_SIU"),
    (br.ROUTE_SPECIALIST, br.TOTAL_LOSS_APPRAISER, "NEEDS_REVIEW"),
])
def test_legacy_recommendation_mapping(decision, route, legacy):
    assert rp.legacy_recommendation(decision, route) == legacy


def test_confirmation_text_always_requires_a_licensed_adjuster():
    assert "licensed adjuster must confirm" in rp.confirmation_text(ELIGIBLE)
    assert "senior" not in rp.confirmation_text(ELIGIBLE)
    senior = rule(br.FLAG_REVIEW, br.GATE_FIRST_PASS_BAND_UNRESOLVED, eligible=True,
                  net="30000.00", senior=True)
    assert "senior-adjuster confirmation is required" in rp.confirmation_text(senior)


def test_model_facts_hide_the_rule_decision_and_da1_hint():
    facts = rp.model_facts(ELIGIBLE)
    text = repr(facts)
    assert facts["figures"]["net_payable_usd"] == "1000.00"
    assert "first_pass_band_unresolved" not in text
    assert "eligible" not in text and "rule_decision" not in text


def test_final_agent_cannot_carry_citations_of_its_own():
    """Step 5.7B.4E (ADR-024): the Final Agent's schema has no citation field;
    a stray citation from the model is dropped and plays no part in validation."""
    from claimsense_agents.final_recommendation_agent import FinalRecommendationOutput
    assert "cited_clause_ids" not in FinalRecommendationOutput.model_fields
    assert "coverage_reasoning" not in FinalRecommendationOutput.model_fields
    stray = FinalRecommendationOutput.model_validate({**final().model_dump(), "cited_clause_ids": ["CLS-FAKE-999"]})
    assert "cited_clause_ids" not in stray.model_dump()
    ai = full(final=stray)
    assert ai.status == rp.VALIDATED and "invalid_final_citations" not in ai.concerns
