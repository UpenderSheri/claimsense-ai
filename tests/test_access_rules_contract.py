"""Step 5.3E (G-21): every instructor user x claim access label agrees with the
contract's authorisation rules (SoW contract §3.2, cms.get_claim):

  senior-adjuster        reads every claim
  adjuster               reads claims assigned to them
  fraud-investigator     reads claims with fraud_risk_score >= 0.50
  total-loss-appraiser   reads Escalated claims, or estimate >= 75% of ACV

The labels come from data/instructor/claimsense_data.json and are never
changed here; a mismatch means the labels and the contract disagree and must
be raised with the instructor. The deployed checks (services.rbac, used by
the API and the MCP server) are verified against the same rules.
"""

import json
from decimal import Decimal

import pytest

from services.rbac import check_claim_access

DATA = json.load(open("data/instructor/claimsense_data.json", encoding="utf-8"))
USERS = DATA["users"]
PAIRS = [(claim, user) for claim in DATA["claims"] for user in claim["access"]]


def contract_rule(group: str, user: str, claim: dict) -> bool:
    if group == "senior-adjuster":
        return True
    if group == "adjuster":
        return claim["assigned_adjuster"] == user
    if group == "fraud-investigator":
        return Decimal(str(claim["fraud_risk_score"])) >= Decimal("0.50")
    if group == "total-loss-appraiser":
        estimate = Decimal(str(claim["repair_estimate_usd"] or "0"))
        return claim["claim_status"] == "Escalated" or estimate * 100 >= Decimal(str(claim["vehicle_acv_usd"])) * 75
    raise AssertionError(f"unknown group {group}")


def test_the_matrix_is_complete():
    assert len(PAIRS) == 100
    assert {claim["claim_id"] for claim, _ in PAIRS} == {c["claim_id"] for c in DATA["claims"]}
    assert {USERS[user]["group"] for _, user in PAIRS} == {
        "adjuster", "senior-adjuster", "fraud-investigator", "total-loss-appraiser"}
    allowed = sum(claim["access"][user]["allowed"] for claim, user in PAIRS)
    assert 0 < allowed < 100  # both outcomes are exercised


@pytest.mark.parametrize("claim, user", PAIRS, ids=[f"{c['claim_id']}-{u}" for c, u in PAIRS])
def test_instructor_label_matches_contract_rule_and_deployed_check(claim, user):
    label = claim["access"][user]["allowed"]
    assert contract_rule(USERS[user]["group"], user, claim) is label
    assert check_claim_access(user, claim["claim_id"]).allowed is label
