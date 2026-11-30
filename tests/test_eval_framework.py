"""Step 5.4B: evaluation framework units - schema, loader, fixtures, data-source
guard, scoring and gate. No agents, MCP or OpenAI.

Cases built here are TEST INPUTS for the framework, not evaluation cases.
"""

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from claimsense_eval import fixtures
from claimsense_eval.instructor_labels import INSTRUCTOR_LABELS
from claimsense_eval.loader import DatasetError, load_dataset, verify_manifest
from claimsense_eval.schema import EvalCase, json_schema
from claimsense_eval.scoring import CaseOutcome, model_evidence_problems, score_case
from services import data_source
from services.model_config import AGENT_MODEL

INSTRUCTOR = fixtures.load_instructor_data()


def instructor_case(case_id="W1-D01", **changes):
    claim_id, decision, _gate, net = INSTRUCTOR_LABELS[case_id]
    case = {
        "case_id": case_id, "suite": "acceptance", "category": "clear",
        "requirements": [{"id": "AC-2", "source": "SoW §4"}],
        "model_execution": "not_invoked_by_design",
        "input": {"claim_id": claim_id, "user": "bob"},
        "expectations": {"decision": decision,
                         "specialist_route": "SIU" if decision == "route_specialist" else None,
                         "expected_net_payable_usd": None if net is None else str(net)},
        "label": {"source": "instructor", "reference": f"SoW App. B, {case_id}",
                  "project_approval": {"status": "not_requested"},
                  "instructor_approval": {"status": "published"}},
    }
    case.update(changes)
    return case


def synthetic_case(**changes):
    case = instructor_case()
    case.update({"case_id": "SYN-TEST-0001", "category": "boundary", "input": {"claim_id": "CLM-2024-1800", "user": "alice",
                                                   "parent_claim_id": "CLM-2024-1800",
                                                   "changed_fields": ["fraud_risk_score"]},
                 "expectations": {"decision": "route_specialist", "specialist_route": "SIU"},
                 "label": {"source": "synthetic", "reference": "DEC-009 gate 1",
                           "derivation": ["DEC-009 gate 1: fraud >= 0.70 -> SIU", "CLS-FRD-007"],
                           "project_approval": {"status": "proposed"},
                           "instructor_approval": {"status": "not_requested"}}})
    case.update(changes)
    return case


def write_jsonl(path, cases):
    path.write_text("\n".join(json.dumps(c) for c in cases) + "\n", encoding="utf-8")
    return path


# --- Schema ---------------------------------------------------------------------

def test_valid_cases_and_closed_schema():
    EvalCase.model_validate(instructor_case())
    EvalCase.model_validate(synthetic_case())
    with pytest.raises(ValidationError):
        EvalCase.model_validate({**instructor_case(), "unexpected": 1})


@pytest.mark.parametrize("mutate, message", [
    (lambda c: c["label"].update(derivation=[]), "must cite"),
    (lambda c: c["label"].update(derivation=["current implementation output"]), "implementation"),
    (lambda c: c["label"]["instructor_approval"].update(status="published"), "instructor-published"),
    (lambda c: c["input"].update(mocked={"agent_outputs": {}}), "validator suite"),
    (lambda c: c.update(suite="validator"), "scripted agent outputs"),
    (lambda c: c["expectations"].update(specialist_route=None), "specialist_route"),
    (lambda c: c["expectations"].update(http_status=403), "no decision"),
])
def test_schema_rules(mutate, message):
    case = synthetic_case()
    mutate(case)
    with pytest.raises(ValidationError, match=message):
        EvalCase.model_validate(case)


def test_validator_case_cannot_claim_model_execution():
    case = synthetic_case(suite="validator", model_execution="required")
    case["input"]["mocked"] = {"agent_outputs": {}}
    with pytest.raises(ValidationError, match="never claim real model execution"):
        EvalCase.model_validate(case)


def test_published_json_schema_matches_the_models():
    published = json.loads(Path("evals/schema/eval_case.schema.json").read_text())
    assert published == json.loads(json.dumps(json_schema(), sort_keys=True))


# --- Loader ---------------------------------------------------------------------

def test_loader_reads_cases_and_hashes_the_file(tmp_path):
    dataset = load_dataset(write_jsonl(tmp_path / "d.jsonl", [instructor_case(), synthetic_case()]))
    assert [c.case_id for c in dataset.cases] == ["W1-D01", "SYN-TEST-0001"]
    assert len(dataset.sha256) == 64


def test_every_instructor_label_round_trips_unchanged(tmp_path):
    cases = [instructor_case(cid) for cid in INSTRUCTOR_LABELS]
    assert len(load_dataset(write_jsonl(tmp_path / "d.jsonl", cases)).cases) == 22


@pytest.mark.parametrize("mutate, message", [
    (lambda c: c["expectations"].update(decision="approve", specialist_route=None), "may not be changed"),
    (lambda c: c["input"].update(claim_id="CLM-2024-1800"), "claim must be"),
    (lambda c: c["expectations"].update(expected_net_payable_usd="8701"), "Appendix B figure"),
    (lambda c: c.update(case_id="W9-X99"), "not an Appendix B case"),
])
def test_instructor_labels_cannot_be_modified(tmp_path, mutate, message):
    case = instructor_case("W1-F01")  # the known DA-1 divergence stays flag_review
    mutate(case)
    with pytest.raises(DatasetError, match=message):
        load_dataset(write_jsonl(tmp_path / "d.jsonl", [case]))


@pytest.mark.parametrize("cases, message", [
    ([instructor_case(), instructor_case()], "duplicate"),
    ([synthetic_case(input={"claim_id": "CLM-2024-1800", "user": "mallory", "parent_claim_id": "CLM-2024-1800"})],
     "unknown user"),
])
def test_loader_rejects_bad_datasets(tmp_path, cases, message):
    with pytest.raises(DatasetError, match=message):
        load_dataset(write_jsonl(tmp_path / "d.jsonl", cases))


def test_manifest_detects_changed_dataset(tmp_path):
    path = write_jsonl(tmp_path / "d.jsonl", [instructor_case()])
    (tmp_path / "manifest.json").write_text(json.dumps({"files": {"d.jsonl": "0" * 64}}))
    with pytest.raises(DatasetError, match="hash does not match"):
        verify_manifest(tmp_path / "manifest.json")


# --- Fixtures and the data-source guard -------------------------------------------

def synthetic_bundle(claim_id="SYN-FX-0001", doc_number=91001, **claim_changes):
    """SYNTHETIC test bundle: claim CLM-2024-1800 copied under a new id, with
    an FNOL (text available) and a Completed repair estimate (gate 5 passes)."""
    claim = copy.deepcopy(next(c for c in INSTRUCTOR["claims"] if c["claim_id"] == "CLM-2024-1800"))
    claim.update({"claim_id": claim_id, "holder": "Test Holder"}, **claim_changes)
    fnol, estimate = f"DOC-{doc_number}", f"DOC-{doc_number + 100}"
    claim["documents"] = [
        {"document_id": doc_id, "claim_id": claim_id, "document_type": doc_type, "description": "synthetic",
         "upload_date": claim["incident_date"], "page_count": "1", "ocr_status": "Completed",
         "uploaded_by": claim["assigned_adjuster"]}
        for doc_id, doc_type in ((fnol, "FNOL_FORM"), (estimate, "REPAIR_ESTIMATE"))]
    claim["access"] = {u: {"allowed": fixtures.contract_allows(v["group"], u, claim), "reason": "synthetic"}
                       for u, v in INSTRUCTOR["users"].items()}
    return {"bundle_id": "test", "synthetic": True, "claims": [claim], "policies": [],
            "document_text": {fnol: f"Loss on {claim['incident_date']}."}}


def test_valid_bundle_builds_a_merged_dataset_without_touching_instructor_data(tmp_path):
    before = fixtures.INSTRUCTOR_DATA.read_bytes()
    data_file, text_dir = fixtures.build_eval_data([synthetic_bundle()], tmp_path)
    merged = json.loads(data_file.read_text())
    assert "SYN-FX-0001" in {c["claim_id"] for c in merged["claims"]}
    assert len(merged["claims"]) == len(INSTRUCTOR["claims"]) + 1
    assert (text_dir / "SYN-FX-0001" / "DOC-91001.txt").read_text().startswith("Loss on")
    assert fixtures.INSTRUCTOR_DATA.read_bytes() == before


@pytest.mark.parametrize("mutate, message", [
    (lambda b: b.update(synthetic=False), "marked"),
    (lambda b: b["claims"][0].update(claim_id="CLM-2024-1800"), "already exists"),
    (lambda b: b["claims"][0]["access"]["alice"].update(allowed=False), "contract §3.2"),
    (lambda b: b["claims"][0]["access"].pop("eve"), "every user"),
    (lambda b: b["claims"][0]["documents"][0].update(ocr_status="Pending"), "not Completed"),
    (lambda b: b["claims"][0]["documents"][0].update(document_id="DOC-00001"), "reused"),
    (lambda b: b["claims"][0].update(policy_id="POL-XXX-00000"), "unknown policy"),
])
def test_invalid_bundles_are_rejected(mutate, message):
    bundle = synthetic_bundle()
    mutate(bundle)
    with pytest.raises(fixtures.FixtureError, match=message):
        fixtures.validate_bundle(bundle, INSTRUCTOR)


def test_data_override_is_refused_outside_evaluation_mode_and_on_lambda(monkeypatch, tmp_path):
    default = Path("default.json")
    monkeypatch.delenv(data_source.EVAL_MODE_ENV, raising=False)
    assert data_source.data_file(default) == default
    monkeypatch.setenv(data_source.DATA_FILE_ENV, str(tmp_path / "x.json"))
    with pytest.raises(data_source.DataSourceError, match="only allowed"):
        data_source.data_file(default)
    monkeypatch.setenv(data_source.EVAL_MODE_ENV, "1")
    assert data_source.data_file(default) == tmp_path / "x.json"
    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "claimsense-mcp")
    with pytest.raises(data_source.DataSourceError, match="Lambda"):
        data_source.data_file(default)


def test_rbac_and_mcp_server_read_the_override(monkeypatch, tmp_path):
    import mcp_server.server as server
    from services.rbac import check_claim_access
    data_file, text_dir = fixtures.build_eval_data([synthetic_bundle()], tmp_path)
    with fixtures.environment(fixtures.eval_data_environment(data_file, text_dir)):
        assert check_claim_access("alice", "SYN-FX-0001").allowed is True
        assert check_claim_access("david", "SYN-FX-0001").allowed is False
        docs = server._read_documents("SYN-FX-0001")
    assert docs["documents"][0]["content"].startswith("Loss on")
    assert check_claim_access("alice", "SYN-FX-0001").allowed is False  # override gone after the run


# --- Scoring and model evidence -----------------------------------------------------

def live_result(**changes):
    call = {"agent": "a", "requested_model": AGENT_MODEL, "status": "completed",
            "response_ids": ["resp_1"], "input_tokens": 100, "output_tokens": 20}
    result = {"decision": "approve", "specialist_route": None, "ai_analysis_status": "validated",
              "human_review_required": True, "confirmation": __import__(
                  "services.recommendation_policy", fromlist=["x"]).CONFIRMATION_LINE,
              "cited_clause_ids": ["CLS-COLL-001"], "retrieved_clause_ids": ["CLS-COLL-001"],
              "requires_senior_confirmation": False, "senior_confirmation_reasons": [],
              "business_rules": {"figures": {"net_payable_usd": "2700.00"}},
              "model_execution": {"calls": [call]}}
    result.update(changes)
    return result


@pytest.mark.parametrize("change, problem", [
    ({"model_execution": {"calls": []}}, "no_model_calls"),
    ({"model_execution": {"calls": [{"agent": "a", "requested_model": AGENT_MODEL, "status": "completed",
                                     "response_ids": [], "input_tokens": None, "output_tokens": None}]}},
     "no_response_id:a"),
    ({"ai_analysis_status": "failed"}, "rule_fallback:failed"),
    ({"model_execution": {"calls": [{"agent": "a", "requested_model": "gpt-4o-mini", "status": "completed",
                                     "response_ids": ["r"], "input_tokens": 1, "output_tokens": 1}]}},
     "unexpected_model:a"),
])
def test_model_evidence_problems(change, problem):
    assert model_evidence_problems(live_result()) == []
    assert problem in model_evidence_problems(live_result(**change))


def approve_case(model_execution="required"):
    case = instructor_case("W1-A01", model_execution=model_execution)
    return EvalCase.model_validate(case)


@pytest.mark.parametrize("mode", ["deterministic", "mocked"])
def test_model_required_case_is_never_passed_without_a_live_run(mode):
    score = score_case(approve_case(), CaseOutcome("W1-A01", mode, 200, live_result(), 10.0))
    assert score.status == "inconclusive"
    assert score.reasons[0] == f"model_required_but_{mode}_mode"


def test_live_case_passes_only_with_evidence_and_no_fallback():
    case = approve_case()
    assert score_case(case, CaseOutcome("W1-A01", "live", 200, live_result(), 10.0)).status == "pass"
    fallback = score_case(case, CaseOutcome("W1-A01", "live", 200, live_result(ai_analysis_status="failed"), 1.0))
    assert fallback.status == "inconclusive" and "rule_fallback:failed" in fallback.reasons


def test_scoring_detects_false_approve_figures_and_citations():
    case = EvalCase.model_validate(instructor_case("W1-F01", model_execution="not_required"))
    result = live_result(decision="approve", cited_clause_ids=["CLS-TL-005"],
                         business_rules={"figures": {"net_payable_usd": "8000.00"}})
    score = score_case(case, CaseOutcome("W1-F01", "deterministic", 200, result, 1.0))
    assert score.status == "fail"
    assert {"decision_failed", "false_approve_failed", "net_payable_failed",
            "citations_within_retrieval_failed"} <= set(score.reasons)
