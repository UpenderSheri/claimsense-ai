"""Deterministic evidence checks (Step 5.7B.4B, ADR-023).

Each check returns CONCERN CODES. A concern blocks an automatic approval
recommendation under DA-1 (services/recommendation_policy.combine) and sends
the claim to human review. A concern never denies, never routes to a
specialist and never changes a figure: DEC-009 gate precedence and the
authoritative financial calculation are unchanged.

1. Repair estimate: the CMS repair estimate must equal the IDENTIFIABLE TOTAL
   of each completed, readable repair-estimate document. A total is the
   amount directly after an explicit total label ("GRAND TOTAL", "Estimate
   total", "Total estimate", "Total repair cost" ...). Subtotals, tax, parts,
   labour and deductible lines are never totals. When a document has no
   total label, or its total labels disagree, it is ambiguous and is not
   compared (no guess, no concern).
2. Prior claims: prior_claims_12mo >= 2 is a manual-review indicator
   (CLS-FRD-007 lists "multiple prior claims within twelve months";
   project assumption PA-FRI-2). It is not proof of fraud and never routes
   to SIU (mandatory SIU routing stays with the fraud score, DEC-009 gate 1).
"""

import re
from decimal import Decimal, InvalidOperation

from services.output_validator import amounts_in

ESTIMATE_MISMATCH = "estimate_document_mismatch"
MULTIPLE_PRIOR_CLAIMS = "fraud_indicator:multiple_prior_claims"
PRIOR_CLAIMS_REVIEW_THRESHOLD = 2          # PA-FRI-2: "multiple" prior claims within twelve months
CENT = Decimal("0.01")

# Explicit total labels; "subtotal" and labelled tax/parts/labour/deductible totals are excluded.
_TOTAL_LABEL = re.compile(
    r"(?<![\w-])(?:grand\s+total|estimate\s+total|total\s+estimate|total\s+repair\s+(?:estimate|cost|amount)"
    r"|total\s+(?:amount\s+)?due|total\s+amount|total\s+cost|total)"
    r"(?!\s*(?:tax|parts|labou?r|paint|deductible|loss|hours?|h\b|of\s+\d))\b",
    re.IGNORECASE)
_NOT_A_TOTAL = re.compile(r"\b(?:sub-?total|tax|deductible|parts|labou?r|paint)\b", re.IGNORECASE)


def identifiable_total(text: str) -> Decimal | None:
    """The single total of an estimate document, or None when there is none
    or the document is ambiguous (labels with different amounts)."""
    found = set()
    for match in _TOTAL_LABEL.finditer(text or ""):
        line_start = text.rfind("\n", 0, match.start()) + 1
        if _NOT_A_TOTAL.search(text[line_start:match.start()]):    # e.g. "Parts total", "Subtotal"
            continue
        after = text[match.end():]
        lines = after.split("\n", 2)
        window = lines[0] if amounts_in(lines[0]) else (lines[1] if len(lines) > 1 else "")
        amounts = amounts_in(window)
        if amounts:
            found.add(amounts[0])
    return found.pop() if len(found) == 1 else None


def _money(value) -> Decimal | None:
    try:
        return Decimal(str(value).replace(",", "").replace("$", "").strip()).quantize(CENT)
    except (InvalidOperation, ValueError):
        return None


def estimate_flags(claim: dict, documents: list[dict]) -> tuple[str, ...]:
    cms = _money(claim.get("repair_estimate_usd"))
    if cms is None:
        return ()
    for doc in documents:
        if doc.get("document_type") != "REPAIR_ESTIMATE" or not isinstance(doc.get("content"), str):
            continue                     # pending or unreadable: CLS-DOC-009 handles it elsewhere
        total = identifiable_total(doc["content"])
        if total is not None and total.quantize(CENT) != cms:
            return (ESTIMATE_MISMATCH,)
    return ()


def prior_claims_flags(claim: dict) -> tuple[str, ...]:
    try:
        count = int(str(claim.get("prior_claims_12mo")).strip())
    except (TypeError, ValueError):
        return ()
    return (MULTIPLE_PRIOR_CLAIMS,) if count >= PRIOR_CLAIMS_REVIEW_THRESHOLD else ()


def evidence_flags(claim: dict, documents: list[dict]) -> tuple[str, ...]:
    """All deterministic evidence concerns for one claim (codes only)."""
    return estimate_flags(claim, documents) + prior_claims_flags(claim)
