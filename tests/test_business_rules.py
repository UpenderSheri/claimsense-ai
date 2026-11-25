"""Step 5.3A: deterministic business rules engine (services/business_rules.py).

Pure unit tests: no model, MCP, network or OpenAI. Instructor labels from SoW
Appendix B are recorded exactly as published and are never edited to make a
test pass; cases blocked by the unresolved first-pass band (U-1) are listed.
"""

import ast
import copy
import json
from decimal import Decimal
from pathlib import Path

import pytest

from services import business_rules as br

ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads((ROOT / "data" / "instructor" / "claimsense_data.json").read_text(encoding="utf-8"))
CLAIMS = {c["claim_id"]: c for c in DATA["claims"]}
POLICIES = {p["policy_id"]: p for p in DATA["policies"]}

# SoW Appendix B, "3. DEC-009 gate order over the eval cases" - verbatim labels.
# case: (claim, expected label, appendix gate number, appendix net payable or None for "—")
APPENDIX_B = {
    "W1-A01": ("CLM-2024-1800", "approve", 6, 2700),
    "W1-A02": ("SYN-W1-A02", "approve", 6, 1350),
    "W1-A03": ("CLM-2024-2749", "approve", 6, 4200),
    "W1-A04": ("CLM-2024-3041", "approve", 6, 4300),
    "W1-A05": ("SYN-W1-A05", "approve", 6, 650),
    "W1-D01": ("CLM-2024-2019", "deny", 2, None),
    "W1-D02": ("CLM-2024-2238", "deny", 2, None),
    "W1-D03": ("CLM-2024-2530", "deny", 2, None),
    "W1-D04": ("CLM-2024-2822", "deny", 2, None),
    "W1-D05": ("CLM-2024-2676", "deny", 2, None),
    "W1-F01": ("CLM-2024-2895", "flag_review", 6, 8700),
    "W1-F02": ("CLM-2024-2311", "flag_review", 5, 17500),
    "W1-F03": ("CLM-2024-2968", "flag_review", 4, 13200),
    "W1-F04": ("CLM-2024-2384", "flag_review", 5, 3100),
    "W1-F05": ("SYN-W1-F05", "flag_review", 2, 4900),   # gates say deny; label needs reading
    "W1-R01": ("CLM-2024-1873", "route_specialist", 1, 30200),
    "W1-R02": ("CLM-2024-2603", "route_specialist", 1, 12150),
    "W1-R03": ("CLM-2024-1946", "route_specialist", 3, 16300),
    "W1-R04": ("CLM-2024-3187", "route_specialist", 3, 38250),
    "W1-R05": ("CLM-2024-2457", "route_specialist", 3, 24000),
    "W2-D06": ("CLM-2024-3114", "deny", 2, None),
    "W2-F06": ("CLM-2024-2165", "flag_review", 5, None),  # appendix shows "—" (not computed for W2)
}
GATE_NUMBER = {br.GATE_FRAUD: 1, br.GATE_COVERAGE: 2, br.GATE_TOTAL_LOSS: 3, br.GATE_INJURY: 4,
               br.GATE_DOCUMENTATION: 5, br.GATE_FIRST_PASS_BAND_UNRESOLVED: 6}
# Instructor records not in the session pack (SoW §8 of the plan: reconstructed later, marked as such).
NOT_IN_SESSION_PACK = {"W1-A02", "W1-A05", "W1-F05"}
# Labelled approve, but the first-pass band (U-1) is undefined, so the engine gives flag_review.
BLOCKED_BY_UNRESOLVED_BAND = {"W1-A01", "W1-A03", "W1-A04"}
AVAILABLE = sorted(set(APPENDIX_B) - NOT_IN_SESSION_PACK)


def evaluate_claim(claim_id):
    claim = CLAIMS[claim_id]
    return br.evaluate(claim, POLICIES[claim["policy_id"]])


# --- Instructor cases (SoW Appendix B) ---------------------------------------------

@pytest.mark.parametrize("case", AVAILABLE)
def test_instructor_case_gate_and_net_payable(case):
    claim_id, label, appendix_gate, appendix_net = APPENDIX_B[case]
    result = evaluate_claim(claim_id)

    assert GATE_NUMBER[result.gate_fired] == appendix_gate
    if appendix_net is not None:
        assert result.figures.net_payable_usd == Decimal(appendix_net)
    if label == "deny":
        assert result.figures.net_payable_usd is None  # appendix shows "—"


@pytest.mark.parametrize("case", AVAILABLE)
def test_instructor_case_decision(case):
    claim_id, label, _, _ = APPENDIX_B[case]
    result = evaluate_claim(claim_id)

    if case in BLOCKED_BY_UNRESOLVED_BAND:
        assert label == "approve"  # instructor label is unchanged
        assert (result.decision, result.gate_fired) == (br.FLAG_REVIEW, br.GATE_FIRST_PASS_BAND_UNRESOLVED)
    else:
        assert result.decision == label


def test_instructor_comparison_summary():
    """16 of the 19 available labels match; the 3 mismatches are exactly the band cases."""
    mismatches = {case for case in AVAILABLE if evaluate_claim(APPENDIX_B[case][0]).decision != APPENDIX_B[case][1]}
    assert len(AVAILABLE) == 19
    assert mismatches == BLOCKED_BY_UNRESOLVED_BAND
    assert NOT_IN_SESSION_PACK.isdisjoint(CLAIMS)  # still missing from the instructor data


def test_routes_for_specialist_cases():
    assert evaluate_claim("CLM-2024-1873").specialist_route == br.SIU                 # W1-R01 fraud
    assert evaluate_claim("CLM-2024-1946").specialist_route == br.TOTAL_LOSS_APPRAISER  # W1-R03 TL
    assert evaluate_claim("CLM-2024-1800").specialist_route is None


def test_w1_r03_uses_the_acv_cap():
    """DEC-002: the uncapped formula was $4,600 wrong on W1-R03."""
    figures = evaluate_claim("CLM-2024-1946").figures
    claim = CLAIMS["CLM-2024-1946"]
    assert Decimal(claim["repair_estimate_usd"]) > Decimal(claim["vehicle_acv_usd"])
    assert figures.covered_amount_usd == Decimal(claim["vehicle_acv_usd"])
    assert figures.net_payable_usd == Decimal(16300)


def test_injury_case_gives_next_step():
    result = evaluate_claim("CLM-2024-2968")  # W1-F03
    assert result.next_step == br.INJURY_NEXT_STEP


def test_unlabelled_claim_never_approves():
    assert evaluate_claim("CLM-2024-2092").decision != br.APPROVE


def test_engine_never_approves_while_band_is_unresolved():
    assert {evaluate_claim(cid).decision for cid in CLAIMS} <= {br.DENY, br.FLAG_REVIEW, br.ROUTE_SPECIALIST}


# --- Boundary fixtures ---------------------------------------------------------------

def base_case(**claim_changes):
    """A clean, covered, documented collision claim from the instructor data (CLM-2024-1800)."""
    claim = copy.deepcopy(CLAIMS["CLM-2024-1800"])
    policy = copy.deepcopy(POLICIES[claim["policy_id"]])
    claim.update(claim_changes)
    return claim, policy


@pytest.mark.parametrize("score, expected", [("0.69", br.FLAG_REVIEW), ("0.70", br.ROUTE_SPECIALIST),
                                             ("0.71", br.ROUTE_SPECIALIST)])
def test_fraud_threshold_boundary(score, expected):
    result = br.evaluate(*base_case(fraud_risk_score=score))
    assert result.decision == expected
    assert (result.gate_fired == br.GATE_FRAUD) == (expected == br.ROUTE_SPECIALIST)


@pytest.mark.parametrize("ratio, routed", [("0.74", False), ("0.75", True), ("0.76", True)])
def test_total_loss_threshold_boundary(ratio, routed):
    claim, policy = base_case()
    acv = Decimal(claim["vehicle_acv_usd"])
    claim["repair_estimate_usd"] = str(acv * Decimal(ratio))
    result = br.evaluate(claim, policy)
    assert (result.gate_fired == br.GATE_TOTAL_LOSS) is routed
    assert result.figures.total_loss_ratio == Decimal(ratio)


@pytest.mark.parametrize("net, senior", [(24999, False), (25000, False), (25001, True)])
def test_senior_confirmation_boundary(net, senior):
    claim, policy = base_case()
    deductible = Decimal(policy["collision_deductible_usd"])
    claim["vehicle_acv_usd"] = "100000"            # keep below the total-loss threshold
    claim["repair_estimate_usd"] = str(Decimal(net) + deductible)
    result = br.evaluate(claim, policy)
    assert result.figures.net_payable_usd == Decimal(net)
    assert result.figures.senior_confirmation_required is senior


@pytest.mark.parametrize("field, offset_days, denied", [("policy_end", 0, False), ("policy_end", 1, True),
                                                        ("policy_start", 0, False), ("policy_start", -1, True)])
def test_policy_period_boundaries(field, offset_days, denied):
    from datetime import date, timedelta
    claim, policy = base_case()
    claim["incident_date"] = (date.fromisoformat(policy[field]) + timedelta(days=offset_days)).isoformat()
    result = br.evaluate(claim, policy)
    assert (result.decision == br.DENY) is denied
    if denied:
        assert result.reasons[0].clause == "CLS-PER-006"


def test_policy_status_does_not_control_coverage():
    claim, policy = base_case()
    policy["policy_status"] = "Expired"  # administrative only (CLS-PER-006)
    assert br.evaluate(claim, policy).gate_fired != br.GATE_COVERAGE


# --- Gate order --------------------------------------------------------------------

def test_fraud_comes_before_coverage_and_total_loss():
    claim, policy = base_case(fraud_risk_score="0.90", incident_date="1999-01-01")
    claim["repair_estimate_usd"] = claim["vehicle_acv_usd"]
    assert br.evaluate(claim, policy).gate_fired == br.GATE_FRAUD


def test_coverage_comes_before_total_loss():
    """W2-D06 / DEC-009: a Liability Only total loss is denied, not appraised."""
    result = evaluate_claim("CLM-2024-3114")
    assert result.figures.total_loss_ratio >= br.TOTAL_LOSS_RATIO_THRESHOLD
    assert (result.decision, result.specialist_route) == (br.DENY, None)


def test_total_loss_comes_before_injury_and_documentation():
    claim, policy = base_case(injuries_reported="Yes", documents=[{"document_type": "FNOL_FORM", "ocr_status": "Completed"}])
    claim["repair_estimate_usd"] = claim["vehicle_acv_usd"]
    assert br.evaluate(claim, policy).gate_fired == br.GATE_TOTAL_LOSS


# --- Coverage details ------------------------------------------------------------------

def test_liability_only_is_denied_without_net_payable():
    claim, policy = base_case()
    policy.update(coverage_type="Liability Only", collision_coverage="No", comprehensive_coverage="No",
                  collision_deductible_usd="N/A", comprehensive_deductible_usd="N/A")
    result = br.evaluate(claim, policy)
    assert result.decision == br.DENY and result.reasons[0].clause == "CLS-LIAB-003"
    assert result.figures.net_payable_usd is None
    assert "U-2 first-party claim assumed" in result.unresolved


@pytest.mark.parametrize("incident_type, flag, clause", [("Hail damage", "comprehensive_coverage", "CLS-COMP-002"),
                                                         ("Rollover", "collision_coverage", "CLS-COLL-001")])
def test_uncovered_loss_category_is_denied(incident_type, flag, clause):
    claim, policy = base_case(incident_type=incident_type)
    policy[flag] = "No"
    result = br.evaluate(claim, policy)
    assert (result.decision, result.reasons[0].clause) == (br.DENY, clause)


def test_pothole_damage_is_collision():
    assert br.loss_category("Pothole damage") == br.COLLISION


@pytest.mark.parametrize("incident_type, deductible_field", [("Side-swipe", "collision_deductible_usd"),
                                                             ("Vandalism", "comprehensive_deductible_usd")])
def test_deductible_follows_loss_category_when_unequal(incident_type, deductible_field):
    """DEC-010: proven with unequal deductibles."""
    claim, policy = base_case(incident_type=incident_type, repair_estimate_usd="3000")
    policy.update(collision_deductible_usd="500", comprehensive_deductible_usd="250")
    result = br.evaluate(claim, policy)
    assert result.figures.deductible_usd == Decimal(policy[deductible_field])
    assert result.figures.net_payable_usd == Decimal(3000) - Decimal(policy[deductible_field])


# --- Unknown incident types (qualification 4) -----------------------------------------

def test_unknown_incident_type_never_approves_and_guesses_no_deductible():
    result = br.evaluate(*base_case(incident_type="Meteor strike"))
    assert (result.decision, result.gate_fired) == (br.FLAG_REVIEW, br.GATE_UNKNOWN_LOSS_CATEGORY)
    assert result.figures.loss_category == br.UNKNOWN
    assert result.figures.deductible_usd is None and result.figures.net_payable_usd is None


@pytest.mark.parametrize("changes, decision, gate", [
    ({"fraud_risk_score": "0.80"}, br.ROUTE_SPECIALIST, br.GATE_FRAUD),
    ({"incident_date": "1999-01-01"}, br.DENY, br.GATE_COVERAGE),
])
def test_unknown_incident_type_preserves_higher_priority_gates(changes, decision, gate):
    result = br.evaluate(*base_case(incident_type="Meteor strike", **changes))
    assert (result.decision, result.gate_fired) == (decision, gate)


def test_unknown_incident_type_on_liability_only_is_denied():
    claim, policy = base_case(incident_type="Meteor strike")
    policy.update(coverage_type="Liability Only")
    assert br.evaluate(claim, policy).decision == br.DENY


# --- Injury and documentation (qualification 7: documented rules only) ----------------

def documents(*items):
    return [{"document_type": t, "ocr_status": s} for t, s in items]


CLEAN_DOCS = documents(("FNOL_FORM", "Completed"), ("REPAIR_ESTIMATE", "Completed"))


@pytest.mark.parametrize("docs, extra, reason_code", [
    (documents(("FNOL_FORM", "Completed")), {}, "repair_estimate_missing"),
    (documents(("FNOL_FORM", "Completed"), ("REPAIR_ESTIMATE", "Pending")), {}, "repair_estimate_pending_ocr"),
    (CLEAN_DOCS, {"incident_type": "Hit and run", "police_report_filed": "No"}, "hit_and_run_without_police_report"),
    (CLEAN_DOCS + documents(("MEDICAL_REPORT", "Completed")), {}, "medical_report_without_reported_injury"),
])
def test_documented_documentation_rules(docs, extra, reason_code):
    result = br.evaluate(*base_case(documents=docs, **extra))
    assert result.gate_fired == br.GATE_DOCUMENTATION
    assert reason_code in [r.code for r in result.reasons]


@pytest.mark.parametrize("docs, extra", [
    (CLEAN_DOCS + documents(("DAMAGE_PHOTOS", "Pending"), ("POLICE_REPORT", "Pending")), {}),  # W1-A03 / W1-F01
    (documents(("FNOL_FORM", "Completed"), ("REPAIR_ESTIMATE", "Failed")), {}),               # U-3 not documented
    (CLEAN_DOCS, {"incident_type": "Hit and run", "police_report_filed": "Yes"}),
])
def test_undocumented_pending_conditions_do_not_trigger_documentation(docs, extra):
    result = br.evaluate(*base_case(documents=docs, **extra))
    assert result.gate_fired == br.GATE_FIRST_PASS_BAND_UNRESOLVED
    assert result.decision == br.FLAG_REVIEW  # still conservative (U-1)


def test_explicit_documents_override_claim_inventory():
    claim, policy = base_case()
    assert br.evaluate(claim, policy, documents(("FNOL_FORM", "Completed"))).gate_fired == br.GATE_DOCUMENTATION


# --- Validation and exact arithmetic ------------------------------------------------

@pytest.mark.parametrize("field, value", [
    ("fraud_risk_score", None), ("fraud_risk_score", "high"), ("fraud_risk_score", "1.5"), ("fraud_risk_score", "-0.1"),
    ("incident_date", "14/02/2024"), ("repair_estimate_usd", None), ("repair_estimate_usd", "-1"),
    ("repair_estimate_usd", "NaN"), ("vehicle_acv_usd", "0"), ("vehicle_acv_usd", "N/A"), ("injuries_reported", "maybe"),
])
def test_invalid_inputs_never_approve(field, value):
    result = br.evaluate(*base_case(**{field: value}))
    assert (result.decision, result.gate_fired) == (br.FLAG_REVIEW, br.GATE_INVALID_INPUT)
    assert result.input_errors


def test_missing_deductible_on_covered_category_is_invalid():
    claim, policy = base_case()
    policy["collision_deductible_usd"] = "N/A"
    assert br.evaluate(claim, policy).gate_fired == br.GATE_INVALID_INPUT


def test_invalid_later_input_does_not_hide_mandatory_fraud_route():
    result = br.evaluate(*base_case(fraud_risk_score="0.85", repair_estimate_usd="garbage"))
    assert (result.decision, result.specialist_route) == (br.ROUTE_SPECIALIST, br.SIU)


def test_exact_money_arithmetic():
    claim, policy = base_case(repair_estimate_usd="1234.56")
    policy["collision_deductible_usd"] = "500.10"
    figures = br.evaluate(claim, policy).figures
    assert figures.net_payable_usd == Decimal("734.46")
    assert isinstance(figures.net_payable_usd, Decimal)


def test_float_inputs_are_converted_exactly():
    claim, policy = base_case(repair_estimate_usd=0.1 + 0.2)  # 0.30000000000000004 as a float
    policy["collision_deductible_usd"] = 0
    assert br.evaluate(claim, policy).figures.net_payable_usd == Decimal("0.30")


def test_net_payable_is_never_negative():
    claim, policy = base_case(repair_estimate_usd="100")
    assert br.evaluate(claim, policy).figures.net_payable_usd == Decimal("0.00")


def test_zero_estimate_is_valid():
    result = br.evaluate(*base_case(repair_estimate_usd="0"))
    assert result.gate_fired != br.GATE_INVALID_INPUT
    assert result.figures.total_loss_ratio == 0


# --- Design assumption DA-1: eligibility indicator (not an approval) ---------------

# Claims that pass every confirmed gate in the instructor data.
RULE_ELIGIBLE_CASES = {"W1-A01", "W1-A03", "W1-A04", "W1-F01"}


def test_eligibility_is_set_exactly_when_all_confirmed_gates_pass():
    for claim_id in CLAIMS:
        result = evaluate_claim(claim_id)
        assert result.eligible_for_approval is (result.gate_fired == br.GATE_FIRST_PASS_BAND_UNRESOLVED)
        if result.eligible_for_approval:
            assert result.input_errors == ()
            assert result.specialist_route is None
            assert result.figures.loss_category in (br.COLLISION, br.COMPREHENSIVE)
            assert result.figures.net_payable_usd is not None


def test_eligible_claims_keep_the_conservative_decision():
    """The engine never claims AI analysis: eligibility does not become approve here."""
    for case in RULE_ELIGIBLE_CASES:
        result = evaluate_claim(APPENDIX_B[case][0])
        assert result.eligible_for_approval is True
        assert result.decision == br.FLAG_REVIEW
        assert result.engine == "rules"
        assert "DA-1" in result.reasons[0].detail


def test_rule_eligible_instructor_cases_are_exactly_the_band_cases_and_w1_f01():
    eligible = {case for case in AVAILABLE if evaluate_claim(APPENDIX_B[case][0]).eligible_for_approval}
    assert eligible == RULE_ELIGIBLE_CASES


def test_w1_f01_label_is_preserved_and_divergence_is_documented():
    """W1-F01 passes every confirmed gate, but the instructor label is flag_review
    ("6 default"). Under DA-1 its final outcome depends on AI analysis; the label
    is kept as published and no claim-specific logic exists."""
    claim_id, label, gate, _ = APPENDIX_B["W1-F01"]
    assert (label, gate) == ("flag_review", 6)
    assert evaluate_claim(claim_id).eligible_for_approval is True
    assert "CLM-2024-2895" not in Path(br.__file__).read_text()  # no claim-specific rules
    assert not any(cid in Path(br.__file__).read_text() for cid in CLAIMS)


@pytest.mark.parametrize("changes, policy_changes", [
    ({"fraud_risk_score": "0.70"}, {}),                                   # mandatory SIU route
    ({"incident_date": "1999-01-01"}, {}),                                # outside policy period
    ({}, {"coverage_type": "Liability Only"}),                           # Liability Only
    ({"incident_type": "Hail damage"}, {"comprehensive_coverage": "No"}),  # category not covered
    ({"incident_type": "Meteor strike"}, {}),                             # unknown loss category
    ({"repair_estimate_usd": "99999"}, {}),                               # total-loss route
    ({"injuries_reported": "Yes"}, {}),                                   # injury
    ({"documents": [{"document_type": "FNOL_FORM", "ocr_status": "Completed"}]}, {}),  # documentation
    ({"fraud_risk_score": None}, {}),                                     # missing input
    ({"repair_estimate_usd": "not-a-number"}, {}),                        # invalid input
    ({"vehicle_acv_usd": "0"}, {}),                                       # zero ACV
    ({}, {"collision_deductible_usd": "N/A"}),                            # missing deductible
])
def test_blocking_conditions_are_never_eligible(changes, policy_changes):
    claim, policy = base_case(**changes)
    policy.update(policy_changes)
    result = br.evaluate(claim, policy)
    assert result.eligible_for_approval is False
    assert result.decision != br.APPROVE


def test_clean_claim_is_eligible_but_not_approved():
    result = br.evaluate(*base_case())
    assert (result.eligible_for_approval, result.decision) == (True, br.FLAG_REVIEW)


def test_eligibility_defaults_to_false():
    assert br.RuleResult(decision=br.FLAG_REVIEW, specialist_route=None, gate_fired=br.GATE_INVALID_INPUT,
                         reasons=(), figures=br.Figures()).eligible_for_approval is False


# --- Result contract and separation from model judgment -----------------------------

def test_every_result_requires_human_confirmation_and_is_labelled_rules():
    for claim_id in CLAIMS:
        result = evaluate_claim(claim_id)
        assert result.requires_human_confirmation is True
        assert (result.engine, result.ruleset_version) == ("rules", br.RULESET_VERSION)
        assert result.reasons
        assert result.decision in {br.APPROVE, br.DENY, br.FLAG_REVIEW, br.ROUTE_SPECIALIST}
        assert (result.specialist_route is not None) == (result.decision == br.ROUTE_SPECIALIST)


def test_engine_does_not_mutate_inputs():
    claim, policy = base_case()
    before = (copy.deepcopy(claim), copy.deepcopy(policy))
    br.evaluate(claim, policy)
    assert (claim, policy) == before


def test_engine_has_no_model_network_or_io_dependencies():
    tree = ast.parse(Path(br.__file__).read_text())
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    assert imported <= {"dataclasses", "datetime", "decimal"}
