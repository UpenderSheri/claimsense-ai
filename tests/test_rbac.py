"""Milestone 4: deterministic RBAC rules from the instructor dataset."""

import copy

import pytest

from services import rbac
from services.rbac import ROLE_PERMISSIONS, check_claim_access

AC5_CLAIM = "CLM-2024-2019"  # assigned to david


def test_ac5_alice_denied_with_instructor_reason():
    decision = check_claim_access("alice", AC5_CLAIM)

    assert decision.allowed is False
    assert decision.group == "adjuster"
    assert decision.reason_code == "denied_by_claim_rule"
    assert decision.reason == "Claim is assigned to david, not alice."


def test_ac5_bob_allowed():
    decision = check_claim_access("bob", AC5_CLAIM)

    assert decision.allowed is True
    assert decision.group == "senior-adjuster"
    assert decision.reason == "Senior adjusters may read every claim."


def test_all_four_cms_groups_may_request_recommendations():
    groups = {u["group"] for u in rbac.load_data()["users"].values()}
    assert groups == set(ROLE_PERMISSIONS)


@pytest.mark.parametrize(
    "user_id, claim_id, reason_code",
    [
        ("mallory", AC5_CLAIM, "unknown_user"),
        ("bob", "CLM-DOES-NOT-EXIST", "unknown_claim"),
    ],
)
def test_unknown_user_or_claim_denied(user_id, claim_id, reason_code):
    decision = check_claim_access(user_id, claim_id)
    assert decision.allowed is False
    assert decision.reason_code == reason_code


def test_missing_permission_denied():
    decision = check_claim_access("bob", AC5_CLAIM, permission="claims:approve")
    assert decision.allowed is False
    assert decision.reason_code == "missing_permission"


def _patched_data(monkeypatch, mutate):
    data = copy.deepcopy(rbac.load_data())
    mutate(data)
    monkeypatch.setattr(rbac, "load_data", lambda: data)


def test_unknown_group_denied(monkeypatch):
    _patched_data(monkeypatch, lambda d: d["users"]["bob"].update(group="admin"))
    assert check_claim_access("bob", AC5_CLAIM).reason_code == "unknown_group"


def test_missing_access_rule_denied(monkeypatch):
    def remove_bob_rule(data):
        claim = next(c for c in data["claims"] if c["claim_id"] == AC5_CLAIM)
        del claim["access"]["bob"]

    _patched_data(monkeypatch, remove_bob_rule)
    assert check_claim_access("bob", AC5_CLAIM).reason_code == "no_access_rule"


def test_only_boolean_true_allows(monkeypatch):
    def stringify(data):
        claim = next(c for c in data["claims"] if c["claim_id"] == AC5_CLAIM)
        claim["access"]["bob"]["allowed"] = "true"

    _patched_data(monkeypatch, stringify)
    assert check_claim_access("bob", AC5_CLAIM).allowed is False
