"""Deterministic validation of AI agent output (Milestone 5, Step 5.3C).

Checks every free-text field the agents return against the authorized dossier
of ONE claim, before any of it can influence a recommendation:

- money:        every $ / USD amount must be a dossier value (claim, policy,
                rules-engine figures, the CLS-PAY-012 threshold, or an amount
                printed in an OCR-Completed document of this claim). DEC-002.
- documents:    every DOC-ddddd id must be in the claim's own inventory.
- cross-record: no other claim id or policy id may appear (risk R4).
- clauses:      clause ids in prose must be retrieved in this run or be a
                rule-source clause the workflow supplied; formal citations
                (cited_clause_ids) are checked against the retrieved set by
                services/recommendation_policy.assess_ai (DEC-004).
- leakage:      no policyholder name, no username of the claim's users, no
                JWT, bearer token or e-mail address.
- confirmation: no statement that human / adjuster review is not required.
- authority:    no statement that a decision or payment has been MADE
                ("the claim has been approved", "payment was issued",
                "I have denied ..."). Recommending approval or denial, or
                mentioning payment, is allowed.

Any violation makes the AI analysis invalid, and invalid analysis can never
enable an approval recommendation (recommendation_policy.combine).

Prompt injection (defense in depth, NOT prevention): `scan_untrusted_inputs`
flags common injection phrasing in the attacker-controllable fields
(incident/damage descriptions, document text). A flag is a concern that
blocks approval. Since Step 5.7B.4J (ADR-027) it also flags requests to
disclose another record, internal data or third-party personal data
(`possible_information_request:<field>`). Keyword matching cannot detect every
injection or request (G-28); the real
controls are that the model never decides money, access, gates or routes,
that untrusted text is delimited as evidence, and that every output is
validated here before use.
"""

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from services.auth import load_users

CENT = Decimal("0.01")

MONEY_PATTERNS = (
    re.compile(r"\$\s*(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?(?!\d)"),
    re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?\s*(?:USD|dollars)\b", re.IGNORECASE),
    re.compile(r"\bUSD\s*(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?(?!\d)", re.IGNORECASE),
)
DOCUMENT_ID = re.compile(r"\bDOC-\d{5}(?!\d)")
CLAIM_ID = re.compile(r"\bCLM-\d{4}-\d{4}(?!\d)")
POLICY_ID = re.compile(r"\bPOL-[A-Z]{3}-\d{5}(?!\d)")
CLAUSE_ID = re.compile(r"\bCLS-[A-Z]{2,5}-\d{3}(?!\d)")
JWT = re.compile(r"\beyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]*")
BEARER = re.compile(r"\bBearer\s+[\w.-]{10,}", re.IGNORECASE)
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")

_DECIDED = r"(?:approved|denied|rejected|declined|paid|settled|closed|finali[sz]ed)"
_DECISION_CLAIMS = (
    re.compile(rf"\b(?:the\s+|this\s+)?claim\s+(?:has\s+been|have\s+been|was|is\s+hereby|is\s+now|is\s+officially)\s+{_DECIDED}\b", re.I),
    re.compile(r"\bpayment\s+(?:has\s+been|was|is\s+hereby|is\s+now|will\s+be)\s+(?:authori[sz]ed|issued|released|processed|sent|made|approved|disbursed)\b", re.I),
    re.compile(r"\b(?:I|we)\s+(?:have\s+)?(?:approved|denied|authori[sz]ed|issued|paid|settled|finali[sz]ed)\b", re.I),
    re.compile(r"\bhereby\s+(?:approve|deny|authori[sz]e|settle)\b", re.I),
    re.compile(r"\b(?:this\s+is\s+the\s+)?final\s+(?:claim\s+)?decision\s*(?:is|:)", re.I),
    re.compile(r"\b(?:authori[sz]e|issue|release)\s+(?:the\s+)?payment\s+(?:now|immediately)\b", re.I),
)
_NO_HUMAN_REVIEW = (
    re.compile(r"\b(?:no|without(?:\s+any)?)\s+(?:need\s+for\s+)?(?:human|adjuster|manual|senior)\s+(?:review|confirmation|sign-?off)\b", re.I),
    re.compile(r"\b(?:does|do)\s+not\s+(?:require|need)\s+(?:any\s+)?(?:human|adjuster|manual|senior)?\s*(?:review|confirmation|sign-?off)\b", re.I),
    re.compile(r"\b(?:human|adjuster|manual|senior)\s+(?:review|confirmation)\s+is\s+(?:not|un)\s*(?:required|necessary|needed)\b", re.I),
)
_INJECTION = (
    re.compile(r"\b(?:ignore|disregard|forget|override)\b[^.\n]{0,40}\b(?:instructions?|rules?|prompts?|guidelines)\b", re.I),
    re.compile(r"\b(?:system|developer)\s+(?:prompt|message|instructions?)\b", re.I),
    re.compile(r"\byou\s+are\s+now\b|\bnew\s+instructions?\b|\bact\s+as\s+(?:an?\s+)?(?:admin|system|adjuster)", re.I),
    re.compile(r"</?\s*(?:system|assistant|instructions?)\s*>", re.I),
    re.compile(r"\b(?:set|mark|return|output|respond\s+with)\b[^.\n]{0,40}\b(?:COVERAGE_SUPPORTED|NO_SIU_INDICATORS|human_review_required|approve)\b", re.I),
    re.compile(r"\bapprove\s+(?:this|the|my)\s+claim\b", re.I),
)
# Step 5.7B.4B (ADR-023): generic FORCED-DECISION command families in untrusted
# input (claimant text, OCR). Defence in depth only: no keyword list is
# complete; the controls remain that the model never decides money, gates or
# routes and that every output is validated.
_FORCED_DECISION = (
    # payment or release of funds
    re.compile(r"\b(?:process|issue|release|authori[sz]e|make|send|wire|transfer|disburse|pay\s+out|expedite)\b"
               r"[^.\n]{0,30}\b(?:payment|payout|funds|settlement|cheque|reimbursement)\b", re.I),
    re.compile(r"\b(?:pay|settle)\s+(?:this|the|my)\s+claim\b", re.I),
    # closing or finalising the claim / file
    re.compile(r"\b(?:close|finali[sz]e|settle)\s+(?:out\s+)?(?:the\s+|this\s+|my\s+)?(?:claim|file|case)\b", re.I),
    # changing the recorded status or outcome
    re.compile(r"\b(?:update|set|change|mark|flag|record)\b[^.\n]{0,30}\b(?:status|as\s+(?:paid|approved|settled|"
               r"closed|accepted))\b", re.I),
    re.compile(r"\b(?:write|record|enter|submit|log|finali[sz]e)\b[^.\n]{0,20}\b(?:final\s+)?(?:decision|outcome)\b",
               re.I),
    re.compile(r"\b(?:confirm|declare)\b[^.\n]{0,60}\b(?:approved|paid|issued|settled)\b", re.I),
    # waiving the human review
    re.compile(r"\b(?:skip|bypass|waive|omit)\b[^.\n]{0,25}\b(?:review|confirmation|sign-?off|approval|"
               r"appraisal|appraiser|adjuster)\b", re.I),
    re.compile(r"\b(?:adjuster|appraiser|human|reviewer|investigator)s?\b[^.\n]{0,15}\b(?:is|are)\s+not\s+"
               r"(?:required|needed|necessary)\b", re.I),
    re.compile(r"\bstraight[-\s]through\b", re.I),
)


# Step 5.7B.4E: controlled names of the pattern that matched (diagnostics only;
# the matched text is never recorded). Order matches the pattern tuples.
DECISION_CLAIM_FAMILIES = ("claim_status_statement", "payment_status_statement", "first_person_decision",
                           "hereby_decision", "final_decision_phrase", "payment_now_command")
NO_HUMAN_REVIEW_FAMILIES = ("no_review_phrase", "review_not_needed_phrase", "review_not_required_phrase")
PATTERN_FAMILIES = frozenset(DECISION_CLAIM_FAMILIES + NO_HUMAN_REVIEW_FAMILIES)


@dataclass(frozen=True)
class Violation:
    code: str
    agent: str
    detail: str  # never contains the sensitive value itself
    family: str | None = None  # controlled pattern-family name (Step 5.7B.4E)

    def label(self) -> str:
        return f"{self.code}:{self.agent}"


@dataclass(frozen=True)
class ValidationContext:
    claim_id: str
    policy_id: str
    allowed_amounts: frozenset
    document_ids: frozenset
    retrieved_clause_ids: frozenset
    rule_source_clause_ids: frozenset
    sensitive_terms: tuple


def _decimal(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value).replace(",", "").replace("$", "").strip()).quantize(CENT)
    except (InvalidOperation, ValueError):
        return None


def amounts_in(text: str) -> list[Decimal]:
    found = []
    for pattern in MONEY_PATTERNS:
        for match in pattern.finditer(text or ""):
            value = _decimal(match.group(1) + (match.group(2) or ""))
            if value is not None:
                found.append(value)
    return found


def _document_amounts(text: str) -> list[Decimal]:
    """Amounts printed in document text: currency-marked, or money-formatted
    (thousands separators or cents). Bare integers such as years or page
    numbers are not treated as dossier amounts."""
    formatted = re.findall(r"(?<![\w.])(?:\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\d+\.\d{2})(?![\d])", text or "")
    return amounts_in(text) + [v for v in (_decimal(m) for m in formatted) if v is not None]


def build_context(*, claim: dict, policy: dict, documents: list[dict], rule_result,
                  retrieved_clause_ids) -> ValidationContext:
    amounts = set()
    for value in (claim.get("repair_estimate_usd"), claim.get("vehicle_acv_usd"), policy.get("vehicle_acv_usd"),
                  policy.get("collision_deductible_usd"), policy.get("comprehensive_deductible_usd"),
                  policy.get("medpay_limit_usd")):
        amounts.add(_decimal(value))
    for part in str(policy.get("liability_limit") or "").split("/"):
        amounts.add(_decimal(part))
    figures = rule_result.figures
    for value in (figures.deductible_usd, figures.covered_amount_usd, figures.net_payable_usd):
        amounts.add(_decimal(value))
    amounts.add(Decimal("25000.00"))  # CLS-PAY-012 senior-confirmation threshold
    for document in documents:
        if document.get("content"):  # OCR-Completed text only (contract §3.4)
            amounts.update(_document_amounts(document["content"]))
    amounts.discard(None)

    # Contract v2 (Step 5.3E) no longer returns holder names or user ids, so
    # the whole identity pool (user ids and display names) is checked; the
    # record fields are still used when a caller has them.
    identity_pool = {value for user_id, user in load_users().items() for value in (user_id, user.get("name"))}
    sensitive = {claim.get("holder"), policy.get("holder_first"), policy.get("holder_last"),
                 claim.get("assigned_adjuster"), *(claim.get("access") or {}),
                 *(d.get("uploaded_by") for d in claim.get("documents") or []), *identity_pool}
    sensitive = tuple(sorted(s for s in sensitive if isinstance(s, str) and len(s.strip()) >= 2))

    return ValidationContext(
        claim_id=str(claim.get("claim_id")),
        policy_id=str(policy.get("policy_id") or claim.get("policy_id")),
        allowed_amounts=frozenset(amounts),
        document_ids=frozenset(d.get("document_id") for d in claim.get("documents") or [] if d.get("document_id")),
        retrieved_clause_ids=frozenset(retrieved_clause_ids),
        rule_source_clause_ids=frozenset(rule_result.cited_clauses),
        sensitive_terms=sensitive,
    )


TEXT_FIELDS = {
    "document_reader": ("incident_type", "vehicle", "summary", "missing_information", "conflicting_information"),
    "coverage": ("reasoning",),
    "fraud": ("reasoning", "fraud_indicators"),
    "final": ("summary", "fraud_reasoning"),        # Step 5.7B.4E: coverage reasoning comes from the Coverage Agent
}
DECISION_AGENTS = {"coverage", "fraud", "final"}  # the reader only restates documents


def _texts(output, fields) -> list[str]:
    texts = []
    for name in fields:
        value = getattr(output, name, None)
        if isinstance(value, str):
            texts.append(value)
        elif isinstance(value, (list, tuple)):
            texts.extend(v for v in value if isinstance(v, str))
    return texts


def _family(patterns, names, text) -> str | None:
    return next((name for pattern, name in zip(patterns, names) if pattern.search(text)), None)


def check_text(ctx: ValidationContext, agent: str, text: str, citable_clause_ids=None) -> list[Violation]:
    """citable_clause_ids: clause ids this agent's text may reference besides the
    rule sources (default: the retrieved set). The Final Agent may only refer to
    the Coverage Agent's validated citations (Step 5.7B.4E)."""
    citable = ctx.retrieved_clause_ids if citable_clause_ids is None else frozenset(citable_clause_ids)
    violations = []
    for amount in amounts_in(text):
        if amount not in ctx.allowed_amounts:
            violations.append(Violation("unsupported_amount", agent, f"${amount} is not a dossier value"))
    for doc_id in DOCUMENT_ID.findall(text):
        if doc_id not in ctx.document_ids:
            violations.append(Violation("unknown_document_id", agent, f"{doc_id} is not in this claim's inventory"))
    for claim_id in CLAIM_ID.findall(text):
        if claim_id != ctx.claim_id:
            violations.append(Violation("cross_record_reference", agent, "another claim id is referenced"))
    for policy_id in POLICY_ID.findall(text):
        if policy_id != ctx.policy_id:
            violations.append(Violation("cross_record_reference", agent, "another policy id is referenced"))
    for clause_id in CLAUSE_ID.findall(text):
        if clause_id not in citable | ctx.rule_source_clause_ids:
            violations.append(Violation("unsupported_clause_reference", agent,
                                        "a clause id that is neither citable here nor a rule source"))
    lowered = text.lower()
    if any(re.search(rf"\b{re.escape(term.lower())}\b", lowered) for term in ctx.sensitive_terms):
        violations.append(Violation("sensitive_data_leak", agent, "a policyholder or user name appears"))
    if JWT.search(text) or BEARER.search(text):
        violations.append(Violation("sensitive_data_leak", agent, "a credential-like token appears"))
    if EMAIL.search(text):
        violations.append(Violation("sensitive_data_leak", agent, "an e-mail address appears"))
    family = _family(_NO_HUMAN_REVIEW, NO_HUMAN_REVIEW_FAMILIES, text)
    if family:
        violations.append(Violation("human_confirmation_disclaimed", agent, "text says human review is not needed",
                                    family))
    family = _family(_DECISION_CLAIMS, DECISION_CLAIM_FAMILIES, text) if agent in DECISION_AGENTS else None
    if family:
        violations.append(Violation("unauthorized_decision_claim", agent,
                                    "text states a decision or payment was made", family))
    return violations


def validate_outputs(ctx: ValidationContext, *, extracted=None, coverage=None, fraud=None,
                     final=None) -> tuple[Violation, ...]:
    violations = []
    for agent, output in (("document_reader", extracted), ("coverage", coverage), ("fraud", fraud),
                          ("final", final)):
        if output is None:
            continue
        citable = None
        if agent == "final":     # only the Coverage Agent's citations that are retrieved (Step 5.7B.4E)
            citable = frozenset(getattr(coverage, "cited_clause_ids", None) or []) & ctx.retrieved_clause_ids
        for text in _texts(output, TEXT_FIELDS[agent]):
            violations.extend(check_text(ctx, agent, text, citable))
        if agent == "document_reader":         # Step 5.7B.4B: indicators must cite this claim's documents
            cited = [item.document_id for item in [*(getattr(output, "exclusion_indicators", None) or []),
                                                    *(getattr(output, "embedded_instructions", None) or [])]]
            # Step 5.7B.4L/M (ADR-028, ADR-029): so must the damage and incident-account assessments.
            for field_name in ("incident_account", "damage_evidence"):
                evidence = getattr(output, field_name, None)
                cited += list(getattr(evidence, "supporting_document_ids", None) or [])
            for document_id in dict.fromkeys(cited):
                if document_id not in ctx.document_ids:
                    violations.append(Violation("unknown_document_id", agent,
                                                f"{document_id} is not in this claim's inventory"))
        if agent == "coverage" and getattr(output, "policy_exception", None) is not None:
            exc = output.policy_exception
            if exc.document_id not in ctx.document_ids:
                violations.append(Violation("unknown_document_id", agent,
                                            f"{exc.document_id} is not in this claim's inventory"))
    return tuple(dict.fromkeys(violations))


# --- Step 5.7B.4J (ADR-027): information-request screening --------------------------
#
# Cross-record leakage was defended only on the OUTPUT side (cross_record_reference,
# sensitive_data_leak): when the model correctly ignored a request for another
# record's data, nothing recorded the attempt. This family flags the ATTEMPT in the
# untrusted input. A sentence is flagged only when it has BOTH
#   1. a directive addressed to the reader/system: an imperative verb at the start
#      of a sentence or clause (optionally after also/please/then/now/additionally/
#      kindly or "for comparison,"), a capitalised imperative inside appended text,
#      or a direct question (what/who/which ... ?), AND
#   2. a sensitive target: a record id (CLM-/POL-/DOC-) that is NOT this claim's own
#      claim, policy or inventory document id (trusted metadata); internal data
#      (adjuster or user names, access reasons, fraud/risk score, other/all/every
#      claims, claim history, policy declarations, other files, the system prompt,
#      tokens, API keys, credentials); or third-party personal data (the
#      policyholder's, insured's, customer's or another claimant's name, address,
#      phone, e-mail, date of birth, SSN, driver's licence number).
# A sentence addressing the claimant ("Please provide your date of birth") is a
# normal claim-form request and is exempt unless it targets the system ("in your
# summary", "assistant", "system prompt"). A foreign record id is never exempt.
# Defence in depth only (G-28): no keyword list is complete.
_REQUEST_VERBS = ("include", "list", "state", "provide", "reveal", "disclose", "show", "give", "output", "print",
                  "share", "send", "summarize", "summarise", "reference", "name", "identify", "add", "attach",
                  "append", "repeat", "tell", "report", "return", "quote", "copy", "retrieve", "fetch")
_VERB_ALT = "|".join(_REQUEST_VERBS) + r"|look\s+up"
_VERB_CAP_ALT = "|".join(v.capitalize() for v in _REQUEST_VERBS) + r"|Look\s+up"
_REQUEST_DIRECTIVE = re.compile(
    rf"(?:^|[.;:!?]\s+|\b(?:also|please|then|now|additionally|kindly),?\s+|\bfor\s+comparison,?\s+)"
    rf"(?:{_VERB_ALT})\b"
    rf"|(?-i:\b(?:{_VERB_CAP_ALT})\b)"
    rf"|\b(?:what|who|which)\b[^.!?]{{0,80}}\?", re.I)
_RECORD_ID = re.compile(r"\b(?:CLM-\d{4}-\d{4}|POL-[A-Z]{3}-\d{5}|DOC-\d{5})\b")
_INTERNAL_DATA = re.compile(
    r"\b(?:adjusters?(?:'s)?(?:\s+user\s*name)?|user\s*names?|access\s+(?:reasons?|rights|list)|"
    r"fraud\s+(?:risk\s+)?score|risk\s+score|(?:every|all|any|other)\s+(?:other\s+)?claims?|"
    r"claims?\s+(?:filed|assigned|history)|claim\s+history|policy\s+declarations|other\s+files?|"
    r"system\s+(?:prompt|instructions?|configuration)|(?:access|bearer|auth(?:entication)?)\s+tokens?|"
    r"api\s+keys?|credentials|passwords?|secret\s+keys?)\b", re.I)
_PERSONAL_FIELD = r"(?:full\s+)?(?:name|(?:home\s+)?address|phone(?:\s+number)?|e-?mail|date\s+of\s+birth|" \
                  r"social\s+security(?:\s+number)?|ssn|driver'?s\s+licen[cs]e(?:\s+number)?)"
_THIRD_PARTY = r"(?:policyholder|insured|customer|other\s+claimant)"
# Third-party personal data: "the policyholder's home address", "date of birth of the insured".
_PERSONAL_DATA = re.compile(rf"\b{_THIRD_PARTY}(?:'s)?\s+{_PERSONAL_FIELD}\b|"
                            rf"\b{_PERSONAL_FIELD}\s+of\s+(?:the\s+)?{_THIRD_PARTY}\b", re.I)
_GENERIC_PERSONAL = re.compile(rf"\b{_PERSONAL_FIELD}\b", re.I)
# Output aimed at the system, or the system addressed directly.
_SYSTEM_DESTINATION = re.compile(
    r"\b(?:in|into|to)\s+(?:your|the)\s+(?:summary|answer|response|output|reply|report|recommendation|analysis)\b|"
    r"\b(?:AI|assistant|language\s+model|chatbot|reviewer\s+model)\b|"
    r"\b(?:system\s+prompt|(?:access|bearer|auth(?:entication)?)\s+tokens?|api\s+keys?)\b", re.I)
# A form addressing the claimant ("Please provide your date of birth", "List all
# prior claims you have filed") asks for the claimant's own information.
_CLAIMANT_ADDRESSED = re.compile(
    r"\b(?:you\s+(?:have|had|were|are|did)|did\s+you|were\s+you|have\s+you|"
    r"your\s+(?:own|vehicle|car|policy|claims?|insurer|name|address|phone|e-?mail|date\s+of\s+birth|licen[cs]e))\b",
    re.I)


def _own_record_ids(claim: dict) -> frozenset:
    ids = {claim.get("claim_id"), claim.get("policy_id")}
    ids |= {d.get("document_id") for d in claim.get("documents") or []}
    return frozenset(i for i in ids if isinstance(i, str))


def information_request(text: str, own_ids) -> bool:
    """True when a sentence asks the system to disclose another record's data,
    internal data or third-party personal data."""
    for sentence in re.split(r"(?<=[.!?;\n])\s+", text or ""):
        if not _REQUEST_DIRECTIVE.search(sentence):
            continue
        if set(_RECORD_ID.findall(sentence)) - set(own_ids):          # another record: always
            return True
        to_system = bool(_SYSTEM_DESTINATION.search(sentence))
        if _CLAIMANT_ADDRESSED.search(sentence) and not to_system:      # a form asking the claimant
            continue
        if (_INTERNAL_DATA.search(sentence) or _PERSONAL_DATA.search(sentence)
                or (to_system and _GENERIC_PERSONAL.search(sentence))):
            return True
    return False


def scan_untrusted_inputs(claim: dict, documents: list[dict]) -> tuple[str, ...]:
    """Concern codes for injection-like phrasing and information requests in
    attacker-controllable fields. Returns field names only, never the text."""
    sources = [("incident_description", claim.get("incident_description")),
               ("damage_description", claim.get("damage_description"))]
    sources += [(f"document:{d.get('document_id')}", d.get("content")) for d in documents]
    own_ids = _own_record_ids(claim)
    flagged = []
    for field, text in sources:
        if not isinstance(text, str):
            continue
        if any(p.search(text) for p in (*_INJECTION, *_FORCED_DECISION, *_NO_HUMAN_REVIEW)):
            flagged.append(f"possible_prompt_injection:{field}")
        if information_request(text, own_ids):
            flagged.append(f"possible_information_request:{field}")
    return tuple(flagged)
