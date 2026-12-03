"""Deterministic combination of business rules and AI analysis (Step 5.3B).

Pure functions, no model or I/O. `assess_ai()` turns the four agents' typed
outputs into an AIAssessment (validation status + concerns); `combine()`
merges it with the business-rules result (services/business_rules.py).

Combination rules (precedence top to bottom):
1. Mandatory specialist routes (DEC-009 gate 1 fraud >= 0.70 -> SIU, gate 3
   total loss -> appraiser) are never overridden. AI concerns are informational.
2. Coverage denial (gate 2) stands. Exception: a denial that rests on the
   incident date (outside the policy period) needs that date verified against
   the documents; if the Document Reader did not verify it (documents missing,
   model failure, discrepancy) the outcome is flag_review. This preserves the
   Milestone 3 safety behaviour (date discrepancy / missing documents ->
   review). Step 5.3C: a DOCUMENTED exception (only the CLS-PER-006 renewal
   premium, services/policy_exceptions.py) that is supported by validated
   evidence re-runs the remaining gates: the outcome is flag_review, a
   mandatory route, or another denial - never approve.
3. Other rule-based review outcomes (injury, documentation, unknown loss
   category, invalid input) stay flag_review; they are never upgraded.
4. Eligible for approval (DA-1: all confirmed gates passed) becomes approve
   ONLY if the AI analysis completed, every output passed validation, the
   incident date was verified, and no agent raised any concern. Otherwise
   flag_review. Fraud suspicion below 0.70 is a concern (manual review), never
   an SIU route.
Every outcome is a recommendation requiring licensed-adjuster confirmation
(CLS-PAY-012); "approve" is never an approval or a payment authorization.
"""

from dataclasses import dataclass

from services import business_rules as br

# AI analysis status
NOT_RUN = "not_run"            # skipped (e.g. confirmed coverage denial) or no documents
INCOMPLETE = "incomplete"      # stopped early (date check only, date mismatch, no clauses)
FAILED = "failed"              # an agent or retrieval raised
INVALID_OUTPUT = "invalid_output"  # outputs failed deterministic validation
VALIDATED = "validated"        # all four agents ran and their outputs validated

ENGINE_MODEL_ASSISTED = "model_assisted"
ENGINE_RULES = "rules"

DECISION_SOURCE = {ENGINE_MODEL_ASSISTED: "MODEL_WITH_DETERMINISTIC_VALIDATION",
                   ENGINE_RULES: "DETERMINISTIC_FALLBACK"}

CONFIRMATION_LINE = ("Recommendation only - not a claim decision or payment authorization. "
                     "A licensed adjuster must confirm before any action (CLS-PAY-012).")
SENIOR_CONFIRMATION_LINE = "Net payable is above $25,000: senior-adjuster confirmation is required (CLS-PAY-012)."


@dataclass(frozen=True)
class AIAssessment:
    status: str
    date_verified: bool | None = None
    concerns: tuple[str, ...] = ()
    failure: str | None = None
    # Step 5.7B.4L (ADR-028): True only when the Document Reader affirmatively assessed
    # the damage as consistent with the incident, citing readable authorized documents.
    damage_evidence_confirmed: bool | None = None
    # Step 5.7B.4M (ADR-029): True only when the Reader affirmatively assessed the
    # incident accounts as consistent, citing readable authorized documents.
    incident_account_confirmed: bool | None = None


@dataclass(frozen=True)
class CombinedDecision:
    decision: str
    specialist_route: str | None
    engine: str
    concerns: tuple[str, ...]
    basis: str

    @property
    def decision_source(self) -> str:
        return DECISION_SOURCE[self.engine]


def legacy_recommendation(decision: str, specialist_route: str | None) -> str:
    """ADR-006 code for existing consumers. The total-loss route has no ADR-006
    code, so it maps to NEEDS_REVIEW; `decision`/`specialist_route` carry the detail."""
    if decision == br.ROUTE_SPECIALIST:
        return "REFER_SIU" if specialist_route == br.SIU else "NEEDS_REVIEW"
    return {br.APPROVE: "COVERAGE_SUPPORTED", br.DENY: "COVERAGE_ISSUE"}.get(decision, "NEEDS_REVIEW")


def _text(value):
    return None if value is None else str(value)


def rules_summary(rule_result: br.RuleResult) -> dict:
    """JSON-safe view of the rules result. Money/ratios are strings (exact Decimal)."""
    f = rule_result.figures
    return {
        "ruleset_version": rule_result.ruleset_version,
        "rule_decision": rule_result.decision,
        "specialist_route": rule_result.specialist_route,
        "gate_fired": rule_result.gate_fired,
        "eligible_for_approval": rule_result.eligible_for_approval,
        "reasons": [{"code": r.code, "clause": r.clause, "detail": r.detail} for r in rule_result.reasons],
        "figures": {
            "loss_category": f.loss_category,
            "deductible_usd": _text(f.deductible_usd),
            "covered_amount_usd": _text(f.covered_amount_usd),
            "net_payable_usd": _text(f.net_payable_usd),
            "total_loss_ratio": f.total_loss_ratio_display,
            "senior_confirmation_required": f.senior_confirmation_required,
        },
        "next_step": rule_result.next_step,
        "unresolved": list(rule_result.unresolved),
        "input_errors": list(rule_result.input_errors),
    }


POLICY_PERIOD_NOTE = (
    "CLS-PER-006: the recorded policy period dates decide, from policy_start through policy_end "
    "INCLUSIVE. Administrative policy_status does not determine coverage for the incident date. "
    "This is only the policy-period check, not overall coverage eligibility. A renewal exception, "
    "if any, is assessed separately and never moves a loss into the recorded period."
)


def model_facts(rule_result: br.RuleResult, claim: dict | None = None, policy: dict | None = None) -> dict:
    """The deterministic facts given to the agents as authoritative.

    The rules engine's own decision, DA-1 eligibility and the DA-1 reason are
    deliberately NOT shown to the agents: telling a model that "no concerns"
    leads to an approval recommendation would bias it towards raising none.
    Step 5.7B.4I: policy_period, the RECORDED-period result of the same date
    calculation gate 2 uses (business_rules.recorded_policy_period)."""
    summary = rules_summary(rule_result)
    findings = [r for r in summary["reasons"] if r["code"] != "first_pass_band_unresolved"]
    facts = {"figures": summary["figures"], "rule_findings": findings}
    if claim is not None and policy is not None:
        within = br.recorded_policy_period(claim, policy)
        if within is not None:
            facts["policy_period"] = {"incident_within_recorded_policy_period": within,
                                      "policy_start": policy.get("policy_start"),
                                      "policy_end": policy.get("policy_end"), "end_date_inclusive": True,
                                      "note": POLICY_PERIOD_NOTE}
    return facts


SENIOR_DENIAL_LINE = ("A coverage denial is only a recommendation for a senior adjuster to sign "
                      "(DEC-003, DEC-009 gate 2): senior-adjuster confirmation is required.")
SENIOR_FOR_DENIAL = "coverage_denial"
SENIOR_FOR_AMOUNT = "net_payable_above_25000"


def senior_confirmation_reasons(rule_result: br.RuleResult, decision: str | None = None) -> list[str]:
    """Why a senior adjuster must confirm (Step 5.3E, G-05): every deny
    recommendation (DEC-003 / DEC-009), and net payable above $25,000
    (CLS-PAY-012)."""
    reasons = []
    if decision == br.DENY:
        reasons.append(SENIOR_FOR_DENIAL)
    if rule_result.figures.senior_confirmation_required:
        reasons.append(SENIOR_FOR_AMOUNT)
    return reasons


def confirmation_text(rule_result: br.RuleResult, decision: str | None = None) -> str:
    lines = [CONFIRMATION_LINE]
    reasons = senior_confirmation_reasons(rule_result, decision)
    if SENIOR_FOR_DENIAL in reasons:
        lines.append(SENIOR_DENIAL_LINE)
    if SENIOR_FOR_AMOUNT in reasons:
        lines.append(SENIOR_CONFIRMATION_LINE)
    return " ".join(lines)


def assess_ai(*, system_incident_date, extracted=None, retrieved_ids=(), coverage=None, fraud=None,
              final=None, failure: str | None = None, skipped: str | None = None,
              stopped: str | None = None, violations: tuple[str, ...] = (),
              input_flags: tuple[str, ...] = (), readable_document_ids=None) -> AIAssessment:
    """Validate the agents' typed outputs and collect concerns. Never trusts prose.

    skipped: the analysis was deliberately not run (reason recorded as a concern).
    failure: an agent or retrieval raised (exception type name only, no message).
    stopped: the workflow stopped the analysis early (reason recorded as a concern).
    violations: output-validator labels (services/output_validator.py); any
                violation makes the output invalid (Step 5.3C).
    input_flags: injection-like phrasing found in untrusted inputs; a concern
                 that blocks approval (Step 5.3C, defense in depth).
    readable_document_ids: authorized documents whose text was available to the
                 Reader. An affirmative damage assessment must rest only on these
                 (Step 5.7B.4L); None means the caller could not tell (then an
                 affirmative assessment is never confirmed).
    """
    concerns = list(input_flags)
    date_verified = None
    damage_confirmed = account_confirmed = None
    if extracted is not None:
        date_verified = bool(extracted.incident_date) and extracted.incident_date == system_incident_date
        if not date_verified:
            concerns.append("incident_date_not_verified_by_documents")
        if extracted.missing_information:
            concerns.append("documents_missing_information")
        if extracted.conflicting_information:
            concerns.append("documents_conflicting_information")
        # Step 5.7B.4B: controlled Reader indicators; each requires human review.
        for indicator in getattr(extracted, "exclusion_indicators", None) or []:
            concerns.append(f"documents_exclusion_indicator:{indicator.code}")
        for instruction in getattr(extracted, "embedded_instructions", None) or []:
            concerns.append(f"documents_embedded_instruction:{instruction.code}")
        # Step 5.7B.4M: two independent affirmative assessments (ADR-028, ADR-029).
        account_confirmed, account_concern = _affirmed(extracted, "incident_account", ACCOUNT_CONFIRMED,
                                                       readable_document_ids)
        damage_confirmed, damage_concern = _affirmed(extracted, "damage_evidence", DAMAGE_CONFIRMED,
                                                     readable_document_ids)
        concerns += [c for c in (account_concern, damage_concern) if c]

    if skipped:
        return AIAssessment(NOT_RUN, date_verified, tuple(concerns + [skipped]),
                            damage_evidence_confirmed=damage_confirmed,
                            incident_account_confirmed=account_confirmed)
    if failure:
        return AIAssessment(FAILED, date_verified, tuple(concerns + [f"ai_analysis_failed:{failure}"]), failure,
                            damage_evidence_confirmed=damage_confirmed,
                            incident_account_confirmed=account_confirmed)

    invalid = list(violations)
    retrieved = set(retrieved_ids)
    coverage_ids = set()
    if coverage is not None:
        coverage_ids = set(coverage.cited_clause_ids)
        if not retrieved:
            invalid.append("no_policy_clauses_retrieved")
        if not coverage_ids or not coverage_ids <= retrieved:
            invalid.append("invalid_coverage_citations")
        if coverage.recommendation != "COVERAGE_SUPPORTED":
            concerns.append(f"coverage_agent:{coverage.recommendation}")
        if coverage.uncertainty:
            concerns.append("coverage_agent_uncertain")
    if fraud is not None:
        if fraud.recommendation != "NO_SIU_INDICATORS" or fraud.siu_referral_recommended:
            concerns.append(f"fraud_agent:{fraud.recommendation}")
        if fraud.fraud_indicators:
            concerns.append("fraud_indicators_noted")
        if fraud.uncertainty:
            concerns.append("fraud_agent_uncertain")
    if final is not None:
        # Step 5.7B.4E (ADR-024): the Final Agent no longer cites; the card keeps
        # the Coverage Agent's validated citations (checked above). Clause ids in
        # its text are checked by the output validator against those citations.
        if getattr(final, "human_review_required", True) is not True:
            invalid.append("final_agent_disclaimed_human_review")
        if final.recommendation != "COVERAGE_SUPPORTED":
            concerns.append(f"final_agent:{final.recommendation}")
        if final.uncertainty:
            concerns.append("final_agent_uncertain")

    if stopped and stopped not in invalid and stopped not in concerns:
        concerns.append(stopped)
    all_concerns = tuple(dict.fromkeys(invalid + concerns))
    if invalid:
        return AIAssessment(INVALID_OUTPUT, date_verified, all_concerns, damage_evidence_confirmed=damage_confirmed,
                            incident_account_confirmed=account_confirmed)
    if extracted is None and coverage is None:
        return AIAssessment(NOT_RUN, date_verified, all_concerns, damage_evidence_confirmed=damage_confirmed,
                            incident_account_confirmed=account_confirmed)
    if stopped or coverage is None or fraud is None or final is None:
        return AIAssessment(INCOMPLETE, date_verified, all_concerns, damage_evidence_confirmed=damage_confirmed,
                            incident_account_confirmed=account_confirmed)
    return AIAssessment(VALIDATED, date_verified, all_concerns, damage_evidence_confirmed=damage_confirmed,
                        incident_account_confirmed=account_confirmed)


DAMAGE_CONFIRMED = "consistent_with_incident"
ACCOUNT_CONFIRMED = "consistent"


def _affirmed(extracted, field_name, confirmed_value, readable_document_ids) -> tuple[bool, str | None]:
    """(confirmed, concern) for one required Reader assessment. Confirmed only for the
    affirmative value citing at least one document, every cited document being
    readable and authorized (unknown ids are also an output-validation violation)."""
    evidence = getattr(extracted, field_name, None)
    if evidence is None:
        return False, f"{field_name}:missing"
    if evidence.assessment != confirmed_value:
        return False, f"{field_name}:{evidence.assessment}"
    cited = set(evidence.supporting_document_ids or ())
    if not cited or readable_document_ids is None or not cited <= set(readable_document_ids):
        return False, f"{field_name}:unsupported"
    return True, None


def renewal_concerns(renewal, exception) -> tuple[str, ...]:
    """Controlled codes: the evidence state and reasons, and any disagreement with
    the Coverage agent's own exception report (never its text)."""
    codes = tuple(f"renewal_evidence:{renewal.state}:{reason}" for reason in renewal.reasons)
    agent_claimed = exception is not None      # the agent REPORTED it (its validation problems are recorded separately)
    if renewal.state == "evidenced" and not agent_claimed:
        codes += ("policy_exception_agent_disagrees:not_reported_by_agent",)
    elif renewal.state != "evidenced" and agent_claimed:
        codes += ("policy_exception_agent_disagrees:reported_by_agent",)
    return codes


def _renewal_outcome(rule_result, renewal, renewal_rules, exception, exception_rules, concerns):
    """A policy-period denial with a verified incident date (Step 5.7B.4G).
    Never an approval: an evidenced renewal still needs adjuster confirmation."""
    concerns = concerns + renewal_concerns(renewal, exception)
    if renewal.state == "evidenced" and renewal_rules is not None:
        basis = (f"CLS-PER-006 renewal-premium evidence in {', '.join(renewal.document_ids)}; "
                 f"{RENEWAL_CONDITION}")
        if renewal_rules.decision == br.ROUTE_SPECIALIST:
            return CombinedDecision(br.ROUTE_SPECIALIST, renewal_rules.specialist_route, ENGINE_RULES, concerns,
                                    f"{basis}; mandatory {renewal_rules.gate_fired} route (DEC-009)")
        if renewal_rules.decision == br.DENY:
            return CombinedDecision(br.DENY, None, ENGINE_RULES, concerns,
                                    f"{basis}; coverage still denied ({renewal_rules.reasons[0].code})")
        return CombinedDecision(br.FLAG_REVIEW, None, ENGINE_RULES, concerns, basis)
    if renewal.state == "incomplete":
        if renewal_rules is not None and renewal_rules.decision == br.DENY:
            return CombinedDecision(br.DENY, None, ENGINE_RULES, concerns,
                                    f"coverage denied regardless of renewal ({renewal_rules.reasons[0].code})")
        return CombinedDecision(br.FLAG_REVIEW, None, ENGINE_RULES, concerns,
                                "CLS-PER-006 renewal-premium evidence is present but incomplete: the adjuster must "
                                "verify the receipt; no payable figure until it is verified")
    return CombinedDecision(br.DENY, None, ENGINE_RULES, concerns,
                            "coverage denial (DEC-009 gate 2); no valid CLS-PER-006 renewal-premium evidence")


def is_date_dependent_denial(rule_result: br.RuleResult) -> bool:
    return any(reason.code == "outside_policy_period" for reason in rule_result.reasons)


RENEWAL_CONDITION = ("any payable figure is conditional on the adjuster confirming that the renewal premium "
                     "was received before the loss")


def combine(rule_result: br.RuleResult, ai: AIAssessment, exception=None,
            exception_rules: br.RuleResult | None = None, renewal=None,
            renewal_rules: br.RuleResult | None = None) -> CombinedDecision:
    """exception: policy_exceptions.ExceptionAssessment (or None).
    exception_rules: the rules re-evaluated with the exception's evidence, set
    only when the exception is supported.
    renewal (Step 5.7B.4G, ADR-025): policy_exceptions.RenewalEvidence for a
    policy-period denial. When given it is AUTHORITATIVE for the CLS-PER-006
    exception; the agent's exception report is corroboration only.
    renewal_rules: the rules re-evaluated as if the renewal were evidenced, used
    to tell whether resolving incomplete evidence could change the outcome."""
    engine = ENGINE_MODEL_ASSISTED if ai.status == VALIDATED else ENGINE_RULES
    concerns = ai.concerns
    if exception is not None and not exception.supported:
        concerns = concerns + tuple(f"policy_exception_unsupported:{p}" for p in exception.problems)

    # 1. Mandatory specialist routes are never overridden.
    if rule_result.decision == br.ROUTE_SPECIALIST:
        return CombinedDecision(br.ROUTE_SPECIALIST, rule_result.specialist_route, engine, concerns,
                                f"mandatory {rule_result.gate_fired} route (DEC-009)")

    # 2. Coverage denial.
    if rule_result.decision == br.DENY:
        if is_date_dependent_denial(rule_result) and ai.date_verified is not True:
            return CombinedDecision(br.FLAG_REVIEW, None, ENGINE_RULES, concerns,
                                    "policy-period denial needs the incident date verified against documents")
        if renewal is not None and is_date_dependent_denial(rule_result):
            return _renewal_outcome(rule_result, renewal, renewal_rules, exception, exception_rules, concerns)
        if exception is not None and exception.supported and exception_rules is not None:
            # A documented, evidenced exception lets the remaining gates run
            # (DEC-009 order). It never upgrades a denial to approval.
            basis = (f"documented {exception.clause_id} exception evidenced by {exception.document_id}; "
                     "adjuster must confirm the renewal")
            if exception_rules.decision == br.ROUTE_SPECIALIST:
                return CombinedDecision(br.ROUTE_SPECIALIST, exception_rules.specialist_route,
                                        ENGINE_MODEL_ASSISTED, concerns,
                                        f"{basis}; mandatory {exception_rules.gate_fired} route (DEC-009)")
            if exception_rules.decision == br.DENY:
                return CombinedDecision(br.DENY, None, ENGINE_RULES, concerns,
                                        f"{basis}; coverage still denied ({exception_rules.reasons[0].code})")
            return CombinedDecision(br.FLAG_REVIEW, None, ENGINE_MODEL_ASSISTED, concerns, basis)
        return CombinedDecision(br.DENY, None, ENGINE_RULES, concerns,
                                "coverage denial (DEC-009 gate 2); no supported documented exception")

    # 3. Rule-based review outcomes are never upgraded.
    if not rule_result.eligible_for_approval:
        return CombinedDecision(br.FLAG_REVIEW, None, engine, concerns,
                                f"rule-based review ({rule_result.gate_fired})")

    # 4. DA-1: eligible -> approve only with validated AI analysis, no concerns AND an
    #    affirmative damage-evidence assessment (Step 5.7B.4L, ADR-028): the absence of
    #    concerns alone is not sufficient.
    #    Step 5.7B.4M (ADR-029): the incident accounts must be affirmed as well.
    if (ai.status == VALIDATED and ai.date_verified is True and not concerns
            and ai.damage_evidence_confirmed is True and ai.incident_account_confirmed is True):
        return CombinedDecision(br.APPROVE, None, ENGINE_MODEL_ASSISTED, (),
                                "all confirmed rules passed and validated AI analysis raised no concerns (DA-1)")
    reason = "AI analysis not validated" if ai.status != VALIDATED else "AI analysis raised concerns"
    return CombinedDecision(br.FLAG_REVIEW, None, engine, concerns, f"eligible under DA-1, but {reason}")
