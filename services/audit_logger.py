import json
from datetime import datetime, timezone
from pathlib import Path

AUDIT_FILE = Path("logs/claim_audit.jsonl")


def log_claim_decision(result):
    """Record a claim recommendation for audit purposes."""
    AUDIT_FILE.parent.mkdir(parents=True, exist_ok=True)

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "claim_id": result.get("claim_id"),
        "recommendation": result.get("recommendation"),
        "decision_source": result.get("decision_source"),
        "reason": result.get("reason", result.get("summary")),
        "cited_clause_ids": result.get("cited_clause_ids", []),
        "uncertainty": result.get("uncertainty"),
        "human_review_required": result.get("human_review_required", True),
    }

    with AUDIT_FILE.open("a", encoding="utf-8") as file:
        file.write(json.dumps(record) + "\n")

    return record
