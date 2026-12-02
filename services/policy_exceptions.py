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


# --- Step 5.7B.4G (ADR-025, PA-REN-1): deterministic renewal-evidence classification ----------
#
# The SoW gives receipt interpretation to the Coverage Check agent. The agent keeps
# that role (it reads the receipt and may report the exception); this classifier is
# a deterministic refinement that decides the EVIDENCE STATE, so a policy-period
# denial no longer depends on the model alone. The agent's report is corroboration;
# a disagreement is recorded as a controlled concern code.
#
# PA-REN-1 reading rules (conservative; never guesses):
#   ownership    the receipt is in the claim's authorized inventory (trusted MCP
#                metadata) AND its text names the claim's policy id. Naming another
#                policy id (and not this one) is INVALID; naming none, or this one and
#                another, is INCOMPLETE.
#   renewal      the text must say "renewal"; otherwise INCOMPLETE.
#   received     a date counts only in a sentence that says the premium was received
#                or paid, and that is not about a due date, schedule, creation/issue
#                date or a failed / returned / declined payment. Accepted formats:
#                ISO (2024-04-20) and month-name dates (April 20, 2024 / 20 April
#                2024 / Apr 20, 2024). Numeric slash dates are ambiguous and ignored.
#   failure      any failed, declined, returned, reversed or unsuccessful payment
#                wording makes the receipt INCOMPLETE (conflicting evidence).
#   dates        exactly one received date is required (none or several: INCOMPLETE).
#                On or after the loss: INVALID. Before the policy start: INCOMPLETE.
#                Before the loss: EVIDENCED.
#   several      all receipts EVIDENCED -> EVIDENCED; all INVALID -> INVALID;
#                otherwise (mixed or incomplete) -> INCOMPLETE.

EVIDENCED, INCOMPLETE, INVALID, NONE = "evidenced", "incomplete", "invalid", "none"
RENEWAL_STATES = frozenset({EVIDENCED, INCOMPLETE, INVALID, NONE})
RENEWAL_REASONS = frozenset({
    "received_before_loss", "receipt_text_unavailable", "renewal_wording_missing", "policy_not_identified",
    "receipt_for_another_policy", "payment_failure_reported", "received_date_missing",
    "received_dates_conflict", "received_on_or_after_loss", "received_before_policy_start",
    "receipts_conflict", "no_premium_receipt", "policy_ownership_conflict"})

_POLICY_ID = re.compile(r"\bPOL-[A-Z]{3}-\d{5}\b")
_MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
     "November", "December"], 1)}
_MONTHS.update({name[:3]: number for name, number in list(_MONTHS.items())})
_MONTH = r"(January|February|March|April|May|June|July|August|September|October|November|December|" \
         r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?"
_DATE_FORMS = (
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), lambda m: (m[1], m[2], m[3])),
    (re.compile(rf"\b{_MONTH}\s+(\d{{1,2}}),?\s+(\d{{4}})\b", re.I), lambda m: (m[3], m[1], m[2])),
    (re.compile(rf"\b(\d{{1,2}})\s+{_MONTH}\s+(\d{{4}})\b", re.I), lambda m: (m[3], m[2], m[1])),
)
_RECEIVED = re.compile(r"\b(?:received|paid)\b", re.I)
_NOT_A_RECEIPT_DATE = re.compile(r"\b(?:due|scheduled|schedule|will\s+be|to\s+be|expected|created|issued|"
                                 r"generated|printed|statement\s+date|invoice\s+date|pending)\b", re.I)
_PAYMENT_FAILURE = re.compile(r"\b(?:failed|declined|returned|reversed|bounced|unsuccessful|rejected|"
                              r"insufficient\s+funds|charge-?back|not\s+received|was\s+not\s+paid)\b", re.I)


@dataclass(frozen=True)
class RenewalEvidence:
    state: str                              # evidenced | incomplete | invalid | none
    reasons: tuple[str, ...] = ()           # controlled codes (RENEWAL_REASONS)
    document_ids: tuple[str, ...] = ()      # the receipts considered (authorized inventory ids)

    def summary(self) -> dict:
        return {"state": self.state, "reasons": list(self.reasons), "document_ids": list(self.document_ids)}


def _parse_dates(sentence: str) -> set[date]:
    found = set()
    for pattern, parts in _DATE_FORMS:
        for match in pattern.finditer(sentence):
            year, month, day = parts(match)
            month = int(month) if str(month).isdigit() else _MONTHS.get(str(month).lower().rstrip(".")[:3])
            try:
                found.add(date(int(year), int(month), int(day)))
            except (TypeError, ValueError):
                pass
    return found


def _received_dates(text: str) -> set[date]:
    dates = set()
    for sentence in re.split(r"(?<=[.;!?\n])\s+", text):
        if _RECEIVED.search(sentence) and not _NOT_A_RECEIPT_DATE.search(sentence):
            dates |= _parse_dates(sentence)
    return dates


def _classify_receipt(text: str | None, policy_id: str, incident: date, start: date | None) -> tuple[str, str]:
    if not text or not text.strip():
        return INCOMPLETE, "receipt_text_unavailable"
    named = set(_POLICY_ID.findall(text))
    if named and policy_id not in named:
        return INVALID, "receipt_for_another_policy"
    if policy_id not in named:
        return INCOMPLETE, "policy_not_identified"
    if named - {policy_id}:
        return INCOMPLETE, "policy_ownership_conflict"
    if "renewal" not in text.lower():
        return INCOMPLETE, "renewal_wording_missing"
    if _PAYMENT_FAILURE.search(text):
        return INCOMPLETE, "payment_failure_reported"
    dates = _received_dates(text)
    if not dates:
        return INCOMPLETE, "received_date_missing"
    if len(dates) > 1:
        return INCOMPLETE, "received_dates_conflict"
    received = next(iter(dates))
    if received >= incident:
        return INVALID, "received_on_or_after_loss"
    if start is not None and received < start:
        return INCOMPLETE, "received_before_policy_start"
    return EVIDENCED, "received_before_loss"


def classify_renewal_evidence(claim: dict, policy: dict, documents: list[dict]) -> RenewalEvidence:
    """The CLS-PER-006 renewal-premium evidence state of one claim (PA-REN-1).
    documents: MCP documents (content is None unless OCR Completed)."""
    spec = DOCUMENTED_EXCEPTIONS[RENEWAL_PREMIUM]
    claim_id = claim.get("claim_id")
    receipts = [d for d in claim.get("documents") or []
                if d.get("document_type") == spec["document_type"] and d.get("claim_id", claim_id) == claim_id]
    if not receipts:
        return RenewalEvidence(NONE, ("no_premium_receipt",))
    incident, start = _iso(claim.get("incident_date")), _iso(policy.get("policy_start"))
    policy_id = str(policy.get("policy_id") or claim.get("policy_id") or "")
    texts = {d.get("document_id"): d.get("content") for d in documents}
    results = []
    for record in receipts:
        text = texts.get(record.get("document_id")) if record.get("ocr_status") == "Completed" else None
        results.append(_classify_receipt(text, policy_id, incident, start) if incident else
                       (INCOMPLETE, "received_date_missing"))
    ids = tuple(r.get("document_id") for r in receipts)
    states = {state for state, _ in results}
    reasons = tuple(dict.fromkeys(reason for _, reason in results))
    if states == {EVIDENCED}:
        return RenewalEvidence(EVIDENCED, reasons, ids)
    if states == {INVALID}:
        return RenewalEvidence(INVALID, reasons, ids)
    if EVIDENCED in states and INVALID in states:
        reasons = ("receipts_conflict",) + reasons
    return RenewalEvidence(INCOMPLETE, reasons, ids)


# Public date helpers (Step 5.7B.4I: reused by services/evidence_checks.py).
def parse_dates(text: str) -> set[date]:
    """Unambiguous dates in text: ISO and month-name forms (PA-REN-1 formats)."""
    return _parse_dates(text or "")


def mentions_date(text: str, day: date) -> bool:
    return _mentions_date(text or "", day)
