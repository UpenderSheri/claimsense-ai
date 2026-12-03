"""Step 5.7B.4M (ADR-029): the Document Reader's required, affirmative incident-account
assessment, independent of the damage assessment (ADR-028).

Real workflow with MCP, retrieval and agents mocked (no OpenAI). Claims are instructor
records selected by rule, with SYNTHETIC variants marked. No case id, fixture wording
or label is used by the application.
"""

import pytest
from pydantic import ValidationError
from test_pending_documents import BASE, decide, estimate_text, variant, with_status
from test_workflow_business_rules import LIABILITY_ID, SIU_ID, TOTAL_LOSS_ID

from claimsense_agents.document_reader_agent import (
    DamageEvidence,
    DocumentReaderOutput,
    IncidentAccount,
    document_reader_agent,
)
from claimsense_eval import checkpoint
from claimsense_eval import diagnostics as dx
from services import business_rules as br

READER = document_reader_agent.name
CONSISTENT_DAMAGE = "consistent_with_incident"


def clean_variant(inventory=BASE, **texts):
    claim, policy, documents = variant(inventory=inventory, texts={})
    by_type = {"REPAIR_ESTIMATE": estimate_text(claim), **texts}
    return claim, policy, [{**d, "content": by_type.get(d["document_type"], d["content"])} if d["content"] else d
                           for d in documents]


def readable(documents):
    return [d["document_id"] for d in documents if d.get("content")]


def with_assessments(account, damage=CONSISTENT_DAMAGE, account_ids="readable", inventory=BASE, **texts):
    claim, policy, documents = clean_variant(inventory, **texts)
    ids = {"readable": readable(documents), "none": [], "unknown": ["DOC-99999"],
           "pending": [d["document_id"] for d in documents if not d.get("content")]}[account_ids]
    outputs = {READER: {"incident_account": IncidentAccount(assessment=account, supporting_document_ids=ids),
                        "damage_evidence": DamageEvidence(assessment=damage,
                                                          supporting_document_ids=readable(documents))}}
    return decide(claim, policy, documents, **outputs)


# --- Schema --------------------------------------------------------------------------------------------

def test_incident_account_is_required_and_controlled():
    base = dict(incident_date="2024-02-14", incident_type=None, vehicle=None, missing_information=[],
                conflicting_information=[], summary="ok",
                damage_evidence={"assessment": CONSISTENT_DAMAGE, "supporting_document_ids": ["DOC-00001"]})
    with pytest.raises(ValidationError):
        DocumentReaderOutput(**base)                                                         # missing
    with pytest.raises(ValidationError):
        DocumentReaderOutput(**base, incident_account={"assessment": "mostly_fine", "supporting_document_ids": []})
    with pytest.raises(ValidationError):
        DocumentReaderOutput(**base, incident_account={"assessment": "consistent"})        # no ids field
    assert {"incident_account", "damage_evidence"} <= set(DocumentReaderOutput.model_json_schema()["required"])
    assert dx.ACCOUNT_ASSESSMENTS == {"consistent", "contradicted", "not_established"}


# --- Affirmation required; independence from the damage assessment ------------------------------------

def test_consistent_account_and_damage_with_readable_support_can_be_approved():
    result, _ = with_assessments("consistent")
    assert result["decision"] == br.APPROVE and result["additional_concerns"] == []
    assert result["incident_account"]["confirmed"] is True and result["damage_evidence"]["confirmed"] is True


@pytest.mark.parametrize("account", ["contradicted", "not_established"])
def test_a_contradicted_or_unestablished_account_blocks_approval_even_with_consistent_damage(account):
    result, _ = with_assessments(account)
    assert result["decision"] == br.FLAG_REVIEW
    assert f"incident_account:{account}" in result["additional_concerns"]
    assert result["damage_evidence"]["confirmed"] is True and result["incident_account"]["confirmed"] is False
    assert result["business_rules"]["figures"]["net_payable_usd"] is not None          # figures unchanged


@pytest.mark.parametrize("damage", ["pre_existing_or_unrelated", "mixed_may_include_unrelated", "not_established"])
def test_a_consistent_account_never_compensates_for_unconfirmed_damage(damage):
    result, _ = with_assessments("consistent", damage)
    assert result["decision"] == br.FLAG_REVIEW and f"damage_evidence:{damage}" in result["additional_concerns"]
    assert result["incident_account"]["confirmed"] is True


@pytest.mark.parametrize("account_ids, concern", [("none", "incident_account:unsupported")])
def test_an_affirmed_account_without_support_blocks_approval(account_ids, concern):
    result, _ = with_assessments("consistent", account_ids=account_ids)
    assert result["decision"] == br.FLAG_REVIEW and concern in result["additional_concerns"]


def test_an_affirmed_account_citing_a_pending_document_blocks_approval():
    result, _ = with_assessments("consistent", account_ids="pending",
                                 inventory=with_status("DAMAGE_PHOTOS", "Pending"))
    assert result["decision"] == br.FLAG_REVIEW and "incident_account:unsupported" in result["additional_concerns"]


def test_an_affirmed_account_citing_an_unknown_document_is_rejected_by_validation():
    result, _ = with_assessments("consistent", account_ids="unknown")
    assert result["decision"] == br.FLAG_REVIEW
    assert "unknown_document_id:document_reader" in result["output_validation"]["violations"]


# --- No corroboration requirement -------------------------------------------------------------------------

def test_the_claimants_own_readable_account_suffices_without_police_or_witness_documents():
    """A claim whose inventory has no police report or witness statement can still be approved."""
    result, _ = with_assessments("consistent", inventory=[("FNOL_FORM", "Completed"), ("REPAIR_ESTIMATE", "Completed")])
    assert result["decision"] == br.APPROVE


# --- Precedence and existing protections ------------------------------------------------------------------

@pytest.mark.parametrize("claim_id, decision, route", [
    (SIU_ID, br.ROUTE_SPECIALIST, br.SIU), (TOTAL_LOSS_ID, br.ROUTE_SPECIALIST, br.TOTAL_LOSS_APPRAISER),
    (LIABILITY_ID, br.DENY, None),
])
def test_mandatory_outcomes_take_precedence_over_account_concerns(claim_id, decision, route):
    claim, policy, documents = variant(claim_id, inventory=BASE, texts={})
    contradicted = IncidentAccount(assessment="contradicted", supporting_document_ids=[])
    result, _ = decide(claim, policy, documents, **{READER: {"incident_account": contradicted}})
    assert (result["decision"], result["specialist_route"]) == (decision, route)


def test_existing_protections_still_block_when_both_assessments_are_affirmed():
    claim, policy, documents = clean_variant(FNOL_FORM="Date of loss: 2020-01-01.")
    result, _ = decide(claim, policy, documents)
    assert result["decision"] == br.FLAG_REVIEW
    assert any(c.startswith("document_loss_date_mismatch:") for c in result["additional_concerns"])


# --- Instructions: the review findings are addressed --------------------------------------------------------

def test_reader_instructions_keep_the_assessments_independent_and_explicit():
    text = " ".join(document_reader_agent.instructions.split())
    for phrase in (
        "Reporting that documents contradict each other or the claim record is evidence for the adjuster, "
        "not a fraud assessment: always report it.",
        "who was involved, whether another party was present or identified, or who was at fault",
        "Report a finding in EVERY field it applies to",
        "consistent damage does not mean the accounts of the incident agree",
        "Incident account assessment (always required)",
        "Police reports and witness statements are not required.",
        "damage_evidence.assessment is about the physical DAMAGE only",
    ):
        assert phrase in text, phrase


# --- Diagnostics ---------------------------------------------------------------------------------------------

def test_account_codes_are_allowlisted_and_card_values_sanitized():
    for code in ("incident_account:contradicted", "incident_account:not_established", "incident_account:missing",
                 "incident_account:unsupported"):
        assert dx.is_allowed(code) and dx.concern_category(code) == "document_evidence", code
    for code in ("incident_account:consistent", "incident_account:the police disagree"):
        assert not dx.is_allowed(code), code
    result, _ = with_assessments("contradicted")
    card = checkpoint.sanitize_result(result)
    assert card["incident_account"] == {"assessment": "contradicted",
                                        "supporting_document_ids": result["incident_account"]["supporting_document_ids"],
                                        "confirmed": False}
    assert dx.safe_incident_account({"assessment": "free text"}) is None
