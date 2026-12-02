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
3. Structured field consistency (Step 5.7B.4L, ADR-028): a LABELLED loss-date
   field ("Date of loss", "Date of incident", "Loss date", ... with its value
   on the same or the next line) that states a different date from the
   recorded incident date, and a LABELLED injuries field ("Any injuries?",
   "Injuries reported", ...) whose yes/no value disagrees with the record.
   Only labelled fields are read: report, inspection, photo, receipt and
   document-creation dates are never treated as the date of loss, and
   narrative wording is left to the agents (no keyword screening).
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


# --- Step 5.7B.4L (ADR-028): structure-anchored field consistency ----------------------
#
# A label is accepted only when it is the WHOLE field name: "Date of incident report"
# or "Loss date estimate" are not loss-date labels. The value is the first date after
# the label (same line or next line), read up to a parenthesis or semicolon, so
# "Date of loss: 2024-02-10 (reported 2024-02-14)" states 2024-02-10.
_LABEL_END = r"[ \t]*(?:[:\-\u2013][ \t]*|\b(?:is|was)[ \t]+)?(?:\n[ \t]*)?"
# The value must START with a date (a digit or a month name), so "Date of incident report:
# 2024-02-20" or "Loss date estimate ..." are not read as loss-date fields.
_DATE_START = r"(?=\d|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d)"
_LOSS_DATE_LABEL = re.compile(
    r"\b(?:date[ \t]+of[ \t]+(?:the[ \t]+)?(?:loss|incident|accident|collision)|"
    r"(?:loss|incident|accident|collision)[ \t]+date)" + _LABEL_END + _DATE_START + r"([^\n]{0,48})",
    re.IGNORECASE)
# A loss date stated in a sentence, bound to the loss itself: "for the loss on 2024-02-14",
# "the incident occurred on 2023-12-31". Used ONLY for PE-FNOL alternative evidence.
_LOSS_DATE_PHRASE = re.compile(
    r"\b(?:(?:loss|incident|accident|collision)[ \t]+(?:of|on|dated)|(?:occurred|happened|took[ \t]+place)[ \t]+on)"
    r"[ \t]+" + _DATE_START + r"([^\n;]{0,32})", re.IGNORECASE)
_INJURY_LABEL = re.compile(
    r"\b(?:any[ \t]+injuries\??|injuries[ \t]+reported(?:[ \t]+at[ \t]+(?:the[ \t]+)?scene)?|"
    r"injuries\??|injured\??)" + _LABEL_END + r"([A-Za-z]+)", re.IGNORECASE)
_YES_NO = {"yes": "yes", "y": "yes", "no": "no", "n": "no", "none": "no"}
LOSS_DATE_MISMATCH = "document_loss_date_mismatch"
INJURY_FIELD_MISMATCH = "document_injury_field_mismatch"


def _first_date(value: str):
    from services.policy_exceptions import parse_dates
    head = re.split(r"[(;]", value or "", maxsplit=1)[0]
    found = parse_dates(head)
    if len(found) != 1:                       # no date, or two dates in one value: ambiguous
        return None
    return found.pop()


def labelled_loss_dates(text: str) -> set:
    """Dates stated in labelled loss-date FIELDS of one document."""
    return {d for m in _LOSS_DATE_LABEL.finditer(text or "") if (d := _first_date(m.group(1))) is not None}


def stated_loss_dates(text: str) -> set:
    """Labelled loss-date fields plus dates bound to the loss in a sentence."""
    phrased = {d for m in _LOSS_DATE_PHRASE.finditer(text or "") if (d := _first_date(m.group(1))) is not None}
    return labelled_loss_dates(text) | phrased


def labelled_injury_values(text: str) -> set:
    """yes/no values of labelled injury FIELDS ("Any injuries?\nNo", "Injuries reported: Yes")."""
    return {_YES_NO[m.group(1).lower()] for m in _INJURY_LABEL.finditer(text or "")
            if m.group(1).lower() in _YES_NO}


def field_consistency_flags(claim: dict, documents: list[dict]) -> tuple[str, ...]:
    """Concern per readable document whose labelled fields contradict the record."""
    recorded_date = _iso_date(claim.get("incident_date"))
    recorded_injury = _YES_NO.get(str(claim.get("injuries_reported") or "").strip().lower())
    flags = []
    for doc in documents:
        text = doc.get("content")
        if not isinstance(text, str):
            continue
        field = f"document:{doc.get('document_id')}"
        if recorded_date is not None and labelled_loss_dates(text) - {recorded_date}:
            flags.append(f"{LOSS_DATE_MISMATCH}:{field}")
        if recorded_injury is not None and labelled_injury_values(text) - {recorded_injury}:
            flags.append(f"{INJURY_FIELD_MISMATCH}:{field}")
    return tuple(dict.fromkeys(flags))


def prior_claims_flags(claim: dict) -> tuple[str, ...]:
    try:
        count = int(str(claim.get("prior_claims_12mo")).strip())
    except (TypeError, ValueError):
        return ()
    return (MULTIPLE_PRIOR_CLAIMS,) if count >= PRIOR_CLAIMS_REVIEW_THRESHOLD else ()


# --- Step 5.7B.4I (ADR-026, PA-DOC-1): pending-document policy ------------------------
#
# Only documents that EXIST in the claim's authorized inventory and are not
# OCR-Completed are considered; an absent document never raises a concern here
# (no new requirement that a claim must have a police report or witness
# statement). Pending documents stay listed on the card (pending_documents).
#   REPAIR_ESTIMATE  unchanged: DEC-009 gate 5 (instructor documentation rule)
#   POLICE_REPORT, WITNESS_STATEMENT  blocking proof-of-loss concern (project
#                    assumption PA-DOC-1, not an explicit instructor requirement)
#   FNOL_FORM        blocking unless readable alternative evidence satisfies
#                    PE-FNOL: a readable repair estimate, at least one readable
#                    non-FNOL document of this claim stating the recorded date of
#                    loss, and no readable document stating a different loss date
#   DAMAGE_PHOTOS, RENTAL_RECEIPT  not blocking (supplementary)
#   MEDICAL_REPORT   unchanged: gates 4 and 5 (injury and documentation rules)
#   PREMIUM_RECEIPT  unchanged: renewal-evidence classification (ADR-025)
#   anything else    conservative blocking concern
PROOF_OF_LOSS = {"POLICE_REPORT": "police_report", "WITNESS_STATEMENT": "witness_statement"}
SUPPLEMENTARY = frozenset({"DAMAGE_PHOTOS", "RENTAL_RECEIPT"})
HANDLED_ELSEWHERE = frozenset({"REPAIR_ESTIMATE", "MEDICAL_REPORT", "PREMIUM_RECEIPT"})
PENDING_FNOL_REASONS = ("no_readable_repair_estimate", "loss_date_not_confirmed", "conflicting_loss_dates")
PENDING_UNKNOWN = "pending_document_unknown_type"


def _iso_date(value):
    from datetime import date
    try:
        return date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None


def _fnol_alternative_problems(claim: dict, texts: dict, inventory: list[dict]) -> list[str]:
    from services.policy_exceptions import mentions_date
    incident = _iso_date(claim.get("incident_date"))
    readable = [(r, texts.get(r.get("document_id"))) for r in inventory
                if r.get("document_type") != "FNOL_FORM" and r.get("ocr_status") == "Completed"
                and isinstance(texts.get(r.get("document_id")), str) and texts[r.get("document_id")].strip()]
    problems = []
    if not any(r.get("document_type") == "REPAIR_ESTIMATE" for r, _ in readable):
        problems.append("no_readable_repair_estimate")
    if incident is None or not any(mentions_date(text, incident) for _, text in readable):
        problems.append("loss_date_not_confirmed")
    # Step 5.7B.4L (ADR-028): only dates stated AS the loss date (labelled fields or a
    # date bound to the loss in a sentence). The former rule took every date in any
    # sentence mentioning the loss, so PDF header blocks (report, visit, photo and
    # receipt dates) counted as conflicting loss dates.
    stated = {d for _, text in readable for d in stated_loss_dates(text)}
    if incident is not None and stated - {incident}:
        problems.append("conflicting_loss_dates")
    return problems


def pending_document_flags(claim: dict, documents: list[dict]) -> tuple[str, ...]:
    claim_id = claim.get("claim_id")
    inventory = [d for d in claim.get("documents") or [] if d.get("claim_id", claim_id) == claim_id]
    texts = {d.get("document_id"): d.get("content") for d in documents}
    flags = []
    for record in inventory:
        if record.get("ocr_status") == "Completed":
            continue
        kind = record.get("document_type")
        if kind in PROOF_OF_LOSS:
            flags.append(f"pending_proof_of_loss_document:{PROOF_OF_LOSS[kind]}")
        elif kind == "FNOL_FORM":
            flags += [f"pending_fnol_insufficient:{p}" for p in _fnol_alternative_problems(claim, texts, inventory)]
        elif kind in SUPPLEMENTARY or kind in HANDLED_ELSEWHERE:
            continue
        else:
            flags.append(PENDING_UNKNOWN)
    return tuple(dict.fromkeys(flags))


def pending_blocks_approval(document_type) -> bool | None:
    """For the card: does a pending document of this type block an approval by
    itself? None when another rule decides (estimate, medical report, receipt)
    or when it depends on the other evidence (FNOL)."""
    if document_type in PROOF_OF_LOSS:
        return True
    if document_type in SUPPLEMENTARY:
        return False
    if document_type in HANDLED_ELSEWHERE or document_type == "FNOL_FORM":
        return None
    return True


def evidence_flags(claim: dict, documents: list[dict]) -> tuple[str, ...]:
    """All deterministic evidence concerns for one claim (codes only)."""
    return (estimate_flags(claim, documents) + prior_claims_flags(claim) + pending_document_flags(claim, documents)
            + field_consistency_flags(claim, documents))
