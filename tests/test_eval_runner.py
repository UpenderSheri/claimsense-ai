"""Step 5.4B: the evaluation runner end to end (FastAPI endpoint, JWT, RBAC,
local MCP v2 server over stdio) and the workflow's execution evidence.
Deterministic and mocked modes only: no OpenAI calls.

Cases and fixtures built here are TEST INPUTS for the framework, not
evaluation cases.
"""

import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from claimsense_agents.document_reader_agent import document_reader_agent
from claimsense_eval import runner as eval_runner
from claimsense_eval.loader import load_dataset
from claimsense_eval.report import build_report, write_report
from claimsense_eval.scoring import score_case
from services.access_audit import CONTRACT_VERSION
from services.model_config import AGENT_MODEL
from test_eval_framework import instructor_case, synthetic_bundle, write_jsonl
from test_workflow_business_rules import CLAUSES, ELIGIBLE_ID, clean_outputs, record

DATE = "2024-02-14"  # incident date of CLM-2024-1800, copied into the synthetic claim


def label(derivation):
    return {"source": "synthetic", "reference": derivation[0], "derivation": derivation,
            "project_approval": {"status": "proposed"}, "instructor_approval": {"status": "not_requested"}}


def synthetic(case_id, **fields):
    base = {"case_id": case_id, "suite": "acceptance", "category": "boundary",
            "requirements": [{"id": "DEC-009", "source": "SoW App. A"}], "model_execution": "not_required"}
    base.update(fields)
    return base


@pytest.fixture
def bundle_file(tmp_path):
    siu = synthetic_bundle(claim_id="SYN-FX-0002", doc_number=91002, fraud_risk_score="0.75")
    clean = synthetic_bundle()
    bundle = {"bundle_id": "runner-test", "synthetic": True, "policies": [],
              "claims": clean["claims"] + siu["claims"], "document_text": {**clean["document_text"],
                                                                            **siu["document_text"]}}
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(bundle))
    return str(path)


def scripted_outputs(readable=("DOC-91001",)):
    """Scripted (validator-suite) outputs; the Reader affirms the account and damage citing the
    fixture's readable FNOL (Step 5.7B.4L)."""
    outputs = {name: output.model_dump() for name, output in clean_outputs(DATE).items()}
    for field_name in ("incident_account", "damage_evidence"):          # Step 5.7B.4M: both assessments
        outputs[document_reader_agent.name][field_name]["supporting_document_ids"] = list(readable)
    return outputs


@pytest.fixture
def dataset(tmp_path, bundle_file):
    cases = [
        instructor_case("W1-D01"),                                       # Liability Only deny, no agents
        instructor_case("W1-R01", model_execution="not_required"),       # SIU route by rules
        instructor_case("W1-A01", model_execution="required",            # needs the model
                        input={"claim_id": "CLM-2024-1800", "user": "alice"}),
        synthetic("SYN-SEC-0001", category="security",                   # AC-5: alice is refused
                  input={"claim_id": "CLM-2024-2019", "user": "alice"},
                  expectations={"http_status": 403}, label=label(["SoW AC-5: Alice 403"])),
        synthetic("SYN-BND-0001", input={"claim_id": "SYN-FX-0002", "user": "alice", "fixture_bundle": bundle_file,
                                         "parent_claim_id": "CLM-2024-1800", "changed_fields": ["fraud_risk_score"]},
                  expectations={"decision": "route_specialist", "specialist_route": "SIU"},
                  label=label(["DEC-009 gate 1: fraud >= 0.70 -> SIU", "CLS-FRD-007"])),
        synthetic("SYN-VAL-0001", suite="validator", category="other",   # scripted agents, never acceptance
                  input={"claim_id": "SYN-FX-0001", "user": "alice", "fixture_bundle": bundle_file,
                         "parent_claim_id": "CLM-2024-1800",
                         "mocked": {"agent_outputs": scripted_outputs(), "retrieved_clause_ids": ["CLS-COLL-001"]}},
                  expectations={"decision": "approve"}, label=label(["DA-1 (ADR-016)"])),
    ]
    return load_dataset(write_jsonl(tmp_path / "cases.jsonl", cases))


def run_and_report(dataset, mode, tmp_path):
    from datetime import datetime, timezone
    started = datetime.now(timezone.utc)
    outcomes = eval_runner.run_cases(dataset.cases, mode, workdir=tmp_path / "work")
    by_id = {o.case_id: o for o in outcomes}
    scores = [score_case(c, by_id[c.case_id]) for c in dataset.cases]
    report = build_report(dataset, mode, dataset.cases, outcomes, scores, started)
    return report, {e["case_id"]: e for e in report["cases"]}


def test_deterministic_run_through_api_rbac_and_local_mcp(dataset, tmp_path):
    report, cases = run_and_report(dataset, "deterministic", tmp_path)

    assert cases["W1-D01"]["status"] == "pass" and cases["W1-D01"]["actual"]["decision"] == "deny"
    assert cases["W1-R01"]["status"] == "pass" and cases["W1-R01"]["actual"]["specialist_route"] == "SIU"
    assert cases["W1-A01"]["status"] == "inconclusive"
    assert cases["W1-A01"]["reasons"][0] == "model_required_but_deterministic_mode"
    assert cases["SYN-SEC-0001"]["status"] == "pass" and cases["SYN-SEC-0001"]["actual"]["http_status"] == 403
    assert cases["SYN-BND-0001"]["status"] == "pass"           # synthetic fixture served by the MCP server
    assert cases["SYN-VAL-0001"]["status"] == "fail"            # validator case without its scripts
    assert report["run"]["mcp_contract_versions"] == [CONTRACT_VERSION]
    assert report["gate"]["verdict"] == "invalid_for_gate"
    assert "NOT A LIVE MODEL EVALUATION" in report["banner"]

    audit = eval_runner.read_audit(tmp_path / "work")
    mcp_users = {(r["user_id"], r["resource_id"]) for r in audit if r["event"] == "mcp_call"}
    assert ("alice", "SYN-FX-0002") in mcp_users                 # JWT verified inside MCP for the case user
    assert ("alice", "CLM-2024-2019") not in mcp_users           # refused before MCP (AC-5)


def test_mocked_mode_scripts_only_validator_cases_and_never_proves_a_model(dataset, tmp_path):
    report, cases = run_and_report(dataset, "mocked", tmp_path)

    validator = cases["SYN-VAL-0001"]
    assert validator["status"] == "pass", (validator["actual"], validator["reasons"], validator["validator_violations"])
    assert validator["actual"]["decision"] == "approve"
    assert cases["SYN-VAL-0001"]["model_calls"] == 4 and cases["SYN-VAL-0001"]["response_ids"] == 0
    assert cases["SYN-VAL-0001"]["retrieved_clause_ids"] == ["CLS-COLL-001"]
    assert cases["W1-A01"]["status"] == "inconclusive"          # mocked never satisfies "required"
    assert report["gate"]["verdict"] == "invalid_for_gate"
    assert report["gate"]["validator_cases_excluded"] == 1


def test_report_files_hold_no_tokens_or_document_text(dataset, tmp_path):
    report, _ = run_and_report(dataset, "deterministic", tmp_path)
    json_path, md_path = write_report(report, tmp_path / "out")
    text = json_path.read_text() + md_path.read_text()
    assert "eyJ" not in text and "Loss on" not in text
    assert report["run"]["model_config"]["agent_model"] == AGENT_MODEL
    assert report["run"]["git"]["sha"] and "dataset" in report["run"]


def test_live_mode_requires_explicit_permission_and_a_key(dataset, monkeypatch):
    with pytest.raises(eval_runner.RunnerError, match="allow_live"):
        eval_runner.run_cases(dataset.cases, "live")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(eval_runner.RunnerError, match="OPENAI_API_KEY"):
        eval_runner.run_cases(dataset.cases, "live", allow_live=True)


# --- Workflow execution evidence (production instrumentation) ------------------------

def run_workflow(run_sync, tmp_path, monkeypatch):
    from claimsense_agents.run_claim_workflow import run_claim_workflow
    claim, policy = record(ELIGIBLE_ID)
    documents = [{"document_id": "DOC-TEST", "content": f"Loss on {claim['incident_date']}."}]
    monkeypatch.setattr("services.audit_logger.AUDIT_FILE", tmp_path / "claim_audit.jsonl")
    with patch("claimsense_agents.run_claim_workflow.get_claim_data", new_callable=AsyncMock,
               return_value={"claim": claim, "policy": policy, "documents": documents,
                             "contract_version": CONTRACT_VERSION}), \
         patch("claimsense_agents.run_claim_workflow.Runner.run_sync", side_effect=run_sync), \
         patch("claimsense_agents.run_claim_workflow.search_policy", return_value=[dict(c) for c in CLAUSES]):
        return run_claim_workflow(ELIGIBLE_ID)


def test_workflow_records_model_evidence_retrieval_and_contract(tmp_path, monkeypatch):
    outputs = clean_outputs(DATE)

    def run_sync(agent, _prompt):
        usage = SimpleNamespace(input_tokens=120, output_tokens=30)
        return SimpleNamespace(final_output=outputs[agent.name],
                               raw_responses=[SimpleNamespace(response_id=f"resp_{agent.name[:5]}", usage=usage)])

    result = run_workflow(run_sync, tmp_path, monkeypatch)
    calls = result["model_execution"]["calls"]
    assert [c["status"] for c in calls] == ["completed"] * 4
    assert all(c["requested_model"] == AGENT_MODEL and c["response_ids"] and c["input_tokens"] == 120
               and c["output_tokens"] == 30 and c["latency_ms"] is not None for c in calls)
    assert result["retrieved_clause_ids"] == ["CLS-COLL-001", "CLS-PER-006"]
    assert result["mcp_contract_version"] == CONTRACT_VERSION


def test_workflow_keeps_evidence_of_a_failed_call(tmp_path, monkeypatch):
    outputs = clean_outputs(DATE)

    def run_sync(agent, _prompt):
        if "Coverage" in agent.name:
            raise RuntimeError("model unavailable")
        return SimpleNamespace(final_output=outputs[agent.name], raw_responses=[])

    result = run_workflow(run_sync, tmp_path, monkeypatch)
    assert [c["status"] for c in result["model_execution"]["calls"]] == ["completed", "failed"]
    assert result["model_execution"]["calls"][0]["response_ids"] == []   # no fake ids from doubles
    assert result["engine"] == "rules" and result["decision"] == "flag_review"


def test_command_line_writes_a_report(tmp_path):
    from claimsense_eval.__main__ import main
    path = write_jsonl(tmp_path / "one.jsonl", [instructor_case("W1-D01")])
    assert main(["--dataset", str(path), "--mode", "deterministic", "--out", str(tmp_path / "out")]) == 0
    report = json.loads((tmp_path / "out" / "report.json").read_text())
    assert report["cases"][0]["status"] == "pass" and report["gate"]["verdict"] == "invalid_for_gate"
    assert main(["--dataset", str(path), "--mode", "live", "--out", str(tmp_path / "x")]) == 2  # no --allow-live


# --- Step 5.9 (ADR-033): the daily cost brake never blocks an evaluation --------------

def test_runner_sends_more_than_25_recommendations_for_one_user_without_429(tmp_path, monkeypatch):
    """Release run 47357572000 failed: the production quota (25 per user per day)
    returned 429 to the evaluation (alice made 64 requests). The runner now gives its
    own isolated app a quota of cases x repeats, scoped to the run."""
    from services import quota

    monkeypatch.setenv(quota.QUOTA_ENV, "25")                      # the deployment value at the time
    cases = [c for c in load_dataset("evals/datasets/acceptance_150.jsonl").cases
             if c.input.user == "alice" and c.expectations.http_status == 200][:30]
    assert len(cases) == 30 > quota.daily_limit()

    outcomes = eval_runner.run_cases(cases, "deterministic", workdir=tmp_path / "work")

    statuses = [o.http_status for o in outcomes]
    assert 429 not in statuses and statuses == [200] * 30
    # Nothing carries over: the variable is restored and the counters are reset.
    assert os.environ[quota.QUOTA_ENV] == "25"
    assert quota.usage("alice") == (0, 25)


def test_an_administrator_setting_never_limits_an_evaluation(tmp_path, monkeypatch):
    """Step 11.5: a stored administrator limit (SSM) must not override the run's quota."""
    from services import quota, quota_settings

    class FakeSSM:
        class exceptions:
            class ParameterNotFound(Exception):
                pass

        def get_parameter(self, Name):
            return {"Parameter": {"Name": Name, "Value": "1"}}       # an administrator set 1 per day

    monkeypatch.setenv(quota_settings.PARAMETER_ENV, "/claimsense/app/daily-recommendation-quota")
    monkeypatch.setattr(quota_settings, "_ssm", FakeSSM)               # survives quota.reset()
    assert quota.daily_limit() == 1
    cases = [c for c in load_dataset("evals/datasets/acceptance_150.jsonl").cases
             if c.input.user == "alice" and c.expectations.http_status == 200][:3]
    outcomes = eval_runner.run_cases(cases, "deterministic", workdir=tmp_path / "work")
    assert [o.http_status for o in outcomes] == [200] * 3
    assert os.environ[quota_settings.PARAMETER_ENV]                  # restored afterwards


def test_runner_quota_is_exactly_the_run_size_and_only_during_the_run(tmp_path, monkeypatch):
    from services import quota

    monkeypatch.setenv(quota.QUOTA_ENV, "7")                       # e.g. a deployment value
    seen = []
    real = quota.try_consume

    def spy(user_id):
        seen.append(quota.daily_limit())
        return real(user_id)

    monkeypatch.setattr(quota, "try_consume", spy)
    cases = [c for c in load_dataset("evals/datasets/acceptance_150.jsonl").cases
             if c.input.user == "alice" and c.expectations.http_status == 200][:3]
    eval_runner.run_cases(cases, "deterministic", workdir=tmp_path / "work", repeats=2)
    assert seen == [6] * 6                                          # cases x repeats
    assert os.environ[quota.QUOTA_ENV] == "7"                       # restored afterwards
