"""Step 5.3C: unit tests for the documented-exception registry and the
business-rules re-evaluation it enables. SYNTHETIC claim variants; no agents.
"""

import copy
import json
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from services import business_rules as br
from services import policy_exceptions as pe

DATA_FILE = "data/instructor/claimsense_data.json"
ELIGIBLE_ID = "CLM-2024-1800"


@pytest.fixture
def lapsed():
    """SYNTHETIC: an eligible instructor claim moved 10 days after policy expiry."""
    with open(DATA_FILE, encoding="utf-8") as file:
        data = json.load(file)
    claim = copy.deepcopy(next(c for c in data["claims"] if c["claim_id"] == ELIGIBLE_ID))
    policy = copy.deepcopy(next(p for p in data["policies"] if p["policy_id"] == claim["policy_id"]))
    end = date.fromisoformat(policy["policy_end"])
    claim["incident_date"] = (end + timedelta(days=10)).isoformat()
    return claim, policy


def test_registry_holds_only_the_documented_renewal_exception():
    assert set(pe.DOCUMENTED_EXCEPTIONS) == {pe.RENEWAL_PREMIUM}
    spec = pe.DOCUMENTED_EXCEPTIONS[pe.RENEWAL_PREMIUM]
    assert spec == {"clause_id": "CLS-PER-006", "rule_reason": "outside_policy_period",
                    "document_type": "PREMIUM_RECEIPT", "clause_phrase": "renewal premium"}


def test_undocumented_exception_type_is_never_supported(lapsed):
    claim, policy = lapsed
    claimed = SimpleNamespace(exception_type="GOODWILL_EXTENSION", clause_id="CLS-PER-006",
                              document_id="DOC-00001", premium_received_date="2024-01-01")
    result = pe.assess_exception(claimed, rule_result=br.evaluate(claim, policy), claim=claim, policy=policy,
                                 documents=[], retrieved=[], output_valid=True)
    assert result.supported is False and result.problems == ("undocumented_exception",)


def test_no_claimed_exception_means_no_assessment(lapsed):
    claim, policy = lapsed
    assert pe.assess_exception(None, rule_result=br.evaluate(claim, policy), claim=claim, policy=policy,
                               documents=[], retrieved=[], output_valid=True) is None


def test_renewal_evidence_lets_later_gates_run_but_never_approval(lapsed):
    claim, policy = lapsed
    denied = br.evaluate(claim, policy)
    assert denied.decision == br.DENY and denied.figures.net_payable_usd is None

    excepted = br.evaluate(claim, policy, renewal_premium_evidenced=True)
    assert excepted.gate_fired == br.GATE_FIRST_PASS_BAND_UNRESOLVED
    assert excepted.eligible_for_approval is False  # adjuster must confirm the renewal
    assert excepted.figures.net_payable_usd is not None
    assert any("CLS-PER-006" in item for item in excepted.unresolved)


def test_renewal_exception_never_covers_a_loss_before_the_policy_start(lapsed):
    claim, policy = lapsed
    start = date.fromisoformat(policy["policy_start"])
    claim["incident_date"] = (start - timedelta(days=1)).isoformat()
    result = br.evaluate(claim, policy, renewal_premium_evidenced=True)
    assert result.decision == br.DENY and result.reasons[0].code == "outside_policy_period"


def test_renewal_flag_does_not_change_in_period_claims(lapsed):
    claim, policy = lapsed
    claim["incident_date"] = policy["policy_end"]
    assert br.evaluate(claim, policy, renewal_premium_evidenced=True) == br.evaluate(claim, policy)


def test_required_document_must_be_inventoried_completed_and_readable(lapsed):
    claim, policy = lapsed
    rules = br.evaluate(claim, policy)
    receipt = {"document_id": "DOC-90001", "claim_id": claim["claim_id"], "document_type": "PREMIUM_RECEIPT",
               "ocr_status": "Completed"}
    readable = [{"document_id": "DOC-90001", "content": "Renewal premium received 2024-04-20."}]

    assert not pe.required_document_available(rules, claim, readable)          # not in inventory
    claim["documents"] = claim["documents"] + [receipt]
    assert pe.required_document_available(rules, claim, readable)
    assert not pe.required_document_available(rules, claim, [{"document_id": "DOC-90001", "content": None}])
    receipt["ocr_status"] = "Pending"
    assert not pe.required_document_available(rules, claim, readable)
    receipt["ocr_status"] = "Completed"
    in_period = br.evaluate({**claim, "incident_date": policy["policy_start"]}, policy)
    assert not pe.required_document_available(in_period, claim, readable)     # no period denial


@pytest.mark.parametrize("printed", ["2024-04-20", "04/20/2024", "4/20/2024", "April 20, 2024",
                                     "Apr 20, 2024", "20 April 2024", "APRIL 20,  2024"])
def test_premium_date_is_matched_in_common_spellings(printed):
    assert pe._mentions_date(f"Premium received {printed}.", date(2024, 4, 20))


def test_a_different_date_is_not_matched():
    assert not pe._mentions_date("Premium received 2024-04-21.", date(2024, 4, 20))
