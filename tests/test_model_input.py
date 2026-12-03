"""Step 8A: sensitive fields must never reach AI model prompts.

Uses real instructor claim/policy data with agents, RAG and MCP mocked,
so no OpenAI calls are made.
"""

import copy
import json
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from claimsense_agents.coverage_recommendation_agent import CoverageOutput, coverage_agent
from claimsense_agents.document_reader_agent import DamageEvidence, IncidentAccount, DocumentReaderOutput, document_reader_agent
from claimsense_agents.final_recommendation_agent import (
    FinalRecommendationOutput,
    final_recommendation_agent,
)
from claimsense_agents.fraud_siu_agent import FraudSIUOutput, fraud_siu_agent
from claimsense_agents.run_claim_workflow import run_claim_workflow
from services.model_input import (
    HOLDER_PLACEHOLDER,
    claim_for_model,
    policy_for_model,
    redact_holder_names,
)

from services.request_context import request_context

DATA_FILE = "data/instructor/claimsense_data.json"
# Step 5.3B: a claim that passes every confirmed business rule (DA-1 eligible),
# so all four agents still run. CLM-2024-2019 (Liability Only) is now a
# deterministic denial that skips the agents.
CLAIM_ID = "CLM-2024-1800"
FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJib2IifQ.fake-signature-for-prompt-test"


@pytest.fixture
def claim_and_policy():
    with open(DATA_FILE, encoding="utf-8") as file:
        data = json.load(file)
    claim = next(c for c in data["claims"] if c["claim_id"] == CLAIM_ID)
    policy = next(p for p in data["policies"] if p["policy_id"] == claim["policy_id"])
    return claim, policy


# --- Unit tests --------------------------------------------------------------

def test_claim_for_model_removes_sensitive_fields_and_keeps_facts(claim_and_policy):
    claim, _ = claim_and_policy
    original = copy.deepcopy(claim)

    safe = claim_for_model(claim)

    for field in ("holder", "assigned_adjuster", "access"):
        assert field not in safe
    assert safe["documents"], "document metadata should still be present"
    assert all("uploaded_by" not in doc for doc in safe["documents"])
    for field in ("claim_id", "incident_date", "fraud_risk_score", "incident_description"):
        assert safe[field] == claim[field]
    assert claim == original  # original untouched (incl. nested documents)


def test_policy_for_model_removes_holder_name(claim_and_policy):
    _, policy = claim_and_policy
    original = copy.deepcopy(policy)

    safe = policy_for_model(policy)

    assert "holder_first" not in safe and "holder_last" not in safe
    for field in ("policy_id", "coverage_type", "policy_start", "policy_end"):
        assert safe[field] == policy[field]
    assert policy == original


NAMES = ({"holder": "Jane Doe"}, {"holder_first": "Jane", "holder_last": "Doe"})


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Insured: Jane Doe.", f"Insured: {HOLDER_PLACEHOLDER}."),
        ("JANE DOE signed; jane doe called.", f"{HOLDER_PLACEHOLDER} signed; {HOLDER_PLACEHOLDER} called."),
        ("Mrs. Doe and jane arrived.", f"Mrs. {HOLDER_PLACEHOLDER} and {HOLDER_PLACEHOLDER} arrived."),
        ("Janet Doering and Mary Janeway", "Janet Doering and Mary Janeway"),  # whole words only
        ("No names here.", "No names here."),
    ],
)
def test_redact_holder_names(text, expected):
    assert redact_holder_names(text, *NAMES) == expected


def test_redact_holder_names_ignores_missing_names():
    assert redact_holder_names("Jane Doe", {}, {"holder_first": "", "holder_last": None}) == "Jane Doe"


# --- Workflow regression test ------------------------------------------------

def agent_outputs(incident_date):
    """Mock outputs keyed by agent name (Agent objects are not hashable)."""
    return {
        document_reader_agent.name: DocumentReaderOutput(
            incident_date=incident_date, incident_type=None, vehicle=None,
            missing_information=[], conflicting_information=[], summary="ok",
            incident_account=IncidentAccount(assessment="not_established", supporting_document_ids=[]),
            damage_evidence=DamageEvidence(assessment="not_established", supporting_document_ids=[]),
        ),
        coverage_agent.name: CoverageOutput(
            recommendation="COVERAGE_SUPPORTED", reasoning="ok",
            cited_clause_ids=["CL-1"], uncertainty=False,
        ),
        fraud_siu_agent.name: FraudSIUOutput(
            siu_referral_recommended=False, reasoning="ok",
            uncertainty=False, recommendation="NO_SIU_INDICATORS",
        ),
        final_recommendation_agent.name: FinalRecommendationOutput(
            recommendation="COVERAGE_SUPPORTED", summary="ok", coverage_reasoning="ok",
            fraud_reasoning="ok", cited_clause_ids=["CL-1"], uncertainty=False,
        ),
    }


def test_sensitive_fields_never_reach_agent_prompts(claim_and_policy, tmp_path, monkeypatch):
    claim, policy = claim_and_policy
    claim_before, policy_before = copy.deepcopy(claim), copy.deepcopy(policy)
    first, last, full = policy["holder_first"], policy["holder_last"], claim["holder"]

    documents = [{
        "document_id": "DOC-TEST",
        "content": (
            f"Insured {full.upper()} reported the accident on {claim['incident_date']}. "
            f"Signed: {first.lower()} {last}. Witness spoke to Mr. {last}."
        ),
    }]
    outputs = agent_outputs(claim["incident_date"])

    def fake_run_sync(agent, prompt):
        return MagicMock(final_output=outputs[agent.name])

    monkeypatch.setattr("services.audit_logger.AUDIT_FILE", tmp_path / "claim_audit.jsonl")
    with (
        patch("claimsense_agents.run_claim_workflow.get_claim_data", new_callable=AsyncMock,
              return_value={"claim": claim, "policy": policy, "documents": documents}),
        patch("claimsense_agents.run_claim_workflow.Runner.run_sync", side_effect=fake_run_sync) as runner,
        patch("claimsense_agents.run_claim_workflow.search_policy",
              return_value=[{"clause_id": "CL-1", "title": "Collision", "text": "Collision is covered.", "distance": 0.1}]) as search,
        # The caller's JWT is in the request context (as when called by the API
        # or CLI); it must never reach a prompt (SoW DEC-005).
        request_context("bob", "req-model-input", "senior-adjuster", access_token=FAKE_JWT),
    ):
        result = run_claim_workflow(CLAIM_ID)

    # Full path ran: all four agents were prompted.
    assert result["decision_source"] == "MODEL_WITH_DETERMINISTIC_VALIDATION"
    called_agents = [call.args[0] for call in runner.call_args_list]
    assert called_agents == [document_reader_agent, coverage_agent, fraud_siu_agent, final_recommendation_agent]

    prompts = {call.args[0].name: call.args[1] for call in runner.call_args_list}
    rag_queries = " ".join(str(call.args) + str(call.kwargs) for call in search.call_args_list)

    usernames = set(claim["access"]) | {claim["assigned_adjuster"]} | {
        doc["uploaded_by"] for doc in claim["documents"] if doc.get("uploaded_by")
    }
    access_reasons = {entry["reason"] for entry in claim["access"].values()}

    for name, prompt in prompts.items():
        lowered = prompt.lower()
        for holder_part in (full, first, last):
            assert holder_part.lower() not in lowered, f"holder name in {name} prompt"
        for user in usernames:
            assert not re.search(rf"\b{re.escape(user)}\b", lowered), f"user '{user}' in {name} prompt"
        for reason in access_reasons:
            assert reason not in prompt, f"access reason in {name} prompt"
        for key in ('"holder"', '"holder_first"', '"holder_last"', '"assigned_adjuster"', '"access"', '"uploaded_by"'):
            assert key not in prompt, f"{key} in {name} prompt"
        assert (FAKE_JWT in prompt) is False, f"JWT in {name} prompt"
        assert ("req-model-input" in prompt) is False, f"request id in {name} prompt"

    for holder_part in (full, first, last):
        assert holder_part.lower() not in rag_queries.lower()

    # Useful facts still reach the models; redaction actually happened.
    assert HOLDER_PLACEHOLDER in prompts[document_reader_agent.name]
    assert CLAIM_ID in prompts[coverage_agent.name]
    assert claim["incident_date"] in prompts[coverage_agent.name]

    # Original records are unchanged for RBAC, MCP, audit and business logic.
    assert claim == claim_before
    assert policy == policy_before
