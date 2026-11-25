"""Milestone 3 decision log (logs/claim_audit.jsonl), structured metadata only.

Step 5.3D: the log never stores free text. Model output (summary, reasoning,
fraud_siu), document content, prompts and tokens are not written; neither are
the human-readable rule details. Every string field must look like a code
(letters, digits and _ : . - only, at most 80 characters) or it is dropped,
so free text cannot slip in through a code field.
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path

AUDIT_FILE = Path("logs/claim_audit.jsonl")

_CODE = re.compile(r"^[A-Za-z0-9_:.\-]{1,80}$")


def _code(value):
    """Return value if it is a short code-like string, else None."""
    return value if isinstance(value, str) and _CODE.fullmatch(value) else None


def _codes(values) -> list[str]:
    return [v for v in (values or []) if _code(v)]


def log_claim_decision(result):
    """Record a claim recommendation for audit purposes (codes and ids only)."""
    AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)

    rules = result.get("business_rules") or {}
    rule_reason_codes = _codes(r.get("code") for r in rules.get("reasons") or [] if isinstance(r, dict))
    validation = result.get("output_validation") or {}
    exception = result.get("policy_exception") or {}
    model = result.get("model_config") or {}

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "claim_id": _code(result.get("claim_id")),
        "recommendation": _code(result.get("recommendation")),
        "decision": _code(result.get("decision")),
        "specialist_route": _code(result.get("specialist_route")),
        "engine": _code(result.get("engine")),
        "gate_fired": _code(result.get("gate_fired")),
        "decision_source": _code(result.get("decision_source")),
        # Formerly free text (rule details, or the model summary as a fallback).
        # Now the deterministic rule reason codes only.
        "reason": ";".join(rule_reason_codes) or None,
        "rule_reason_codes": rule_reason_codes,
        "cited_clause_ids": _codes(result.get("cited_clause_ids")),
        "rule_source_clauses": _codes(result.get("rule_source_clauses")),
        "additional_concerns": _codes(result.get("additional_concerns")),
        "ai_analysis_status": _code(result.get("ai_analysis_status")),
        "output_validation_status": _code(validation.get("status")),
        "output_violations": _codes(validation.get("violations")),
        "policy_exception_supported": exception.get("supported") if isinstance(exception.get("supported"), bool) else None,
        "requires_senior_confirmation": result.get("requires_senior_confirmation") is True,
        "ruleset_version": _code(rules.get("ruleset_version")),
        "model_config_version": _code(model.get("config_version")),
        "agent_model": _code(model.get("agent_model")),
        "uncertainty": result.get("uncertainty") if isinstance(result.get("uncertainty"), bool) else None,
        "human_review_required": result.get("human_review_required", True) is not False,
    }

    with AUDIT_FILE.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record) + "\n")

    return record
