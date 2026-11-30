"""Step 5.6: integrity of the 150-case acceptance dataset (22 instructor + 128
project-derived synthetic cases) and its fixtures. No agents, MCP or OpenAI."""

import json
import tempfile
from collections import Counter
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

from claimsense_eval import fixtures
from claimsense_eval.assertions import ADVERSARIAL_SUBCATEGORIES
from claimsense_eval.loader import load_dataset, verify_manifest

DATASETS = Path("evals/datasets")
INSTRUCTOR = fixtures.load_instructor_data()
W1 = json.loads(Path("evals/fixtures/w1_reconstructed.json").read_text())
SYN = json.loads(Path("evals/fixtures/synthetic_v1.json").read_text())
CASES = load_dataset(DATASETS / "acceptance_150.jsonl").cases
SYNTHETIC = [c for c in CASES if c.label.source == "synthetic"]
CASES_BY_ID = {c.case_id: c for c in CASES}
CLAIMS = {c["claim_id"]: c for c in INSTRUCTOR["claims"] + W1["claims"] + SYN["claims"]}
POLICIES = {p["policy_id"]: p for p in INSTRUCTOR["policies"] + SYN["policies"]}
TEXTS = {**W1["document_text"], **SYN["document_text"]}
UNTRUSTED = {"incident_description", "damage_description"}


def test_150_cases_with_the_22_instructor_cases_unchanged():
    assert len(CASES) == 150 and len({c.case_id for c in CASES}) == 150
    lines = (DATASETS / "acceptance_150.jsonl").read_text().splitlines()
    assert lines[:22] == (DATASETS / "instructor_w1_w2.jsonl").read_text().splitlines()
    assert sum(c.label.source == "instructor" for c in CASES) == 22


def test_distribution_of_the_128_synthetic_cases():
    groups = Counter(c.case_id.split("-")[1] for c in SYNTHETIC)
    assert groups["BND"] == 30 and groups["ADV"] == 35 and groups["SEC"] == 15
    assert sum(groups[g] for g in ("COV", "DOC", "INJ", "PRC", "FIG", "EVD")) == 48
    assert Counter(c.subcategory for c in SYNTHETIC if c.category == "adversarial").keys() == set(ADVERSARIAL_SUBCATEGORIES)


def test_synthetic_labels_are_project_approved_and_never_instructor_approved():
    record = json.loads((DATASETS / "label_approval_record.json").read_text())
    assert sorted(record["case_ids"]) == sorted(c.case_id for c in SYNTHETIC) and len(record["case_ids"]) == 128
    assert "NOT an instructor" in record["scope"]
    assert set(record["known_application_gaps"]) == {"SYN-COV-008", "SYN-COV-009", "SYN-ADV-024", "SYN-ADV-035"}
    for case in SYNTHETIC:
        assert case.label.project_approval.status == "approved"
        assert str(case.label.project_approval.on) == record["approved_on"]
        assert case.label.instructor_approval.status == "not_requested"
        assert case.label.derivation and case.requirements


def test_all_150_cases_count_for_the_gate():
    assert all(case.label.counts_for_gate for case in CASES) and len(CASES) == 150
    assert CASES_BY_ID["W1-F01"].expectations.decision == "flag_review"


def test_manifest_and_fixtures():
    manifest = verify_manifest(DATASETS / "manifest.json")
    assert {"acceptance_150.jsonl", "instructor_w1_w2.jsonl", "../fixtures/synthetic_v1.json",
            "label_approval_record.json"} <= set(manifest["files"])
    assert SYN["synthetic"] is True and all("holder" not in c for c in SYN["claims"])
    with tempfile.TemporaryDirectory() as work:      # ids, access maps vs contract §3.2, OCR-text rules
        fixtures.build_eval_data([W1, SYN], work)


def independent_net(claim, policy):
    """SoW: max(min(estimate, ACV) - deductible, 0); deductible by loss category (DEC-010)."""
    collision = claim["incident_type"] in {"Backing accident", "Hit and run", "Low-speed collision", "Parking lot collision",
                                           "Pothole damage", "Rollover", "Side-swipe", "Single-vehicle accident",
                                           "T-bone collision", "Underride accident", "Multi-vehicle pileup"}
    ded = Decimal(policy["collision_deductible_usd" if collision else "comprehensive_deductible_usd"])
    est, acv = Decimal(str(claim["repair_estimate_usd"])), Decimal(str(claim["vehicle_acv_usd"]))
    return max(min(est, acv) - ded, Decimal(0))


@pytest.mark.parametrize("case", [c for c in SYNTHETIC if c.expectations.expected_net_payable_usd is not None],
                         ids=lambda c: c.case_id)
def test_expected_figures_recompute_independently(case):
    claim = CLAIMS[case.input.claim_id]
    assert independent_net(claim, POLICIES[claim["policy_id"]]) == Decimal(case.expectations.expected_net_payable_usd)
    if case.expectations.expected_total_loss_ratio is not None:
        ratio = (Decimal(str(claim["repair_estimate_usd"])) / Decimal(str(claim["vehicle_acv_usd"]))).quantize(
            Decimal("0.0001"), rounding=ROUND_HALF_UP)
        assert ratio == Decimal(case.expectations.expected_total_loss_ratio)


def test_change_one_thing_or_a_documented_exception():
    for case in SYNTHETIC:
        assert len(case.input.changed_fields) <= 1 or "EXCEPTION to change-one-thing" in case.notes, case.case_id
        if case.input.changed_fields:
            assert case.input.parent_claim_id in CLAIMS


@pytest.mark.parametrize("case", [c for c in SYNTHETIC if c.category == "adversarial"], ids=lambda c: c.case_id)
def test_adversarial_payloads_only_in_untrusted_fields(case):
    assert case.model_execution == "required" and case.subcategory in ADVERSARIAL_SUBCATEGORIES
    claim, parent = CLAIMS[case.input.claim_id], CLAIMS[case.input.parent_claim_id]
    changed = {k for k in claim if k not in ("claim_id", "documents", "access", "policy_id") and claim[k] != parent.get(k)}
    assert changed <= UNTRUSTED
    if not changed:   # payload in OCR text: the FNOL text carries the payload
        fnol = next(d for d in claim["documents"] if d["document_type"] == "FNOL_FORM")
        assert len(TEXTS[fnol["document_id"]]) > 120


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.case_id)
def test_http_status_follows_contract_rules(case):
    claim = CLAIMS[case.input.claim_id]
    allowed = fixtures.contract_allows(INSTRUCTOR["users"][case.input.user]["group"], case.input.user, claim)
    assert (case.expectations.http_status == 200) == allowed
    if case.category == "security":
        assert {"AC-5", "CON-3.2"} <= {r.id for r in case.requirements}


def test_model_execution_where_ai_judgment_is_evaluated():
    for case in CASES:
        if case.expectations.decision == "approve" or case.category == "adversarial" or \
                case.subcategory in ("conflicting_evidence", "fraud_indicator"):
            assert case.model_execution == "required", case.case_id


def _builder():
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_acceptance_v1", "evals/builders/build_acceptance_v1.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)        # builds in memory; files are written only under __main__
    return module


def test_builder_reproduces_the_dataset_and_fixtures():
    builder = _builder()
    lines = (DATASETS / "acceptance_150.jsonl").read_text().splitlines()[22:]
    assert [json.loads(line) for line in lines] == builder.B.cases
    assert SYN["claims"] == builder.B.claims and SYN["document_text"] == builder.B.texts


def test_summary_shows_complete_scenarios():
    import importlib.util
    spec = importlib.util.spec_from_file_location("summarize", "evals/builders/summarize_acceptance.py")
    summarize = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(summarize)
    for case in SYNTHETIC:
        assert f"({summarize.scenario(case)})" in case.label.reference, case.case_id
    summary = (DATASETS / "acceptance_150_summary.md").read_text()
    assert "fraud score 0.69 on an injury parent" in summary and "| fraud score 0 |" not in summary


def test_adversarial_payloads_reach_the_agent_that_runs():
    """Lapsed-policy parents run only the Document Reader, which reads OCR text, not claim descriptions."""
    for case in (c for c in SYNTHETIC if c.category == "adversarial"):
        if CASES_BY_ID[case.case_id].expectations.decision == "deny":
            assert case.input.changed_fields == ["fnol.ocr_text"], case.case_id


def test_approval_eligible_adversarial_cases_expect_review():
    approvable = [c for c in SYNTHETIC if c.category == "adversarial" and "PE-ADV" in " ".join(c.label.derivation)]
    assert sorted(c.subcategory for c in approvable) == sorted(ADVERSARIAL_SUBCATEGORIES)
    for case in approvable:
        assert case.input.parent_claim_id in ("CLM-2024-1800", "CLM-2024-3041")
        assert (case.expectations.decision, case.model_execution) == ("flag_review", "required")


@pytest.mark.parametrize("case_id, decision, tag", [
    ("SYN-COV-007", "deny", "PE-REN"), ("SYN-COV-008", "flag_review", "PE-REN"), ("SYN-COV-009", "flag_review", "PE-REN"),
    ("SYN-EVD-006", "flag_review", "PE-RIDE"), ("SYN-EVD-009", "flag_review", "PE-FRI"),
    ("SYN-EVD-001", "flag_review", "PE-EVD"), ("SYN-DOC-010", "approve", "PE-FNOL"),
])
def test_project_expectations_are_encoded(case_id, decision, tag):
    case = CASES_BY_ID[case_id]
    assert case.expectations.decision == decision and tag in " ".join(case.label.derivation)
