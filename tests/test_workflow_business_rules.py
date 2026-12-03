"""Step 5.3B: integration of the business-rules engine into run_claim_workflow.

The real workflow runs end to end with MCP, RAG and all four agents mocked
(no OpenAI calls). Claims come from the instructor dataset; claims for a given
gate are selected by running the rules engine, never by hardcoded IDs. A few
tests use SYNTHETIC variants (marked as such) to reach combinations the
dataset does not contain.
"""

import copy
import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from claimsense_agents.coverage_recommendation_agent import CoverageOutput, coverage_agent
from claimsense_agents.document_reader_agent import (
    DamageEvidence,
    DocumentReaderOutput,
    IncidentAccount,
    document_reader_agent,
)
from claimsense_agents.final_recommendation_agent import (
    FinalRecommendationOutput,
    final_recommendation_agent,
)
from claimsense_agents.fraud_siu_agent import FraudSIUOutput, fraud_siu_agent
from claimsense_agents.run_claim_workflow import AUTHORITATIVE_FACTS_NOTE, run_claim_workflow
from mcp_client.client import MCPToolError
from services import business_rules as br

DATA_FILE = "data/instructor/claimsense_data.json"
CLAUSES = [
    {"clause_id": "CLS-COLL-001", "title": "Collision", "text": "Collision is covered.", "distance": 0.1},
    {"clause_id": "CLS-PER-006", "title": "Period", "text": "Policy period.", "distance": 0.2},
]
AGENT_ORDER = [document_reader_agent, coverage_agent, fraud_siu_agent, final_recommendation_agent]
LEGACY_KEYS = {"claim_id", "recommendation", "decision_source", "cited_clause_ids", "uncertainty",
               "human_review_required", "reason", "summary", "coverage_reasoning", "fraud_reasoning",
               "fraud_siu"}
NEW_KEYS = {"decision", "specialist_route", "engine", "gate_fired", "ai_analysis_status",
            "additional_concerns", "business_rules", "next_step", "requires_senior_confirmation",
            "confirmation", "rule_source_clauses", "output_validation", "policy_exception",
            "business_rules_with_exception", "model_config"}


with open(DATA_FILE, encoding="utf-8") as _file:
    _DATA = json.load(_file)
_POLICIES = {p["policy_id"]: p for p in _DATA["policies"]}


def record(claim_id):
    claim = next(c for c in _DATA["claims"] if c["claim_id"] == claim_id)
    return copy.deepcopy(claim), copy.deepcopy(_POLICIES[claim["policy_id"]])


def claims_where(predicate):
    found = []
    for claim in _DATA["claims"]:
        result = br.evaluate(claim, _POLICIES[claim["policy_id"]])
        if predicate(result):
            found.append(claim["claim_id"])
    assert found, "the instructor dataset should contain this case"
    return found


def first_claim(predicate):
    return claims_where(predicate)[0]


ELIGIBLE_ID = first_claim(lambda r: r.eligible_for_approval)
SIU_ID = first_claim(lambda r: r.specialist_route == br.SIU)
TOTAL_LOSS_ID = first_claim(lambda r: r.specialist_route == br.TOTAL_LOSS_APPRAISER)
LIABILITY_ID = first_claim(lambda r: r.reasons[0].code == "liability_only_first_party")
PERIOD_ID = first_claim(lambda r: r.reasons[0].code == "outside_policy_period")
INJURY_ID = first_claim(lambda r: r.gate_fired == br.GATE_INJURY)
DOCUMENTATION_ID = first_claim(lambda r: r.gate_fired == br.GATE_DOCUMENTATION)


def documents_for(claim):
    """One readable document. Step 5.7B.4L: it is one of the claim's inventory documents,
    as MCP would return it (an affirmative damage assessment may only cite those)."""
    inventory = [d.get("document_id") for d in claim.get("documents") or [] if d.get("document_id")]
    return [{"document_id": inventory[0] if inventory else "DOC-TEST",
             "content": f"Loss occurred on {claim['incident_date']}."}]


# Step 5.7B.4L: a clean Reader affirms the damage, citing every readable document of
# the claim; run() replaces this marker with those ids (the documents vary by test).
ALL_READABLE = "ALL_READABLE_DOCUMENTS"
CONFIRMED_DAMAGE = DamageEvidence(assessment="consistent_with_incident", supporting_document_ids=[ALL_READABLE])
CONFIRMED_ACCOUNT = IncidentAccount(assessment="consistent", supporting_document_ids=[ALL_READABLE])   # 5.7B.4M
ASSESSMENTS = ("incident_account", "damage_evidence")


def _with_ids(output, ids):
    """Replace the ALL_READABLE marker in both Reader assessments with real ids."""
    updates = {}
    for field_name in ASSESSMENTS:
        evidence = getattr(output, field_name, None)
        if evidence is not None and evidence.supporting_document_ids == [ALL_READABLE]:
            updates[field_name] = evidence.model_copy(update={"supporting_document_ids": list(ids)})
    return output.model_copy(update=updates) if updates else output


def affirmed_from_prompt(output, prompt):
    """Replace the ALL_READABLE marker with the readable document ids in a Reader prompt."""
    from support.fake_openai import READABLE_DOCUMENT
    return _with_ids(output, sorted(set(READABLE_DOCUMENT.findall(prompt))))


def clean_outputs(incident_date, **overrides):
    outputs = {
        document_reader_agent.name: DocumentReaderOutput(
            incident_date=incident_date, incident_type=None, vehicle=None,
            missing_information=[], conflicting_information=[], summary="ok",
            incident_account=CONFIRMED_ACCOUNT, damage_evidence=CONFIRMED_DAMAGE),
        coverage_agent.name: CoverageOutput(
            recommendation="COVERAGE_SUPPORTED", reasoning="ok",
            cited_clause_ids=["CLS-COLL-001"], uncertainty=False),
        fraud_siu_agent.name: FraudSIUOutput(
            siu_referral_recommended=False, fraud_indicators=[], reasoning="ok",
            uncertainty=False, recommendation="NO_SIU_INDICATORS"),
        final_recommendation_agent.name: FinalRecommendationOutput(
            recommendation="COVERAGE_SUPPORTED", summary="model summary", coverage_reasoning="ok",
            fraud_reasoning="ok", cited_clause_ids=["CLS-COLL-001"], uncertainty=False),
    }
    for name, changes in overrides.items():
        outputs[name] = outputs[name].model_copy(update=changes)
    return outputs


@pytest.fixture(autouse=True)
def isolated_audit(tmp_path, monkeypatch):
    path = tmp_path / "claim_audit.jsonl"
    monkeypatch.setattr("services.audit_logger.AUDIT_FILE", path)
    return path


def run(claim, policy, *, documents="default", outputs=None, fail_at=None, clauses=CLAUSES,
        search_error=None):
    """Run the real workflow with MCP, RAG and agents mocked."""
    if documents == "default":
        documents = documents_for(claim)
    outputs = dict(outputs or clean_outputs(claim["incident_date"]))
    reader = outputs.get(document_reader_agent.name)
    if reader is not None:
        inventory = {d.get("document_id") for d in claim.get("documents") or []}
        readable = [d["document_id"] for d in documents or []
                    if d.get("document_id") in inventory and isinstance(d.get("content"), str) and d["content"].strip()]
        outputs[document_reader_agent.name] = _with_ids(reader, readable)

    def fake_run_sync(agent, prompt):
        if agent.name == fail_at:
            raise RuntimeError("model unavailable: secret-ish detail")
        return MagicMock(final_output=outputs[agent.name])

    search_kwargs = {"side_effect": search_error} if search_error else {"return_value": clauses}
    with (
        patch("claimsense_agents.run_claim_workflow.get_claim_data", new_callable=AsyncMock,
              return_value={"claim": claim, "policy": policy, "documents": documents}),
        patch("claimsense_agents.run_claim_workflow.Runner.run_sync", side_effect=fake_run_sync) as runner,
        patch("claimsense_agents.run_claim_workflow.search_policy", **search_kwargs) as search,
    ):
        result = run_claim_workflow(claim["claim_id"])
    called = [call.args[0] for call in runner.call_args_list]
    prompts = {call.args[0].name: call.args[1] for call in runner.call_args_list}
    return result, called, prompts, search


def assert_contract(result):
    assert LEGACY_KEYS | NEW_KEYS <= set(result)
    assert result["human_review_required"] is True
    assert "licensed adjuster must confirm" in result["confirmation"]
    assert result["decision"] in {br.APPROVE, br.DENY, br.FLAG_REVIEW, br.ROUTE_SPECIALIST}
    assert (result["specialist_route"] is not None) == (result["decision"] == br.ROUTE_SPECIALIST)


# --- Approval eligibility (DA-1) --------------------------------------------------

def test_eligible_claim_with_clean_validated_analysis_recommends_approval():
    claim, policy = record(ELIGIBLE_ID)
    result, called, _, _ = run(claim, policy)

    assert_contract(result)
    assert called == AGENT_ORDER
    assert result["decision"] == br.APPROVE
    assert result["recommendation"] == "COVERAGE_SUPPORTED"
    assert result["engine"] == "model_assisted"
    assert result["decision_source"] == "MODEL_WITH_DETERMINISTIC_VALIDATION"
    assert result["ai_analysis_status"] == "validated"
    assert result["additional_concerns"] == []
    assert result["summary"] == "model summary"
    # Figures come from the rules engine, never from a model.
    expected = br.evaluate(claim, policy).figures.net_payable_usd
    assert result["business_rules"]["figures"]["net_payable_usd"] == str(expected)


@pytest.mark.parametrize("agent, changes, concern", [
    (document_reader_agent, {"missing_information": ["repair invoice"]}, "documents_missing_information"),
    (document_reader_agent, {"conflicting_information": ["speed"]}, "documents_conflicting_information"),
    (coverage_agent, {"recommendation": "COVERAGE_ISSUE"}, "coverage_agent:COVERAGE_ISSUE"),
    (coverage_agent, {"uncertainty": True}, "coverage_agent_uncertain"),
    (fraud_siu_agent, {"recommendation": "REFER_SIU", "siu_referral_recommended": True}, "fraud_agent:REFER_SIU"),
    (fraud_siu_agent, {"recommendation": "NEEDS_REVIEW"}, "fraud_agent:NEEDS_REVIEW"),
    (fraud_siu_agent, {"fraud_indicators": ["prior claims"]}, "fraud_indicators_noted"),
    (final_recommendation_agent, {"recommendation": "NEEDS_REVIEW"}, "final_agent:NEEDS_REVIEW"),
    (final_recommendation_agent, {"uncertainty": True}, "final_agent_uncertain"),
])
def test_eligible_claim_with_additional_concerns_is_flagged(agent, changes, concern):
    claim, policy = record(ELIGIBLE_ID)
    outputs = clean_outputs(claim["incident_date"], **{agent.name: changes})
    result, called, _, _ = run(claim, policy, outputs=outputs)

    assert_contract(result)
    assert called == AGENT_ORDER
    assert result["decision"] == br.FLAG_REVIEW
    assert result["specialist_route"] is None  # fraud suspicion < 0.70 is review, not SIU
    assert result["recommendation"] == "NEEDS_REVIEW"
    assert result["engine"] == "model_assisted"
    assert concern in result["additional_concerns"]


@pytest.mark.parametrize("agent", AGENT_ORDER, ids=lambda a: a.name)
def test_model_failure_falls_back_to_rules_and_never_approves(agent):
    claim, policy = record(ELIGIBLE_ID)
    result, called, _, _ = run(claim, policy, fail_at=agent.name)

    assert_contract(result)
    assert called[-1] == agent  # stopped at the failing agent
    assert result["decision"] == br.FLAG_REVIEW
    assert result["engine"] == "rules"
    assert result["decision_source"] == "DETERMINISTIC_FALLBACK"
    assert result["ai_analysis_status"] == "failed"
    assert "ai_analysis_failed:RuntimeError" in result["additional_concerns"]
    assert result["summary"] is None
    assert "secret-ish detail" not in json.dumps(result)  # exception text never surfaces


@pytest.mark.parametrize("scenario", ["no-documents", "date-mismatch", "no-date", "no-clauses",
                                      "rag-error", "invalid-coverage-citation",
                                      "final-cites-unvalidated-clause", "disclaimed-review"])
def test_missing_evidence_or_invalid_output_never_approves(scenario):
    claim, policy = record(ELIGIBLE_ID)
    kwargs = {}
    expected_agents = AGENT_ORDER
    date = claim["incident_date"]
    if scenario == "no-documents":
        kwargs["documents"] = []
        expected_agents = []
    elif scenario in ("date-mismatch", "no-date"):
        kwargs["outputs"] = clean_outputs(
            date, **{document_reader_agent.name: {"incident_date": None if scenario == "no-date" else "1999-01-01"}})
        expected_agents = AGENT_ORDER[:1]
    elif scenario == "no-clauses":
        kwargs["clauses"] = []
        expected_agents = AGENT_ORDER[:1]
    elif scenario == "rag-error":
        kwargs["search_error"] = ConnectionError("vector store down")
        expected_agents = AGENT_ORDER[:1]
    elif scenario == "invalid-coverage-citation":
        kwargs["outputs"] = clean_outputs(date, **{coverage_agent.name: {"cited_clause_ids": ["CLS-FAKE-999"]}})
        expected_agents = AGENT_ORDER[:2]  # Milestone 3: stop before Fraud/Final
    elif scenario == "final-cites-unvalidated-clause":
        # Step 5.7B.4E: the Final Agent no longer cites; a clause it names in its text
        # must be one of the Coverage Agent's validated citations (CLS-PER-006 is
        # retrieved but was not cited by the Coverage Agent).
        kwargs["outputs"] = clean_outputs(
            date, **{final_recommendation_agent.name: {"summary": "Coverage applies under CLS-PER-006."}})
    elif scenario == "disclaimed-review":
        kwargs["outputs"] = clean_outputs(
            date, **{final_recommendation_agent.name: {"human_review_required": False}})

    result, called, _, _ = run(claim, policy, **kwargs)

    assert_contract(result)
    assert called == expected_agents
    assert result["decision"] == br.FLAG_REVIEW
    assert result["engine"] == "rules"
    assert result["decision_source"] == "DETERMINISTIC_FALLBACK"
    assert result["ai_analysis_status"] != "validated"
    assert result["summary"] is None  # unvalidated model prose is not surfaced


# --- Mandatory gates ---------------------------------------------------------------

FAILURE_MODES = [None, document_reader_agent.name, final_recommendation_agent.name]


@pytest.mark.parametrize("fail_at", FAILURE_MODES)
@pytest.mark.parametrize("claim_id, route, legacy", [
    (SIU_ID, br.SIU, "REFER_SIU"),
    (TOTAL_LOSS_ID, br.TOTAL_LOSS_APPRAISER, "NEEDS_REVIEW"),
])
def test_mandatory_specialist_routes_are_never_overridden(claim_id, route, legacy, fail_at):
    claim, policy = record(claim_id)
    # Agents that would like to "approve": the route must still hold.
    result, _, _, _ = run(claim, policy, fail_at=fail_at)

    assert_contract(result)
    assert result["decision"] == br.ROUTE_SPECIALIST
    assert result["specialist_route"] == route
    assert result["recommendation"] == legacy


@pytest.mark.parametrize("claim_id, gate", [(INJURY_ID, br.GATE_INJURY),
                                            (DOCUMENTATION_ID, br.GATE_DOCUMENTATION)])
def test_mandatory_manual_review_is_never_upgraded(claim_id, gate):
    claim, policy = record(claim_id)
    result, called, _, _ = run(claim, policy)  # clean, validated analysis

    assert_contract(result)
    assert called == AGENT_ORDER
    assert result["gate_fired"] == gate
    assert result["decision"] == br.FLAG_REVIEW
    if gate == br.GATE_INJURY:
        assert result["next_step"] == br.INJURY_NEXT_STEP


def test_liability_only_denial_skips_agents_and_rag():
    claim, policy = record(LIABILITY_ID)
    result, called, _, search = run(claim, policy)

    assert_contract(result)
    assert called == []
    search.assert_not_called()
    assert result["decision"] == br.DENY
    assert result["recommendation"] == "COVERAGE_ISSUE"
    assert result["decision_source"] == "DETERMINISTIC_FALLBACK"
    assert "ai_not_run:confirmed_coverage_denial" in result["additional_concerns"]
    assert "CLS-LIAB-003" in result["rule_source_clauses"]
    assert result["cited_clause_ids"] == []  # never presented as a retrieved citation


def test_policy_period_denial_with_confirmed_date_runs_only_the_document_reader():
    claim, policy = record(PERIOD_ID)
    result, called, _, search = run(claim, policy)

    assert called == AGENT_ORDER[:1]
    search.assert_not_called()
    assert result["decision"] == br.DENY
    assert result["recommendation"] == "COVERAGE_ISSUE"
    assert "CLS-PER-006" in result["rule_source_clauses"]


@pytest.mark.parametrize("scenario", ["no-documents", "date-mismatch", "reader-failure"])
def test_policy_period_denial_without_date_confirmation_goes_to_review(scenario):
    """Milestone 3 safety behaviour: an unverified incident date is reviewed,
    not silently denied (and never approved)."""
    claim, policy = record(PERIOD_ID)
    kwargs = {"no-documents": {"documents": []},
              "date-mismatch": {"outputs": clean_outputs(
                  claim["incident_date"], **{document_reader_agent.name: {"incident_date": "1999-01-01"}})},
              "reader-failure": {"fail_at": document_reader_agent.name}}[scenario]
    result, _, _, search = run(claim, policy, **kwargs)

    search.assert_not_called()
    assert result["decision"] == br.FLAG_REVIEW
    assert result["recommendation"] == "NEEDS_REVIEW"
    assert result["business_rules"]["rule_decision"] == br.DENY  # the rule finding stays visible


def test_gate_precedence_fraud_outranks_coverage_denial():
    """SYNTHETIC variant: an eligible claim moved outside its policy period with
    a fraud score at the threshold. Gate 1 (SIU) wins over gate 2 (deny)."""
    claim, policy = record(ELIGIBLE_ID)
    claim["fraud_risk_score"] = "0.70"
    claim["incident_date"] = "1999-01-01"
    result, _, _, _ = run(claim, policy)

    assert result["decision"] == br.ROUTE_SPECIALIST and result["specialist_route"] == br.SIU
    assert result["gate_fired"] == br.GATE_FRAUD


@pytest.mark.parametrize("change, gate", [
    ({"incident_type": "Meteor strike"}, br.GATE_UNKNOWN_LOSS_CATEGORY),
    ({"fraud_risk_score": None}, br.GATE_INVALID_INPUT),
], ids=["unknown-incident-type", "invalid-input"])
def test_unknown_type_and_invalid_input_never_approve(change, gate):
    """SYNTHETIC variants of an eligible instructor claim."""
    claim, policy = record(ELIGIBLE_ID)
    claim.update(change)
    result, _, _, _ = run(claim, policy)

    assert result["gate_fired"] == gate
    assert result["decision"] == br.FLAG_REVIEW


def test_no_instructor_claim_is_approved_without_validated_analysis():
    for claim_data in _DATA["claims"]:
        claim, policy = record(claim_data["claim_id"])
        rules = br.evaluate(claim, policy)
        failed, _, _, _ = run(claim, policy, fail_at=document_reader_agent.name)
        clean, _, _, _ = run(claim, policy)

        assert failed["decision"] != br.APPROVE
        # Step 5.7B.4I: a deterministic evidence concern (e.g. a pending police report,
        # PA-DOC-1) also blocks an eligible claim; clean AI alone never overrides it.
        from services.evidence_checks import evidence_flags
        blocked = bool(evidence_flags(claim, documents_for(claim)))
        assert (clean["decision"] == br.APPROVE) == (rules.eligible_for_approval and not blocked)
        if rules.decision == br.ROUTE_SPECIALIST:
            assert failed["decision"] == clean["decision"] == br.ROUTE_SPECIALIST
        if rules.decision == br.DENY:
            assert clean["decision"] == br.DENY


# --- Authoritative figures and senior confirmation -----------------------------------

def test_figures_are_given_to_agents_as_authoritative_and_rule_decision_is_hidden():
    claim, policy = record(ELIGIBLE_ID)
    _, _, prompts, _ = run(claim, policy)
    net = str(br.evaluate(claim, policy).figures.net_payable_usd)

    for agent in AGENT_ORDER[1:]:
        prompt = prompts[agent.name]
        assert AUTHORITATIVE_FACTS_NOTE in prompt
        assert f'"net_payable_usd": "{net}"' in prompt
        for hidden in ("eligible_for_approval", "first_pass_band_unresolved", "rule_decision", "DA-1"):
            assert hidden not in prompt
    assert AUTHORITATIVE_FACTS_NOTE not in prompts[document_reader_agent.name]


def test_net_payable_above_25000_requires_senior_confirmation():
    """SYNTHETIC variant: higher estimate and ACV (still below the total-loss ratio)."""
    claim, policy = record(ELIGIBLE_ID)
    claim["vehicle_acv_usd"] = "100000"
    claim["repair_estimate_usd"] = "40000"
    result, _, _, _ = run(claim, policy)

    assert result["decision"] == br.APPROVE
    assert result["requires_senior_confirmation"] is True
    assert "senior-adjuster confirmation is required" in result["confirmation"]
    assert Decimal(result["business_rules"]["figures"]["net_payable_usd"]) > Decimal("25000")


# --- Security regression ----------------------------------------------------------

@pytest.mark.parametrize("code", ["UNAUTHENTICATED", "FORBIDDEN"])
def test_mcp_authorization_errors_propagate_and_are_never_a_fallback(code):
    with (
        patch("claimsense_agents.run_claim_workflow.get_claim_data", new_callable=AsyncMock,
              side_effect=MCPToolError(code, "denied")),
        patch("claimsense_agents.run_claim_workflow.Runner.run_sync") as runner,
        patch("claimsense_agents.run_claim_workflow.search_policy") as search,
        patch("claimsense_agents.run_claim_workflow.log_claim_decision") as decision_log,
    ):
        with pytest.raises(MCPToolError):
            run_claim_workflow(ELIGIBLE_ID)
    runner.assert_not_called()
    search.assert_not_called()
    decision_log.assert_not_called()


def test_decision_audit_records_the_new_fields(isolated_audit):
    claim, policy = record(ELIGIBLE_ID)
    run(claim, policy, fail_at=coverage_agent.name)

    entry = json.loads(isolated_audit.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["decision"] == br.FLAG_REVIEW
    assert entry["engine"] == "rules"
    assert entry["gate_fired"] == br.GATE_FIRST_PASS_BAND_UNRESOLVED
    assert entry["specialist_route"] is None
    assert entry["recommendation"] == "NEEDS_REVIEW"
    assert entry["human_review_required"] is True


def test_result_contains_no_policyholder_or_access_data():
    claim, policy = record(ELIGIBLE_ID)
    result, _, _, _ = run(claim, policy)
    text = json.dumps(result).lower()

    for value in (claim["holder"], policy["holder_first"], policy["holder_last"], claim["assigned_adjuster"]):
        assert value.lower() not in text
    for user in claim["access"]:
        assert f'"{user.lower()}"' not in text
