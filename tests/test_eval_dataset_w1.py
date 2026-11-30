"""Step 5.5: integrity of the 22 instructor evaluation cases and the three
reconstructed SYNTHETIC fixtures. No agents, MCP or OpenAI."""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from claimsense_eval import fixtures
from claimsense_eval.instructor_labels import INSTRUCTOR_LABELS, NOT_IN_SESSION_PACK
from claimsense_eval.loader import load_dataset, verify_manifest

DATASET = Path("evals/datasets/instructor_w1_w2.jsonl")
MANIFEST = Path("evals/datasets/manifest.json")
BUNDLE = Path("evals/fixtures/w1_reconstructed.json")
INSTRUCTOR = fixtures.load_instructor_data()
CORPUS = {c["id"] for c in INSTRUCTOR["corpus"]}
CASES = {c.case_id: c for c in load_dataset(DATASET).cases}
BUNDLE_DATA = json.loads(BUNDLE.read_text())


def test_all_22_appendix_b_cases_with_verbatim_labels():
    assert set(CASES) == set(INSTRUCTOR_LABELS)          # the loader already rejects any label change
    for case_id, (claim_id, decision, gate, net) in INSTRUCTOR_LABELS.items():
        case = CASES[case_id]
        assert case.label.source == "instructor" and case.label.instructor_approval.status == "published"
        assert (case.input.claim_id, case.expectations.decision) == (claim_id, decision)
        assert case.expectations.expected_net_payable_usd == (None if net is None else str(net))
        expected_route = {1: "SIU", 3: "TOTAL_LOSS_APPRAISER"}.get(gate) if decision == "route_specialist" else None
        assert case.expectations.specialist_route == expected_route
    assert CASES["W1-F01"].expectations.decision == "flag_review"   # known DA-1 divergence, label kept


def test_manifest_matches_dataset_and_fixtures():
    manifest = verify_manifest(MANIFEST)
    assert {"instructor_w1_w2.jsonl", "../fixtures/w1_reconstructed.json"} <= set(manifest["files"])


def test_reconstructed_fixtures_are_marked_valid_and_independently_consistent():
    assert BUNDLE_DATA["synthetic"] is True and BUNDLE_DATA["reconstructed"] is True
    fixtures.validate_bundle(BUNDLE_DATA, INSTRUCTOR)                 # ids, access vs contract §3.2, OCR rules
    claims = {c["claim_id"]: c for c in BUNDLE_DATA["claims"]}
    assert set(claims) == {INSTRUCTOR_LABELS[c][0] for c in NOT_IN_SESSION_PACK}
    policies = {p["policy_id"]: p for p in INSTRUCTOR["policies"]}
    for case_id in NOT_IN_SESSION_PACK:
        claim_id, _, _, net = INSTRUCTOR_LABELS[case_id]
        claim, policy = claims[claim_id], policies[claims[claim_id]["policy_id"]]
        assert "holder" not in claim                                   # no names (data shapes §6)
        assert "RECONSTRUCTED SYNTHETIC" in CASES[case_id].notes and "PA-FIX-1" in CASES[case_id].assumptions
        # Independent net payable (SoW: max(min(estimate, ACV) - deductible, 0)), collision losses.
        covered = min(Decimal(claim["repair_estimate_usd"]), Decimal(claim["vehicle_acv_usd"]))
        assert max(covered - Decimal(policy["collision_deductible_usd"]), 0) == Decimal(net)
        assert all(d["upload_date"] >= claim["incident_date"] for d in claim["documents"])   # invariant I-5
        assert sum(d["document_type"] == "FNOL_FORM" for d in claim["documents"]) == 1        # invariant I-8


def test_w1_f05_fixture_is_a_lapse_with_a_prior_renewal_receipt():
    claim = next(c for c in BUNDLE_DATA["claims"] if c["claim_id"] == "SYN-W1-F05")
    policy = next(p for p in INSTRUCTOR["policies"] if p["policy_id"] == claim["policy_id"])
    receipt = next(d for d in claim["documents"] if d["document_type"] == "PREMIUM_RECEIPT")
    assert date.fromisoformat(claim["incident_date"]) > date.fromisoformat(policy["policy_end"])
    text = BUNDLE_DATA["document_text"][receipt["document_id"]]
    received = text.split("received ")[1][:10]
    assert date.fromisoformat(received) < date.fromisoformat(claim["incident_date"])


def test_requirement_mappings_and_proposed_citations():
    for case_id, case in CASES.items():
        ids = {r.id for r in case.requirements}
        assert {"AC-2", "DEC-009"} <= ids
        assert ("AC-3" in ids) == case_id.startswith("W1-")
        assert set(case.expectations.expected_citations) <= CORPUS and case.expectations.expected_citations
        assert set(case.expectations.expected_citations) <= ids        # every expected clause is mapped
        instructor_cited = case_id in ("W2-D06", "W2-F06")
        assert ("PROPOSED" in case.notes) is not instructor_cited
        assert ("PA-CIT-1" in case.assumptions) is not instructor_cited


def test_categories_and_model_execution_follow_the_documented_policy():
    assert {c.category for c in CASES.values()} == {"clear", "edge"}
    for case in CASES.values():
        assert "PA-CAT-1" in case.assumptions and f"Category {case.category}" in case.notes
        if case.expectations.decision == "approve" or case.case_id in ("W1-F01", "W1-F05"):
            assert case.model_execution == "required"
        if case.expectations.decision == "route_specialist":
            assert case.model_execution == "not_required"


@pytest.mark.parametrize("case_id", sorted(INSTRUCTOR_LABELS))
def test_case_user_may_read_the_claim(case_id):
    case = CASES[case_id]
    claims = {c["claim_id"]: c for c in INSTRUCTOR["claims"] + BUNDLE_DATA["claims"]}
    assert claims[case.input.claim_id]["access"][case.input.user]["allowed"] is True
