"""Evidence-based policy exceptions (Milestone 5, Step 5.3C).

Only DOCUMENTED exceptions are supported. There is exactly one:

  CLS-PER-006 "Policy period and lapse": "A loss occurring after the
  expiration date is not covered even if a renewal was offered, unless the
  renewal premium was received before the loss."
  SoW: eval case W1-F05 (label flag_review; "the dates say the policy lapsed,
  and only reading the renewal-premium receipt shows it may not have");
  contract §2 adds document_type PREMIUM_RECEIPT for it.

The Coverage agent may REPORT the exception (CoverageOutput.policy_exception);
this module decides deterministically whether the report is supported. A
supported exception only lets the remaining DEC-009 gates run and sends the
claim to human review (or a mandatory route); it never produces an approval.
No claim-specific logic and no undocumented exception is accepted.
"""

import re
from dataclasses import dataclass
from datetime import date

RENEWAL_PREMIUM = "RENEWAL_PREMIUM_RECEIVED_BEFORE_LOSS"

DOCUMENTED_EXCEPTIONS = {
    RENEWAL_PREMIUM: {
        "clause_id": "CLS-PER-006",
        "rule_reason": "outside_policy_period",   # the only denial it can affect
        "document_type": "PREMIUM_RECEIPT",
        "clause_phrase": "renewal premium",        # the retrieved text must document it
    },
}


@dataclass(frozen=True)
class ExceptionAssessment:
    exception_type: str | None
    supported: bool
    problems: tuple[str, ...] = ()
    clause_id: str | None = None
    document_id: str | None = None

    def summary(self) -> dict:
        return {"exception_type": self.exception_type, "supported": self.supported,
                "problems": list(self.problems), "clause_id": self.clause_id,
                "document_id": self.document_id}


def _iso(value) -> date | None:
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        return None


def date_spellings(day: date) -> set[str]:
    """Common ways a document may print a date (case-insensitive match)."""
    return {
        day.isoformat(),
        f"{day.month:02d}/{day.day:02d}/{day.year}",
        f"{day.month}/{day.day}/{day.year}",
        f"{day:%B} {day.day}, {day.year}",
        f"{day:%B} {day.day:02d}, {day.year}",
        f"{day:%b} {day.day}, {day.year}",
        f"{day.day} {day:%B} {day.year}",
    }


def _mentions_date(text: str, day: date) -> bool:
    lowered = re.sub(r"\s+", " ", text).lower()
    return any(spelling.lower() in lowered for spelling in date_spellings(day))


def required_document_available(rule_result, claim: dict, documents: list[dict]) -> bool:
    """True when a documented exception could apply AND its required evidence
    document is in the authorized inventory with readable text. Used to decide
    whether running the Coverage agent on a denial is worthwhile."""
    reasons = {r.code for r in rule_result.reasons}
    texts = {d.get("document_id"): d.get("content") for d in documents}
    inventory = claim.get("documents") or []
    for spec in DOCUMENTED_EXCEPTIONS.values():
        if spec["rule_reason"] not in reasons:
            continue
        for record in inventory:
            if (record.get("document_type") == spec["document_type"]
                    and record.get("ocr_status") == "Completed"
                    and texts.get(record.get("document_id"))):
                return True
    return False


def assess_exception(claimed, *, rule_result, claim: dict, policy: dict, documents: list[dict],
                     retrieved: list[dict], output_valid: bool) -> ExceptionAssessment | None:
    """Validate the Coverage agent's exception claim. None when none was claimed.

    claimed:   CoverageOutput.policy_exception (or None)
    documents: MCP documents (content is None unless OCR Completed)
    retrieved: the clauses RAG returned in this run ({clause_id, text, ...})
    output_valid: the Coverage output passed citation and output validation
    """
    if claimed is None:
        return None
    problems = []
    spec = DOCUMENTED_EXCEPTIONS.get(claimed.exception_type)
    if spec is None:
        return ExceptionAssessment(claimed.exception_type, False, ("undocumented_exception",))

    if not output_valid:
        problems.append("coverage_output_not_validated")

    # 1. The exception must address the denial the rules actually produced.
    if spec["rule_reason"] not in {r.code for r in rule_result.reasons}:
        problems.append("exception_not_applicable_to_rule_outcome")
    incident, end = _iso(claim.get("incident_date")), _iso(policy.get("policy_end"))
    if incident is None or end is None or not incident > end:
        problems.append("loss_not_after_expiration_date")

    # 2. A valid, actually retrieved clause that documents the exception.
    retrieved_by_id = {c.get("clause_id"): c for c in retrieved}
    if claimed.clause_id != spec["clause_id"]:
        problems.append("clause_does_not_document_exception")
    elif claimed.clause_id not in retrieved_by_id:
        problems.append("clause_not_retrieved")
    elif spec["clause_phrase"] not in str(retrieved_by_id[claimed.clause_id].get("text", "")).lower():
        problems.append("retrieved_clause_text_lacks_exception")

    # 3. A document of the authorized claim, of the required type, with text.
    inventory = {d.get("document_id"): d for d in claim.get("documents") or []
                 if d.get("claim_id", claim.get("claim_id")) == claim.get("claim_id")}
    record = inventory.get(claimed.document_id)
    text = next((d.get("content") for d in documents if d.get("document_id") == claimed.document_id), None)
    if record is None:
        problems.append("document_not_in_claim_inventory")
    else:
        if record.get("document_type") != spec["document_type"]:
            problems.append("document_type_not_evidence_for_exception")
        if record.get("ocr_status") != "Completed" or not text:
            problems.append("document_text_unavailable")

    # 4. Evidence consistent with the exception: premium received before the
    #    loss, and that date is actually printed in the cited document.
    received = _iso(claimed.premium_received_date)
    if received is None:
        problems.append("premium_received_date_invalid")
    else:
        if incident is not None and not received < incident:
            problems.append("premium_not_received_before_loss")
        if text and not _mentions_date(text, received):
            problems.append("premium_date_not_in_document")

    return ExceptionAssessment(claimed.exception_type, not problems, tuple(problems),
                               claimed.clause_id, claimed.document_id)
