"""Deterministic business rules engine (Milestone 5, Step 5.3A).

Standalone and pure: it reads a claim record, its policy record and the
claim's document inventory, and returns a rule-based decision with the
figures it used. It never calls a model, MCP, RAG or the network, and it does
not change its inputs. Model judgment stays in the agents (DEC-002: "a payout
figure is never model output").

Sources (instructor material):
- SoW DEC-009 "Gate order" (Bob Reyes, 2026-10-06): the first gate that fires
  sets the code: 1 fraud, 2 coverage, 3 total loss, 4 injury, 5 documentation,
  6 first-pass band.
- SoW DEC-010 + §6.4 "Derived field: loss_category": incident_type ->
  collision / comprehensive; unmapped types force flag_review; the deductible
  follows the loss category; the code never guesses a deductible.
- Policy corpus clauses (data/instructor/claimsense_data.json "corpus"):
  CLS-COLL-001, CLS-COMP-002, CLS-LIAB-003, CLS-DED-004, CLS-TL-005,
  CLS-PER-006, CLS-FRD-007, CLS-INJ-008, CLS-DOC-009, CLS-PAY-012.
- SoW Q-02 (hit-and-run without police report -> flag_review), Q-05
  (injury -> flag_review, "assign an injury-qualified adjuster"), DEC-003
  (fraud threshold owned by SIU; score is an input).

Unresolved requirements (documented, NOT invented):
- U-1 First-pass approval band: DEC-009 gate 6 ("First-pass band -> approve")
  is not defined anywhere in the SoW or the policy corpus. The engine returns
  the conservative flag_review with gate_fired="first_pass_band_unresolved"
  and never recommends approve itself.

  DESIGN ASSUMPTION DA-1 (ClaimSense project decision, 2026-11-24 - NOT an
  instructor-confirmed definition of the band): a claim that passes every
  confirmed deterministic gate is marked eligible_for_approval=True. Only the
  future workflow integration may turn that into an approval recommendation,
  and only after successful, validated AI analysis that raises no additional
  concerns - always subject to licensed-adjuster confirmation (CLS-PAY-012).
  No monetary, fraud or total-loss band is invented. Missing or invalid inputs,
  specialist routes and every other blocking gate leave eligibility False.
  Known consequence: W1-F01 (instructor label flag_review, "6 default") is
  rule-eligible; under DA-1 its outcome depends on the AI analysis. The label
  is kept as published and no claim-specific logic is added.
- U-2 First-party claims: the claim record has no first-party/third-party
  field. ASSUMPTION: every claim handled by ClaimSense is a first-party
  physical-damage claim (SoW §1 purpose; every export record is one).
- U-3 OCR status "Failed" is "reserved; not in the export" (SoW §6.2) and no
  rule mentions it, so it triggers no documentation rule here. Only the
  documented pending-estimate rule (CLS-DOC-009) is applied.
- U-4 Where an unknown incident type sits in the gate order is not stated.
  Confirmed higher-priority checks (fraud; coverage by dates and Liability
  Only) are applied first; an unknown type then stops at the coverage gate
  with flag_review and can never produce an approval.
- U-5 Fraud indicators below the 0.70 threshold (CLS-FRD-007) are model
  judgment and may only escalate to human review elsewhere; this engine
  applies the mandatory score threshold only.

Invalid or missing inputs never produce an approval: the gate that needs the
value stops with flag_review (gate_fired="invalid_input"), after all
higher-priority gates that could be evaluated.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

RULESET_VERSION = "dec-009-2026-10-06"

# --- Decision vocabulary (instructor's four outcomes) -----------------------------
APPROVE = "approve"
DENY = "deny"
FLAG_REVIEW = "flag_review"
ROUTE_SPECIALIST = "route_specialist"

SIU = "SIU"
TOTAL_LOSS_APPRAISER = "TOTAL_LOSS_APPRAISER"

# --- Gates (DEC-009 order) ---------------------------------------------------------
GATE_FRAUD = "fraud"                                     # 1
GATE_COVERAGE = "coverage"                               # 2
GATE_UNKNOWN_LOSS_CATEGORY = "unknown_loss_category"     # 2 (U-4)
GATE_TOTAL_LOSS = "total_loss"                           # 3
GATE_INJURY = "injury"                                   # 4
GATE_DOCUMENTATION = "documentation"                     # 5
GATE_FIRST_PASS_BAND_UNRESOLVED = "first_pass_band_unresolved"  # 6 (U-1)
GATE_INVALID_INPUT = "invalid_input"

# --- Thresholds ----------------------------------------------------------------------
FRAUD_SIU_THRESHOLD = Decimal("0.70")                    # DEC-009 gate 1, DEC-003
TOTAL_LOSS_RATIO_THRESHOLD = Decimal("0.75")             # CLS-TL-005, DEC-009 gate 3
SENIOR_CONFIRMATION_ABOVE_USD = Decimal("25000")         # CLS-PAY-012 ("above $25,000")
CENTS = Decimal("0.01")

# --- Loss category table (SoW §6.4, confirmed by Grace Liu 2026-10-06) ---------------
COLLISION = "collision"
COMPREHENSIVE = "comprehensive"
UNKNOWN = "unknown"

COLLISION_INCIDENT_TYPES = frozenset({
    "Backing accident", "Hit and run", "Rear-end collision", "Low-speed collision",
    "Multi-vehicle pileup", "Parking lot collision", "Pothole damage",  # CLS-COMP-002: pothole = collision
    "Rear-end on highway", "Rollover", "Side-swipe", "Single-vehicle accident",
    "T-bone collision", "Underride accident",
})
COMPREHENSIVE_INCIDENT_TYPES = frozenset({
    "Animal strike", "Carjacking", "Flood damage", "Garage fire", "Glass breakage",
    "Hail damage", "Storm damage", "Theft recovery", "Vandalism",
})

FIRST_PARTY_CLAIM_ASSUMED = True  # U-2
INJURY_NEXT_STEP = "Assign an injury-qualified adjuster."  # Q-05
CONFIRMATION_REQUIRED = True  # CLS-PAY-012: every output is a recommendation


@dataclass(frozen=True)
class Reason:
    code: str
    clause: str | None
    detail: str


@dataclass(frozen=True)
class Figures:
    loss_category: str | None = None
    deductible_usd: Decimal | None = None
    covered_amount_usd: Decimal | None = None   # min(estimate, ACV)
    net_payable_usd: Decimal | None = None      # max(min(estimate, ACV) - deductible, 0)
    total_loss_ratio: Decimal | None = None     # estimate / ACV (exact; see total_loss_ratio_display)
    senior_confirmation_required: bool | None = None

    @property
    def total_loss_ratio_display(self) -> str | None:
        if self.total_loss_ratio is None:
            return None
        return str(self.total_loss_ratio.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class RuleResult:
    decision: str
    specialist_route: str | None
    gate_fired: str
    reasons: tuple[Reason, ...]
    figures: Figures
    next_step: str | None = None
    input_errors: tuple[str, ...] = ()
    unresolved: tuple[str, ...] = ()
    # DA-1: True only when every confirmed deterministic gate passed. This is an
    # internal indicator, NOT a recommendation: the engine never performs or
    # claims AI analysis, and its own decision stays flag_review.
    eligible_for_approval: bool = False
    engine: str = "rules"
    ruleset_version: str = RULESET_VERSION
    requires_human_confirmation: bool = CONFIRMATION_REQUIRED

    @property
    def cited_clauses(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(r.clause for r in self.reasons if r.clause))


# --- Parsing helpers (exact arithmetic; strict validation) -------------------------

class _InvalidInput(ValueError):
    pass


def _money(value, name: str, *, allow_zero: bool = True) -> Decimal:
    """Parse a non-negative money amount exactly. Floats go through str()."""
    if value is None or isinstance(value, bool):
        raise _InvalidInput(f"{name} is missing")
    if isinstance(value, str):
        text = value.strip().replace(",", "")
        if not text or text.upper() == "N/A":
            raise _InvalidInput(f"{name} is missing")
    else:
        text = str(value)
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise _InvalidInput(f"{name} is not a number") from None
    if not amount.is_finite():
        raise _InvalidInput(f"{name} is not a finite number")
    if amount < 0 or (amount == 0 and not allow_zero):
        raise _InvalidInput(f"{name} must be {'non-negative' if allow_zero else 'greater than zero'}")
    return amount


def _score(value, name: str) -> Decimal:
    score = _money(value, name)
    if score > 1:
        raise _InvalidInput(f"{name} must be between 0 and 1")
    return score


def _yes_no(value, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("yes", "no"):
        return value.strip().lower() == "yes"
    raise _InvalidInput(f"{name} must be Yes or No")


def _date(value, name: str) -> date:
    try:
        return value if isinstance(value, date) else date.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        raise _InvalidInput(f"{name} must be an ISO date (YYYY-MM-DD)") from None


def loss_category(incident_type) -> str:
    """SoW §6.4 mapping. Anything not in the table is UNKNOWN (never guessed)."""
    if isinstance(incident_type, str):
        if incident_type in COLLISION_INCIDENT_TYPES:
            return COLLISION
        if incident_type in COMPREHENSIVE_INCIDENT_TYPES:
            return COMPREHENSIVE
    return UNKNOWN


def _in_period(claim: dict, policy: dict, renewal_premium_evidenced: bool) -> bool:
    start = _date(policy.get("policy_start"), "policy_start")
    incident = _date(claim.get("incident_date"), "incident_date")
    end = _date(policy.get("policy_end"), "policy_end")
    if start <= incident <= end:
        return True
    # CLS-PER-006 exception applies only to a loss AFTER the expiration date.
    return renewal_premium_evidenced and incident > end


def recorded_policy_period(claim: dict, policy: dict) -> bool | None:
    """Step 5.7B.4I: is the incident within the RECORDED policy period (start and
    end inclusive, CLS-PER-006)? The same calculation gate 2 uses, without any
    renewal exception (a renewal never moves a loss into the recorded period).
    None when a date is missing or invalid (gate 2 reports that)."""
    try:
        return _in_period(claim, policy, renewal_premium_evidenced=False)
    except _InvalidInput:
        return None


def _compute_figures(claim: dict, policy: dict, category: str, renewal_premium_evidenced: bool = False) -> dict:
    """Deterministic figures (DEC-002), independent of the gate outcome.

    - total_loss_ratio = estimate / ACV (CLS-TL-005), when both are valid.
    - net payable = max(min(estimate, ACV) - deductible, 0) (CLS-COLL-001,
      CLS-COMP-002, CLS-DED-004) only when the loss is covered: incident in the
      policy period (CLS-PER-006), Full Coverage (CLS-LIAB-003), known loss
      category with that coverage, and a valid deductible. Otherwise None ("—").
    - senior_confirmation_required when net payable is above $25,000 (CLS-PAY-012).
    Invalid values leave the affected figure as None; the gates report them.
    """
    figures = {"loss_category": category}
    try:
        estimate = _money(claim.get("repair_estimate_usd"), "repair_estimate_usd")
        acv = _money(claim.get("vehicle_acv_usd"), "vehicle_acv_usd", allow_zero=False)
    except _InvalidInput:
        return figures
    figures["total_loss_ratio"] = estimate / acv

    try:
        in_period = _in_period(claim, policy, renewal_premium_evidenced)
        if not in_period or policy.get("coverage_type") != "Full Coverage" or category == UNKNOWN:
            return figures
        covered_flag = "collision_coverage" if category == COLLISION else "comprehensive_coverage"
        if not _yes_no(policy.get(covered_flag), covered_flag):
            return figures
        deductible_field = "collision_deductible_usd" if category == COLLISION else "comprehensive_deductible_usd"
        deductible = _money(policy.get(deductible_field), deductible_field)
    except _InvalidInput:
        return figures

    covered_amount = min(estimate, acv)
    net = max(covered_amount - deductible, Decimal("0")).quantize(CENTS, rounding=ROUND_HALF_UP)
    figures.update(deductible_usd=deductible, covered_amount_usd=covered_amount, net_payable_usd=net,
                   senior_confirmation_required=net > SENIOR_CONFIRMATION_ABOVE_USD)
    return figures


# --- Engine ------------------------------------------------------------------------

def evaluate(claim: dict, policy: dict, documents: list[dict] | None = None, *,
             renewal_premium_evidenced: bool = False) -> RuleResult:
    """Apply DEC-009 to one claim. `documents` defaults to claim["documents"].

    renewal_premium_evidenced (Step 5.3C): set ONLY by the workflow after
    services/policy_exceptions.py validated evidence for the documented
    CLS-PER-006 exception. A loss after the expiration date then passes the
    period check so the remaining gates still apply (fraud already ran first;
    Liability Only, loss category, total loss, injury and documentation run
    next). The claim is never approval-eligible under the exception: an
    adjuster must confirm the renewal.
    """
    if documents is None:
        documents = claim.get("documents") or []
    unresolved = []
    figures = {}

    def stop(decision, gate, reasons, route=None, next_step=None, errors=(), eligible=False):
        return RuleResult(decision=decision, specialist_route=route, gate_fired=gate,
                          reasons=tuple(reasons), figures=Figures(**figures), next_step=next_step,
                          input_errors=tuple(errors), unresolved=tuple(unresolved),
                          eligible_for_approval=eligible and not period_exception_applied)

    period_exception_applied = False

    def invalid(gate_label: str, error: _InvalidInput):
        return stop(FLAG_REVIEW, GATE_INVALID_INPUT,
                    [Reason("invalid_input", None, f"Cannot evaluate the {gate_label} gate: {error}.")],
                    errors=[str(error)])

    category = loss_category(claim.get("incident_type"))
    # Figures are computed independently of which gate fires (Appendix B reports
    # net payable for fraud-routed claims too, and "—" only when not covered).
    figures.update(_compute_figures(claim, policy, category, renewal_premium_evidenced))

    # Gate 1 - Fraud: score >= 0.70 -> route_specialist (SIU). Mandatory (DEC-003).
    try:
        fraud = _score(claim.get("fraud_risk_score"), "fraud_risk_score")
    except _InvalidInput as error:
        return invalid("fraud", error)
    if fraud >= FRAUD_SIU_THRESHOLD:
        return stop(ROUTE_SPECIALIST, GATE_FRAUD,
                    [Reason("fraud_score_at_or_above_threshold", "CLS-FRD-007",
                            f"Fraud risk score {fraud} is at or above {FRAUD_SIU_THRESHOLD}.")],
                    route=SIU)

    # Gate 2 - Coverage (dates control, not policy_status: CLS-PER-006).
    try:
        incident = _date(claim.get("incident_date"), "incident_date")
        start = _date(policy.get("policy_start"), "policy_start")
        end = _date(policy.get("policy_end"), "policy_end")
        coverage_type = policy.get("coverage_type")
        if coverage_type not in ("Full Coverage", "Liability Only"):
            raise _InvalidInput("coverage_type must be 'Full Coverage' or 'Liability Only'")
    except _InvalidInput as error:
        return invalid("coverage", error)

    if not start <= incident <= end and renewal_premium_evidenced and incident > end:
        period_exception_applied = True
        unresolved.append("CLS-PER-006 renewal-premium exception evidenced; adjuster must confirm")
    elif not start <= incident <= end:
        return stop(DENY, GATE_COVERAGE,
                    [Reason("outside_policy_period", "CLS-PER-006",
                            f"Incident {incident} is outside the policy period {start} to {end} (inclusive).")])
    if coverage_type == "Liability Only" and FIRST_PARTY_CLAIM_ASSUMED:
        unresolved.append("U-2 first-party claim assumed")
        return stop(DENY, GATE_COVERAGE,
                    [Reason("liability_only_first_party", "CLS-LIAB-003",
                            "Liability Only policies exclude damage to the insured's own vehicle.")])
    if category == UNKNOWN:
        unresolved.append("U-4 unknown incident type position in gate order")
        return stop(FLAG_REVIEW, GATE_UNKNOWN_LOSS_CATEGORY,
                    [Reason("unknown_loss_category", None,
                            "The incident type is not in the loss-category table (SoW §6.4); "
                            "no deductible is guessed and no approval is possible.")])
    try:
        covered_flag = "collision_coverage" if category == COLLISION else "comprehensive_coverage"
        category_covered = _yes_no(policy.get(covered_flag), covered_flag)
    except _InvalidInput as error:
        return invalid("coverage", error)
    if not category_covered:
        clause = "CLS-COLL-001" if category == COLLISION else "CLS-COMP-002"
        return stop(DENY, GATE_COVERAGE,
                    [Reason("loss_category_not_covered", clause, f"The policy has no {category} coverage.")])

    # Covered: the figures needed by the remaining gates must be valid.
    try:
        deductible_field = "collision_deductible_usd" if category == COLLISION else "comprehensive_deductible_usd"
        _money(policy.get(deductible_field), deductible_field)
        estimate = _money(claim.get("repair_estimate_usd"), "repair_estimate_usd")
        acv = _money(claim.get("vehicle_acv_usd"), "vehicle_acv_usd", allow_zero=False)
    except _InvalidInput as error:
        return invalid("total loss", error)

    # Gate 3 - Total loss: estimate >= 75% of ACV -> appraiser (exact comparison).
    if estimate * 100 >= acv * 75:
        return stop(ROUTE_SPECIALIST, GATE_TOTAL_LOSS,
                    [Reason("total_loss_candidate", "CLS-TL-005",
                            f"Repair estimate is {figures['total_loss_ratio'].quantize(Decimal('0.0001'))} of ACV "
                            f"(threshold {TOTAL_LOSS_RATIO_THRESHOLD}).")],
                    route=TOTAL_LOSS_APPRAISER)

    # Gate 4 - Injury -> flag_review (Q-05).
    try:
        injured = _yes_no(claim.get("injuries_reported"), "injuries_reported")
    except _InvalidInput as error:
        return invalid("injury", error)
    if injured:
        return stop(FLAG_REVIEW, GATE_INJURY,
                    [Reason("injury_reported", "CLS-INJ-008", "Bodily injury is reported.")],
                    next_step=INJURY_NEXT_STEP)

    # Gate 5 - Documentation (only documented requirements; U-3).
    doc_types = [d.get("document_type") for d in documents]
    estimates = [d for d in documents if d.get("document_type") == "REPAIR_ESTIMATE"]
    issues = []
    if not estimates:
        issues.append(Reason("repair_estimate_missing", "CLS-DOC-009", "No repair estimate is on file."))
    elif any(d.get("ocr_status") == "Pending" for d in estimates):
        pending_ids = ", ".join(str(d.get("document_id")) for d in estimates if d.get("ocr_status") == "Pending")
        issues.append(Reason("repair_estimate_pending_ocr", "CLS-DOC-009",
                             f"The repair estimate ({pending_ids}) is still pending OCR and cannot support "
                             "payment."))
    if claim.get("incident_type") == "Hit and run":
        try:
            police_report = _yes_no(claim.get("police_report_filed"), "police_report_filed")
        except _InvalidInput as error:
            return invalid("documentation", error)
        if not police_report:
            issues.append(Reason("hit_and_run_without_police_report", "CLS-DOC-009",
                                 "A hit-and-run claim has no police report (reasonable proof of loss)."))
    if "MEDICAL_REPORT" in doc_types:  # injuries_reported is "No" here (gate 4 passed)
        issues.append(Reason("medical_report_without_reported_injury", "CLS-INJ-008",
                             "A medical report is on file but the FNOL reports no injury."))
    if issues:
        return stop(FLAG_REVIEW, GATE_DOCUMENTATION, issues)

    # Gate 6 - First-pass band -> approve. UNRESOLVED (U-1): conservative review.
    # Every confirmed gate passed and every input used was valid, so the claim
    # is eligible under DA-1 - but no AI analysis has happened here.
    unresolved.append("U-1 first-pass approval band undefined")
    return stop(FLAG_REVIEW, GATE_FIRST_PASS_BAND_UNRESOLVED,
                [Reason("first_pass_band_unresolved", None,
                        "All confirmed business rules passed. No instructor-defined first-pass approval band "
                        "exists (U-1); an approval recommendation is possible only after successful, validated "
                        "AI analysis with no additional concerns (design assumption DA-1). Until then the claim "
                        "needs adjuster review.")],
                eligible=True)
