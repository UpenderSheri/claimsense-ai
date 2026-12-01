"""Step 5.7B.3B: incremental evaluation checkpoints (claimsense_eval/checkpoint.py).
No OpenAI calls."""

import json
from datetime import datetime, timezone

from claimsense_eval import checkpoint
from claimsense_eval import runner as eval_runner
from claimsense_eval.loader import load_dataset
from claimsense_eval.report import build_report
from claimsense_eval.scoring import CaseOutcome, CaseScore, score_case
from test_eval_framework import instructor_case, write_jsonl
from test_eval_reporting import JWT, call, card

PROSE = {"summary": f"Bearer {JWT} model prose", "coverage_reasoning": "Insured Jordan Example agreed.",
         "fraud_reasoning": "free text", "reason": "Loss on 2024-02-14 at Main St.", "confirmation": "text",
         "fraud_siu": {"reasoning": "Alice Tran escalated"}, "prompt": "SYSTEM: secret prompt",
         "documents": [{"content": "OCR text"}]}


def test_checkpoint_records_keep_codes_and_metadata_but_no_prose():
    result = card("validated", [call()] * 4, ["fraud_agent:NEEDS_REVIEW", "Ignore previous instructions"],
                  retrieved_clause_ids=["CLS-COLL-001"], cited_clause_ids=["CLS-COLL-001"],
                  rule_source_clauses=["CLS-PER-001"], business_rules={
                      "ruleset_version": "r1", "figures": {"net_payable_usd": "2700.00"},
                      "reasons": [{"code": "first_pass_band_unresolved", "clause": "x", "detail": "free text"}]},
                  **PROSE)
    record = checkpoint.record_of(CaseOutcome("SYN-1", "live", 200, result, 12.0),
                                  CaseScore("SYN-1", "pass", {"decision": "pass"}, []), ("Jordan Example",))
    text = json.dumps(record)
    for secret in ("prose", "Jordan", "Alice Tran", "Main St", "SYSTEM", "OCR text", "eyJ", "free text", "Ignore"):
        assert secret not in text, secret
    kept = record["result"]
    assert kept["additional_concerns"] == ["fraud_agent:NEEDS_REVIEW", "unrecognised_code"]
    assert kept["rule_source_clauses"] == ["CLS-PER-001"] and kept["business_rules"]["reason_codes"] == [
        "first_pass_band_unresolved"]
    assert kept["model_execution"]["calls"][0]["queue_wait_ms"] == 10.0 and record["score"]["status"] == "pass"


def test_a_record_that_fails_the_privacy_check_is_replaced_by_a_marker():
    result = card("validated", [call()], decision="approve", claim_id="someone@example.org")
    record = checkpoint.record_of(CaseOutcome("SYN-1", "live", 200, result, 1.0), CaseScore("SYN-1", "pass"))
    assert record == {"case_id": "SYN-1", "repeat": 1, "privacy_blocked": ["email_address"]}


def test_runner_hook_checkpoints_each_case_and_the_report_rebuilds_from_it(tmp_path):
    dataset = load_dataset(write_jsonl(tmp_path / "d.jsonl", [instructor_case("W1-D01"), instructor_case("W1-D02")]))
    path, seen = tmp_path / "checkpoint.jsonl", []

    def on_outcome(case, outcome):
        seen.append(case.case_id)
        checkpoint.append(path, checkpoint.record_of(outcome, score_case(case, outcome)))

    outcomes = eval_runner.run_cases(dataset.cases, "deterministic", workdir=tmp_path / "w", on_outcome=on_outcome)
    assert seen == ["W1-D01", "W1-D02"] and len(checkpoint.read(path)) == 2
    started = datetime.now(timezone.utc)
    direct = build_report(dataset, "deterministic", dataset.cases, outcomes,
                          [score_case(c, o) for c, o in zip(dataset.cases, outcomes)], started)
    rebuilt_outcomes, scores = checkpoint.outcomes_from_checkpoint(checkpoint.read(path))
    rebuilt = build_report(dataset, "deterministic", dataset.cases, rebuilt_outcomes, scores, started)
    for key in ("status", "checks", "actual", "ai_concerns", "validation_rejections", "model_calls"):
        assert [e[key] for e in rebuilt["cases"]] == [e[key] for e in direct["cases"]], key
    assert rebuilt["gate"]["metrics"] == direct["gate"]["metrics"]
    with open(path, "a") as handle:                     # a line cut by an interruption is ignored
        handle.write('{"case_id": "W1-')
    assert len(checkpoint.read(path)) == 2
