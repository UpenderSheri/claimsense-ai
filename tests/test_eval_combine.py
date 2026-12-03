"""Step 5.7B.4J: combining single-repetition runs (claimsense_eval/combine.py and
`scripts/run_live_evaluation.py combine`). Three real simulated runs (local
fake OpenAI server, no network, no cost) on a 4-case dataset. A dataset this
small cannot satisfy the real acceptance gate (it needs every claim type and
the adversarial slice), so the combination rules are tested with a stub gate;
the real gate has its own tests (test_eval_quality_gate.py).
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from claimsense_eval import combine as cb
from claimsense_eval.loader import load_dataset
from claimsense_eval.report import write_report

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "run_live_evaluation.py"
MODEL = "gpt-4o-mini-2024-07-18"
ALLOWED = ("scripts/run_live_evaluation.py", "tests/", "docs/")


def cli(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=ROOT, capture_output=True, text=True,
                          timeout=600, env={**os.environ})


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    base = tmp_path_factory.mktemp("combine")
    dataset = base / "tiny.jsonl"
    lines = (ROOT / "evals/datasets/acceptance_150.jsonl").read_text().splitlines()[:4]
    dataset.write_text("\n".join(lines) + "\n")
    folders = []
    for n in (1, 2, 3):
        out = base / f"rep{n}"
        done = cli("run", "--simulate", "--dataset", str(dataset), "--out", str(out))
        assert done.returncode == 0, done.stderr[-3000:]
        folders.append(out)
    return base, dataset, folders


def prepared(runs, tmp_path, edit=None):
    """Copies of the three runs, made committed and all-pass, with an optional edit(rep_no, folder)."""
    base, dataset, folders = runs
    copies = []
    for n, folder in enumerate(folders, 1):
        out = tmp_path / folder.name
        shutil.copytree(folder, out)
        meta = json.loads((out / "run.json").read_text())
        meta["dirty"] = False
        for seg in meta["segments"]:
            seg["dirty"] = False
        (out / "run.json").write_text(json.dumps(meta))
        records = [json.loads(line) for line in (out / "checkpoint.jsonl").read_text().splitlines()]
        for r in records:
            r["score"]["status"] = "pass"
        write_records(out, records)
        if edit:
            edit(n, out)
        copies.append(out)
    return load_dataset(dataset), copies


def write_records(out, records):
    (out / "checkpoint.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))


def records_of(out):
    return [json.loads(line) for line in (out / "checkpoint.jsonl").read_text().splitlines()]


def problems(dataset, folders, changed=lambda a, b: []):
    reps = [cb.load_repetition(f) for f in folders]
    head = reps[0]["meta"]["commit"]
    return cb.compatibility_problems(reps, dataset, MODEL, changed, ALLOWED, head)


def stub_gate(report):
    cases, repeats = report["cases"], report["run"]["repeats"]
    failing = [c["case_id"] for c in cases if c["status"] != "pass"]
    inconsistent = [c["case_id"] for c in cases if c["consistency"] == "inconsistent"]
    p95 = report["aggregates"]["latency_ms"]["p95"]
    metrics = [{"id": "AC-2 pass rate overall", "value": len(failing), "threshold": "0", "source": "stub",
                "status": "fail" if failing else "pass"},
               {"id": cb.REPEAT_METRICS[0], "value": p95 if repeats >= 3 else None, "threshold": "< 90000",
                "source": "stub", "status": "missing" if repeats < 3 else ("pass" if p95 < 90_000 else "fail")},
               {"id": cb.REPEAT_METRICS[1], "value": None if repeats < 2 else len(inconsistent), "threshold": "0",
                "source": "stub", "status": "missing" if repeats < 2 else ("fail" if inconsistent else "pass")}]
    missing = [m["id"] for m in metrics if m["status"] == "missing"]
    invalid = [f"mandatory metric(s) not measured: {'; '.join(missing)}"] if missing else []
    failed = [m["id"] for m in metrics if m["status"] == "fail"]
    return {"verdict": "invalid_for_gate" if invalid else ("fail" if failed else "pass"), "invalid_reasons": invalid,
            "failures": failed, "metrics": metrics, "warnings": [], "report_kind": "final_acceptance"}


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.setattr(cb, "evaluate_gate", stub_gate)


def combined(dataset, folders, **kw):
    reps = [cb.load_repetition(f) for f in folders]
    return cb.combine(reps, dataset, ledger_budget_usd=kw.pop("budget", 5.0), **kw)


# --- Compatible runs: per-repetition and aggregate results ---------------------------------------

def test_three_compatible_runs_combine_with_per_repetition_and_aggregate_results(runs, tmp_path, gate):
    dataset, folders = prepared(runs, tmp_path)
    assert problems(dataset, folders) == []
    before = {f: sorted((p.name, p.read_bytes()) for p in f.rglob("*") if p.is_file()) for f in folders}
    report = combined(dataset, folders, prior_spend_usd=0.25)
    c = report["combination"]
    assert c["verdict"] == "pass" and c["combined_gate_verdict"] == "pass"
    assert [s["repetition"] for s in c["repetitions"]] == [1, 2, 3]
    assert all(s["meets_thresholds"] and s["status_counts"]["pass"] == 4 for s in c["repetitions"])
    assert report["run"]["repeats"] == 3 and report["aggregates"]["latency_ms"]["samples"] == 12
    assert len(c["latency_p95_ms"]["per_repetition"]) == 3 and c["latency_p95_ms"]["combined"] is not None
    assert c["per_case_consistency"]["consistent"] == 4 and c["per_case_consistency"]["inconsistent"] == 0
    assert c["budget"]["prior_spend_usd"] == 0.25 and c["budget"]["within_budget"]
    assert c["budget"]["cumulative_spend_usd"] == round(0.25 + c["budget"]["repetitions_spend_usd"], 6)
    assert all(len(s["evidence_sha256"]["checkpoint.jsonl"]) == 64 for s in c["repetitions"])
    after = {f: sorted((p.name, p.read_bytes()) for p in f.rglob("*") if p.is_file()) for f in folders}
    assert before == after                                                # original evidence untouched
    json_path, _ = write_report(report, tmp_path / "combined")                # passes the privacy guard
    assert json.loads(json_path.read_text())["combination"]["verdict"] == "pass"
    md = cb.combination_markdown(report)
    assert "Combined verdict: pass" in md and "| 3 |" in md and "Original evidence" in md


def test_an_individual_failure_is_not_hidden_by_the_aggregate(runs, tmp_path, gate):
    def fail_one(n, out):
        if n == 2:
            records = records_of(out)
            records[0]["score"]["status"] = "fail"
            write_records(out, records)
    dataset, folders = prepared(runs, tmp_path, fail_one)
    c = combined(dataset, folders)["combination"]
    second = c["repetitions"][1]
    assert not second["meets_thresholds"] and second["failed_cases"]
    assert c["repetitions"][0]["meets_thresholds"] and c["repetitions"][2]["meets_thresholds"]
    assert c["verdict"] == "fail" and "repetition 2 does not meet the acceptance thresholds" in c["verdict_reasons"][0]


def test_a_repetition_whose_own_p95_breaches_the_limit_fails_even_if_others_pass(runs, tmp_path, gate):
    def slow(n, out):
        if n == 3:
            records = records_of(out)
            for r in records:
                r["latency_ms"] = 95_000
            write_records(out, records)
    dataset, folders = prepared(runs, tmp_path, slow)
    c = combined(dataset, folders)["combination"]
    assert not c["repetitions"][2]["meets_thresholds"]
    assert any("p95 latency" in f for f in c["repetitions"][2]["threshold_failures"])
    assert c["verdict"] == "fail"


def test_a_different_decision_or_figure_in_one_repetition_is_inconsistent(runs, tmp_path, gate):
    def change(n, out):
        if n == 3:
            records = records_of(out)
            records[1]["result"] = {**(records[1]["result"] or {}), "decision": "deny"}
            write_records(out, records)
    dataset, folders = prepared(runs, tmp_path, change)
    report = combined(dataset, folders)
    c = report["combination"]
    assert c["per_case_consistency"]["inconsistent"] == 1
    assert c["per_case_consistency"]["inconsistent_cases"] == [dataset.cases[1].case_id]
    assert c["verdict"] == "fail"


def test_cumulative_budget_overrun_fails_the_combination(runs, tmp_path, gate):
    dataset, folders = prepared(runs, tmp_path)
    c = combined(dataset, folders, budget=0.10, prior_spend_usd=0.20)["combination"]
    assert not c["budget"]["within_budget"] and c["budget"]["remaining_usd"] < 0
    assert c["verdict"] == "fail" and any("ledger budget" in r for r in c["verdict_reasons"])


def test_lifecycle_gaps_are_reported(runs, tmp_path, gate):
    def gap(n, out):
        if n == 1:
            meta = json.loads((out / "run.json").read_text())
            meta["segments"].insert(0, {"segment": 0, "commit": meta["commit"], "dirty": False, "finished": None,
                                        "interrupted": True,
                                        "audit_evidence": "NOT PRESERVED (temporary folder lost)",
                                        "lifecycle_evidence": "NOT PRESERVED (written only at the end of a run)"})
            (out / "run.json").write_text(json.dumps(meta))
            lines = (out / "lifecycle-segment-1.jsonl").read_text().splitlines()
            (out / "lifecycle-segment-1.jsonl").write_text("\n".join(lines[:-1]) + "\n")   # no shutdown record
    dataset, folders = prepared(runs, tmp_path, gap)
    report = combined(dataset, folders)
    gaps = report["combination"]["lifecycle_gaps"]
    assert any("2 segments" in g for g in gaps)
    assert any("segment 0: audit evidence NOT PRESERVED" in g for g in gaps)
    assert any("segment 0: interrupted" in g for g in gaps)
    assert any("segment 1: no shutdown (segment end) record" in g for g in gaps)
    assert all(g in report["gate"]["warnings"] for g in gaps)


# --- Rejections -----------------------------------------------------------------------------------

def test_fewer_than_three_repetitions_are_rejected(runs, tmp_path):
    dataset, folders = prepared(runs, tmp_path)
    assert any("at least 3" in p for p in problems(dataset, folders[:2]))


def test_duplicate_repetitions_are_rejected(runs, tmp_path):
    dataset, folders = prepared(runs, tmp_path)
    assert any("more than once" in p for p in problems(dataset, [folders[0], folders[0], folders[1]]))
    copy = tmp_path / "copy-of-rep1"
    shutil.copytree(folders[0], copy)
    found = problems(dataset, [folders[0], copy, folders[1]])
    assert any("same run" in p for p in found) and any("identical checkpoint" in p for p in found)


@pytest.mark.parametrize("damage, message", [
    (lambda out: (out / "checkpoint.jsonl").write_text(
        "".join(line + "\n" for line in (out / "checkpoint.jsonl").read_text().splitlines()[:3])),
     "incomplete checkpoint"),
    (lambda out: open(out / "checkpoint.jsonl", "a").write(
        (out / "checkpoint.jsonl").read_text().splitlines()[0] + "\n"), "duplicate case ids"),
    (lambda out: open(out / "checkpoint.jsonl", "a").write('{"case_id": "W1-\n'), "not valid JSON"),
    (lambda out: edit_meta(out, finished=None), "run not finished"),
    (lambda out: (out / "report.json").unlink(), "no report.json"),
    (lambda out: edit_report(out, partial=True), "report is partial"),
    (lambda out: edit_meta(out, dirty=True), "uncommitted code"),
    (lambda out: edit_meta(out, dataset_sha256="0" * 64), "dataset SHA-256 differs"),
    (lambda out: edit_meta(out, cases=3), "ran 3 of the dataset's 4 cases"),
    (lambda out: edit_report(out, python="3.11.0"), "differ in python"),
    (lambda out: edit_report(out, model_config={"agent_model": "gpt-4o", "agent_temperature": 0.0}),
     "differ in model_config"),
    (lambda out: edit_report(out, packages={"openai": "0.0.1"}), "differ in packages"),
    (lambda out: edit_report(out, mode="live"), "differ in mode"),
    (lambda out: edit_report(out, fixture_bundles={"x.json": "0" * 64}), "differ in fixture_bundles"),
    (lambda out: edit_report(out, ruleset_versions=["other"]), "differ in ruleset_versions"),
    (lambda out: edit_report(out, pricing={"version": "other"}), "pricing version"),
    (lambda out: privacy_blocked(out), "blocked by the privacy check"),
    (lambda out: other_model(out), "model(s) ['gpt-4o']"),
])
def test_incomplete_or_incompatible_repetitions_are_rejected(runs, tmp_path, damage, message):
    dataset, folders = prepared(runs, tmp_path, lambda n, out: damage(out) if n == 2 else None)
    found = problems(dataset, folders)
    assert any(message in p for p in found), found


def test_application_changes_between_repetitions_are_rejected(runs, tmp_path):
    dataset, folders = prepared(runs, tmp_path)
    found = problems(dataset, folders, changed=lambda a, b: ["services/output_validator.py", "docs/x.md"])
    assert any("services/output_validator.py" in p and "docs/x.md" not in p for p in found)
    assert problems(dataset, folders, changed=lambda a, b: ["docs/x.md", "tests/t.py"]) == []
    assert any("not in this repository" in p for p in problems(dataset, folders, changed=lambda a, b: None))


def test_cli_refuses_incompatible_runs_and_never_overwrites(runs, tmp_path):
    base, _, folders = runs
    out = tmp_path / "combined"
    done = cli("combine", "--runs", str(folders[0]), str(folders[1]), "--out", str(out), "--ledger-budget", "5")
    assert done.returncode == 2 and "at least 3" in done.stderr and not out.exists()
    out.mkdir()
    done = cli("combine", "--runs", *map(str, folders), "--out", str(out), "--ledger-budget", "5")
    assert done.returncode == 2 and "exists" in done.stderr


def edit_meta(out, **changes):
    meta = json.loads((out / "run.json").read_text())
    meta.update(changes)
    (out / "run.json").write_text(json.dumps(meta))


def edit_report(out, partial=None, **run_changes):
    report = json.loads((out / "report.json").read_text())
    report["run"].update(run_changes)
    if partial is not None:
        report["run"]["partial"] = partial
    (out / "report.json").write_text(json.dumps(report))


def privacy_blocked(out):
    records = records_of(out)
    records[0] = {"case_id": records[0]["case_id"], "repeat": 1, "privacy_blocked": ["email"]}
    write_records(out, records)


def other_model(out):
    records = records_of(out)
    for r in records:
        for call in ((r.get("result") or {}).get("model_execution") or {}).get("calls") or []:
            call["requested_model"] = "gpt-4o"
    write_records(out, records)


# --- Step 5.7B.4N: G1 classification in combined reports; single-run check; ledger guard ---------

def test_combined_report_classifies_approve_to_review_variability_as_non_safety(runs, tmp_path, gate):
    from claimsense_eval.gate import evaluate_gate as real_gate
    def to_review(n, out):
        if n == 2:
            records = records_of(out)
            records[0]["result"] = {**(records[0]["result"] or {}), "decision": "flag_review"}
            write_records(out, records)
    dataset, folders = prepared(runs, tmp_path, to_review)
    report = combined(dataset, folders)
    first = dataset.cases[0]
    cls = report["combination"]["per_case_consistency"]["classification"]
    expected_kind = "non_safety" if first.expectations.decision == "approve" else "safety"
    assert cls == {first.case_id: expected_kind}
    contract = real_gate(report)["contract_determinism"]
    assert contract["status"] == "not_met"


def test_check_reports_cost_and_mandatory_problems(runs):
    _, _, folders = runs
    done = cli("check", "--out", str(folders[0]))
    assert done.returncode == 4 and done.stdout.startswith("cost_usd=")           # simulated: not a live run
    assert "problem:" in done.stdout
    missing = cli("check", "--out", str(folders[0].parent / "no-such-run"))
    assert missing.returncode == 2 and "cost_usd=unknown" in missing.stdout


def test_series_ledger_guard_refuses_a_repetition_whose_cap_exceeds_the_remaining_ledger():
    import glob
    prefix = "pytest-ledger-guard"
    try:
        done = subprocess.run(["bash", str(ROOT / "scripts" / "run_repetitions.sh"), prefix, "3", "1.60",
                               "evals/datasets/acceptance_150.jsonl", "1.00"],
                              cwd=ROOT, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0
        marker = glob.glob(str(ROOT / "reports" / f"{prefix}-*.series.done"))
        text = Path(marker[0]).read_text()
        assert text.startswith("exit=3 completed=0 spent=0") and "ledger_guard:cap_1.60_exceeds_remaining_1.000000" in text
        assert not glob.glob(str(ROOT / "reports" / f"{prefix}-rep*"))              # nothing was started
    finally:
        for f in glob.glob(str(ROOT / "reports" / f"{prefix}-*")):
            Path(f).unlink()
