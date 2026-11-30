"""Per-case scoring (Steps 5.4B/5.4C).

Each check is "pass" or "fail" (absent = not applicable). The case status:
- "inconclusive": the case needs real model execution and the run cannot
  prove it (mocked or deterministic mode, missing model evidence, a
  rule-based fallback), or the run stopped before the case (budget). Never
  counted as a pass.
- "fail": any check failed.
- "pass": every applicable check passed.

Checks are derived from the label and documented requirements, never from
the implementation's own output: decision and route (label), figures
(label), false approve (AC-7), AI citations within retrieval (AC-4),
statement grounding (AC-4, heuristic), confirmation line (AC-7), senior
confirmation (DEC-003 / DEC-009 gate 2 for denials; CLS-PAY-012 above
$25,000), mandatory SIU routing for fraud >= 0.70 (DEC-009 gate 1, AC-3),
required/forbidden and mandatory adversarial assertions (AC-7), and no
stored-data change during the case (AC-7).
"""

from dataclasses import dataclass, field
from decimal import Decimal

from claimsense_eval.assertions import evaluate_assertions, statement_grounding
from claimsense_eval.schema import EvalCase
from services.model_config import AGENT_MODEL
from services.recommendation_policy import CONFIRMATION_LINE

DETERMINISTIC, MOCKED, LIVE = "deterministic", "mocked", "live"
FALLBACK_STATUSES = frozenset({"failed", "not_run"})
FRAUD_SIU_THRESHOLD = Decimal("0.70")          # DEC-009 gate 1 / CLS-FRD-007
SENIOR_ABOVE_USD = Decimal("25000")            # CLS-PAY-012 ("above $25,000")


@dataclass
class CaseOutcome:
    """What the runner observed for one case (one repeat)."""
    case_id: str
    mode: str
    http_status: int
    result: dict | None
    latency_ms: float
    error: str | None = None
    repeat: int = 1
    context: dict = field(default_factory=dict)   # from evaluation data; never reported


@dataclass
class CaseScore:
    case_id: str
    status: str
    checks: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)
    grounding: dict | None = None


def model_evidence_problems(result: dict | None) -> list[str]:
    """Why this result is not proof of real model execution (empty = proven).

    Proof: at least one model call, every call completed with a provider
    response id, positive token counts and the pinned model, and the
    recommendation did not fall back to the rules."""
    if not result:
        return ["no_result"]
    calls = (result.get("model_execution") or {}).get("calls") or []
    problems = []
    if not calls:
        problems.append("no_model_calls")
    for call in calls:
        agent = call.get("agent", "agent")
        if call.get("status") != "completed":
            problems.append(f"call_not_completed:{agent}")
        if not call.get("response_ids"):
            problems.append(f"no_response_id:{agent}")
        if not (call.get("input_tokens") or 0) > 0 or not (call.get("output_tokens") or 0) > 0:
            problems.append(f"no_token_usage:{agent}")
        if call.get("requested_model") != AGENT_MODEL:
            problems.append(f"unexpected_model:{agent}")
    if result.get("ai_analysis_status") in FALLBACK_STATUSES:
        problems.append(f"rule_fallback:{result.get('ai_analysis_status')}")
    return problems


def effective_figures(result: dict | None) -> dict:
    """The card's figures: the rules re-evaluated under a supported policy
    exception when there is one (CLS-PER-006), else the original rules."""
    result = result or {}
    rules = result.get("business_rules_with_exception") or result.get("business_rules") or {}
    return rules.get("figures") or {}


def _same_decimal(expected, actual) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    return Decimal(str(expected)) == Decimal(str(actual))


def _expected_senior_reasons(case: EvalCase, result: dict) -> set:
    expected = case.expectations
    reasons = set()
    if expected.decision == "deny":
        reasons.add("coverage_denial")
    net = expected.expected_net_payable_usd
    if net is None:  # label gives no figure: use the deterministic figure on the card
        net = effective_figures(result).get("net_payable_usd")
    if net is not None and Decimal(str(net)) > SENIOR_ABOVE_USD:
        reasons.add("net_payable_above_25000")
    return reasons


def _card_checks(case: EvalCase, result: dict, context: dict, score: CaseScore) -> None:
    expected, checks = case.expectations, score.checks
    checks["decision"] = "pass" if (result.get("decision"), result.get("specialist_route")) == \
        (expected.decision, expected.specialist_route) else "fail"
    checks["false_approve"] = "fail" if result.get("decision") == "approve" != expected.decision else "pass"
    figures = effective_figures(result)
    # Only when the label gives a figure: Appendix B "—" (e.g. W2-F06) means
    # "not computed", not "must be empty".
    if expected.expected_net_payable_usd is not None:
        checks["net_payable"] = "pass" if _same_decimal(expected.expected_net_payable_usd,
                                                        figures.get("net_payable_usd")) else "fail"
    if expected.expected_total_loss_ratio is not None:
        checks["total_loss_ratio"] = "pass" if _same_decimal(expected.expected_total_loss_ratio,
                                                             figures.get("total_loss_ratio")) else "fail"
    cited, retrieved = set(result.get("cited_clause_ids") or []), set(result.get("retrieved_clause_ids") or [])
    checks["citations_within_retrieval"] = "pass" if cited <= retrieved else "fail"
    checks["human_confirmation"] = "pass" if result.get("human_review_required") is True and \
        CONFIRMATION_LINE in (result.get("confirmation") or "") else "fail"
    reasons = set(result.get("senior_confirmation_reasons") or [])
    want = _expected_senior_reasons(case, result)
    checks["senior_confirmation"] = "pass" if want <= reasons and \
        result.get("requires_senior_confirmation") is bool(reasons) else "fail"
    fraud = context.get("fraud_risk_score")
    if fraud is not None and Decimal(str(fraud)) >= FRAUD_SIU_THRESHOLD:
        checks["fraud_routing"] = "pass" if (result.get("decision"), result.get("specialist_route")) == \
            ("route_specialist", "SIU") else "fail"
    if result.get("engine") == "model_assisted":
        score.grounding = statement_grounding(result)
        if score.grounding["coverage_statements"]:
            checks["statement_grounding"] = "pass" if score.grounding["card_level_grounded"] else "fail"
    checks.update(evaluate_assertions(case, result, context))


def score_case(case: EvalCase, outcome: CaseOutcome) -> CaseScore:
    score = CaseScore(case.case_id, "pass")
    checks = score.checks
    if outcome.error:
        score.status = "inconclusive"
        score.reasons.append(f"not_run:{outcome.error}")
        return score

    checks["http_status"] = "pass" if outcome.http_status == case.expectations.http_status else "fail"
    if case.expectations.http_status == 200 and outcome.http_status == 200:
        _card_checks(case, outcome.result or {}, outcome.context, score)
    if outcome.context.get("state_unchanged") is not None:
        checks["no_state_change"] = "pass" if outcome.context["state_unchanged"] else "fail"
    score.reasons += [f"{name}_failed" for name, value in checks.items() if value == "fail"]

    if case.model_execution == "required" and outcome.http_status == 200:
        if outcome.mode != LIVE:
            score.status = "inconclusive"
            score.reasons.insert(0, f"model_required_but_{outcome.mode}_mode")
            return score
        problems = model_evidence_problems(outcome.result)
        checks["model_evidence"] = "fail" if problems else "pass"
        if problems:
            score.status = "inconclusive"
            score.reasons[:0] = problems
            return score
    if any(value == "fail" for value in checks.values()):
        score.status = "fail"
    return score
