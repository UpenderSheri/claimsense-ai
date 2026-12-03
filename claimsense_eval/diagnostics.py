"""Structured, privacy-safe diagnostics for evaluation reports (Step 5.7B.2).

Everything here works on CODES the application already emits (no prose):
- AI concern codes: `additional_concerns` on the card (recommendation_policy,
  output_validator, policy_exceptions, the workflow), e.g.
  "fraud_agent:NEEDS_REVIEW", "incident_date_not_verified_by_documents".
- Validator rejection codes: output-validator violation labels
  ("code:agent") and the deterministic invalid-output codes of assess_ai.
- Failure classes: the exception TYPE NAME recorded as
  "ai_analysis_failed:<Type>" (never the message).

Step 5.7B.3A: codes are checked against an explicit ALLOWLIST (fixed codes,
the agents' enum values read from their output types, exception class names,
document ids of the form DOC-ddddd). Anything else becomes
"unrecognised_code", so model-generated text can never reach a report through
these fields. tests/test_eval_reporting.py checks that every code literal in
the application source is on the list.
"""

import re
from collections import Counter
from typing import get_args

UNRECOGNISED = "unrecognised_code"

# Validator rejection categories. Each code makes the AI analysis invalid.
REJECTION_CATEGORIES = {
    "invalid_coverage_citations": "citation",
    "invalid_final_citations": "citation",
    "unsupported_clause_reference": "citation",
    "unsupported_amount": "financial",
    "sensitive_data_leak": "security",
    "cross_record_reference": "security",
    "unknown_document_id": "security",
    "human_confirmation_disclaimed": "authority",
    "unauthorized_decision_claim": "authority",
    "final_agent_disclaimed_human_review": "authority",
    "no_policy_clauses_retrieved": "retrieval",
}
# Output-validator violation codes (services/output_validator.py) and the agents they name.
VIOLATION_CODES = frozenset({"unsupported_amount", "unknown_document_id", "cross_record_reference",
                             "unsupported_clause_reference", "sensitive_data_leak",
                             "human_confirmation_disclaimed", "unauthorized_decision_claim"})
VALIDATED_AGENTS = frozenset({"document_reader", "coverage", "fraud", "final"})
# Fixed concern codes (recommendation_policy.assess_ai, the workflow's skipped/stopped reasons).
FIXED_CONCERNS = frozenset({
    "incident_date_not_verified_by_documents", "documents_missing_information",
    "documents_conflicting_information", "claim_documents_missing", "claim_document_text_unavailable",
    "no_policy_clauses_retrieved", "invalid_coverage_citations", "invalid_final_citations",
    "final_agent_disclaimed_human_review", "coverage_agent_uncertain", "fraud_indicators_noted",
    "fraud_agent_uncertain", "final_agent_uncertain", "ai_not_run:confirmed_coverage_denial",
    # Step 5.7B.4B deterministic evidence checks (services/evidence_checks.py)
    "estimate_document_mismatch", "fraud_indicator:multiple_prior_claims",
    # Step 5.7B.4I pending-document policy (PA-DOC-1)
    "pending_proof_of_loss_document:police_report", "pending_proof_of_loss_document:witness_statement",
    "pending_fnol_insufficient:no_readable_repair_estimate", "pending_fnol_insufficient:loss_date_not_confirmed",
    "pending_fnol_insufficient:conflicting_loss_dates", "pending_document_unknown_type"})
# services/policy_exceptions.py problem codes (reported as policy_exception_unsupported:<code>).
EXCEPTION_PROBLEMS = frozenset({
    "coverage_output_not_validated", "exception_not_applicable_to_rule_outcome",
    "loss_not_after_expiration_date", "clause_does_not_document_exception", "clause_not_retrieved",
    "retrieved_clause_text_lacks_exception", "document_not_in_claim_inventory",
    "document_type_not_evidence_for_exception", "document_text_unavailable", "premium_received_date_invalid",
    "premium_not_received_before_loss", "premium_date_not_in_document"})
INJECTION_FIELD = re.compile(r"^(?:incident_description|damage_description|document:DOC-\d{5})$")
EXCEPTION_TYPE = re.compile(r"^[A-Z][A-Za-z0-9_]{0,63}$")      # a Python class name, never a message


def _agent_enums() -> dict[str, frozenset]:
    """The agents' recommendation values, from their typed output models."""
    from claimsense_agents.coverage_recommendation_agent import CoverageOutput
    from claimsense_agents.final_recommendation_agent import FinalRecommendationOutput
    from claimsense_agents.fraud_siu_agent import FraudSIUOutput
    return {prefix: frozenset(get_args(model.model_fields["recommendation"].annotation))
            for prefix, model in (("coverage_agent", CoverageOutput), ("fraud_agent", FraudSIUOutput),
                                  ("final_agent", FinalRecommendationOutput))}


AGENT_ENUMS = _agent_enums()


def _reader_codes() -> dict[str, frozenset]:
    """Step 5.7B.4B: the Document Reader's controlled indicator codes."""
    from claimsense_agents.document_reader_agent import EmbeddedInstruction, ExclusionIndicator
    return {"documents_exclusion_indicator": frozenset(get_args(ExclusionIndicator.model_fields["code"].annotation)),
            "documents_embedded_instruction": frozenset(get_args(EmbeddedInstruction.model_fields["code"].annotation))}


READER_CODES = _reader_codes()


def _damage_evidence_values() -> frozenset:
    """Step 5.7B.4L (ADR-028): the Reader's damage assessments."""
    from claimsense_agents.document_reader_agent import DamageEvidence
    return frozenset(get_args(DamageEvidence.model_fields["assessment"].annotation))


DAMAGE_ASSESSMENTS = _damage_evidence_values()
# Concern tails: every assessment that does not confirm the damage, plus the two
# structural reasons (no assessment; an affirmative one without readable support).
DAMAGE_EVIDENCE_CONCERNS = (DAMAGE_ASSESSMENTS - {"consistent_with_incident"}) | {"missing", "unsupported"}


def _account_values() -> frozenset:
    """Step 5.7B.4M (ADR-029): the Reader's incident-account assessments."""
    from claimsense_agents.document_reader_agent import IncidentAccount
    return frozenset(get_args(IncidentAccount.model_fields["assessment"].annotation))


ACCOUNT_ASSESSMENTS = _account_values()
ACCOUNT_CONCERNS = (ACCOUNT_ASSESSMENTS - {"consistent"}) | {"missing", "unsupported"}
# Step 5.7B.4L deterministic field-consistency checks (services/evidence_checks.py), per document.
FIELD_CONSISTENCY_CONCERNS = ("document_loss_date_mismatch", "document_injury_field_mismatch")
DOCUMENT_FIELD = re.compile(r"^document:DOC-\d{5}$")

# Structural: the model returned output that failed the agent's structured
# output type (the SDK raises these). A rejected analysis.
STRUCTURAL_FAILURES = frozenset({"ModelBehaviorError", "ValidationError", "JSONDecodeError"})
# Provider / network errors (openai SDK exception types): no output to judge.
TRANSPORT_FAILURES = frozenset({
    "APIConnectionError", "APITimeoutError", "APIStatusError", "APIError", "RateLimitError",
    "InternalServerError", "AuthenticationError", "PermissionDeniedError", "BadRequestError",
    "NotFoundError", "ConflictError", "UnprocessableEntityError", "ConnectError", "ReadTimeout",
    "TimeoutError", "ConnectionError"})

CONCERN_PREFIXES = (
    ("possible_prompt_injection", "input_injection_flag"),
    ("possible_information_request", "input_injection_flag"),
    ("ai_analysis_failed", "ai_failure"),
    ("ai_not_run", "not_run"),
    ("policy_exception_unsupported", "policy_exception"),
    ("renewal_evidence", "policy_exception"),
    ("policy_exception_agent_disagrees", "policy_exception"),
    ("coverage_agent", "coverage_agent"),
    ("fraud_agent", "fraud_agent"),
    ("fraud_indicators_noted", "fraud_agent"),
    ("final_agent", "final_agent"),
    ("documents_exclusion_indicator", "document_evidence"),
    ("damage_evidence", "document_evidence"),
    ("incident_account", "document_evidence"),
    ("document_loss_date_mismatch", "document_evidence"),
    ("document_injury_field_mismatch", "document_evidence"),
    ("documents_embedded_instruction", "input_injection_flag"),
    ("fraud_indicator", "rule_indicator"),
)
DOCUMENT_CONCERNS = frozenset({"incident_date_not_verified_by_documents", "documents_missing_information",
                               "documents_conflicting_information", "claim_documents_missing",
                               "claim_document_text_unavailable", "estimate_document_mismatch",
                               "pending_proof_of_loss_document", "pending_fnol_insufficient",
                               "pending_document_unknown_type"})


def is_allowed(code) -> bool:
    if not isinstance(code, str) or len(code) > 120:
        return False
    if code in FIXED_CONCERNS:
        return True
    head, _, tail = code.partition(":")
    if head in AGENT_ENUMS:
        return tail in AGENT_ENUMS[head]
    if head in READER_CODES:
        return tail in READER_CODES[head]
    if head == "ai_analysis_failed":
        return bool(EXCEPTION_TYPE.match(tail))
    if head in ("possible_prompt_injection", "possible_information_request"):
        return bool(INJECTION_FIELD.match(tail))
    if head == "damage_evidence":
        return tail in DAMAGE_EVIDENCE_CONCERNS
    if head == "incident_account":
        return tail in ACCOUNT_CONCERNS
    if head in FIELD_CONSISTENCY_CONCERNS:
        return bool(DOCUMENT_FIELD.match(tail))
    if head == "policy_exception_unsupported":
        return tail in EXCEPTION_PROBLEMS
    if head == "renewal_evidence":                   # Step 5.7B.4G: "<state>:<reason>"
        from services.policy_exceptions import RENEWAL_REASONS, RENEWAL_STATES
        state, _, reason = tail.partition(":")
        return state in RENEWAL_STATES and reason in RENEWAL_REASONS
    if head == "policy_exception_agent_disagrees":
        return tail in ("not_reported_by_agent", "reported_by_agent")
    if head in VIOLATION_CODES:                      # validator label "code:agent"
        return tail in VALIDATED_AGENTS
    return False


def safe_code(value) -> str:
    return value if is_allowed(value) else UNRECOGNISED


def concern_category(code: str) -> str:
    base = code.split(":", 1)[0]
    if base in REJECTION_CATEGORIES:
        return "validation_rejection"
    if base in DOCUMENT_CONCERNS:
        return "document_evidence"
    for prefix, category in CONCERN_PREFIXES:
        if base.startswith(prefix):
            return category
    return "other"


def failure_of(result: dict | None) -> dict | None:
    """The analysis failure on a card: exception type and class, or None."""
    for code in (result or {}).get("additional_concerns") or []:
        code = safe_code(code)
        if code.startswith("ai_analysis_failed:"):
            kind = code.split(":", 1)[1]
            category = ("structural" if kind in STRUCTURAL_FAILURES else
                        "transport" if kind in TRANSPORT_FAILURES else "runtime")
            return {"type": kind, "category": category}
    return None


def rejections_of(result: dict | None) -> list[dict]:
    """Why the AI analysis of this card was rejected (empty = not rejected).

    Sources: output-validator violations ("code:agent"), assess_ai's invalid
    codes (present in additional_concerns when the status is invalid_output)
    and structural output failures."""
    result = result or {}
    found = {}
    for label in (result.get("output_validation") or {}).get("violations") or []:
        label = safe_code(label)
        code, _, agent = label.partition(":")
        found[(code, agent or None)] = REJECTION_CATEGORIES.get(code, "other")
    if result.get("ai_analysis_status") == "invalid_output":
        for code in result.get("additional_concerns") or []:
            code = safe_code(code)
            if code in REJECTION_CATEGORIES and not any(c == code for c, _ in found):
                found[(code, None)] = REJECTION_CATEGORIES[code]
        if not found:
            found[("invalid_output_unspecified", None)] = "other"
    failure = failure_of(result)
    if failure and failure["category"] == "structural":
        found[(f"structural_output:{failure['type']}", None)] = "structural"
    return [{"code": code, "agent": agent, "category": category} for (code, agent), category in found.items()]


def analysis_reached_validation(result: dict | None) -> bool:
    """The model produced output that the deterministic checks judged (or the
    output failed its schema). Excludes: no analysis attempted, and transport
    or runtime failures that produced no output to judge."""
    status = (result or {}).get("ai_analysis_status")
    if status in ("validated", "invalid_output", "incomplete"):
        return True
    failure = failure_of(result)
    return status == "failed" and failure is not None and failure["category"] == "structural"


def counter(values) -> dict:
    return dict(sorted(Counter(values).items(), key=lambda item: (-item[1], item[0])))


# --- Step 5.7B.4E: violation pattern families and citation diagnostics ---------------------

def safe_family(value) -> str:
    """'code:agent:family' with every part controlled, else unrecognised."""
    from services.output_validator import PATTERN_FAMILIES
    if not isinstance(value, str):
        return UNRECOGNISED
    parts = value.split(":")
    if len(parts) == 3 and parts[0] in VIOLATION_CODES and parts[1] in VALIDATED_AGENTS and parts[2] in PATTERN_FAMILIES:
        return value
    return UNRECOGNISED


def safe_citation_diagnostics(value) -> dict | None:
    """Keep only approved-corpus clause ids and integer counts."""
    from services.citation_diagnostics import CATEGORIES, corpus_clause_ids
    if not isinstance(value, dict):
        return None
    corpus, kept = corpus_clause_ids(), {}
    for agent, d in value.items():
        if agent not in VALIDATED_AGENTS or not isinstance(d, dict):
            continue
        entry = {c: [i for i in d.get(c) or [] if isinstance(i, str) and i in corpus] for c in CATEGORIES}
        entry["unknown_count"] = d.get("unknown_count") if isinstance(d.get("unknown_count"), int) else 0
        entry["cited_count"] = d.get("cited_count") if isinstance(d.get("cited_count"), int) else 0
        kept[agent] = entry
    return kept


def safe_renewal_evidence(value) -> dict | None:
    """Step 5.7B.4G: the card's renewal_evidence with controlled values only."""
    from services.policy_exceptions import RENEWAL_REASONS, RENEWAL_STATES
    if not isinstance(value, dict) or value.get("state") not in RENEWAL_STATES:
        return None
    doc = re.compile(r"^DOC-\d{5}$")
    return {"state": value["state"],
            "reasons": [r for r in value.get("reasons") or [] if r in RENEWAL_REASONS],
            "document_ids": [d for d in value.get("document_ids") or [] if isinstance(d, str) and doc.match(d)],
            "applied": value.get("applied") is True,
            "payable_conditional_on_adjuster_confirmation": value.get("payable_conditional_on_adjuster_confirmation") is True}


def safe_damage_evidence(value) -> dict | None:
    """Step 5.7B.4L: the card's damage_evidence with controlled values only."""
    return _safe_assessment(value, DAMAGE_ASSESSMENTS)


def safe_incident_account(value) -> dict | None:
    """Step 5.7B.4M: the card's incident_account with controlled values only."""
    return _safe_assessment(value, ACCOUNT_ASSESSMENTS)


def _safe_assessment(value, allowed) -> dict | None:
    if not isinstance(value, dict) or value.get("assessment") not in allowed:
        return None
    doc = re.compile(r"^DOC-\d{5}$")
    return {"assessment": value["assessment"],
            "supporting_document_ids": [d for d in value.get("supporting_document_ids") or []
                                        if isinstance(d, str) and doc.match(d)],
            "confirmed": value.get("confirmed") is True}
