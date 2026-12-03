"""Combine single-repetition evaluation runs into one acceptance report (Step 5.7B.4J).

AC-10 (p95 latency over >= 3 runs) and the contract's consistency requirement
need repeated runs. The live runner executes ONE repetition per evidence
folder (so each survives interruptions on its own); this module combines
three or more finished folders. It never modifies them: it reads run.json,
checkpoint.jsonl, report.json, lifecycle-segment-*.jsonl and audit/, and the
caller writes the combined report to a NEW folder.

Rules:
- Rejected (no report): fewer than three repetitions; the same folder or the
  same run given twice (identical run identity or checkpoint); a repetition
  that is unfinished, partial, has a damaged or privacy-blocked checkpoint,
  lacks its report.json, or holds duplicate case ids; and incompatible
  repetitions: a different mode, dataset, case count, fixture bundles, model
  configuration, Python or package versions, pricing, MCP contract or
  ruleset, models other than the configured one, uncommitted code, or
  application code that differs between the repetitions' commits (or from
  the current commit used to combine) outside the execution script, tests
  and docs.
- Each repetition's report is rebuilt from its own checkpoint (the scores
  recorded during the run) and must satisfy every
  acceptance threshold on its own (all metrics except the two that need
  repeats; its own p95 under the AC-10 limit). An aggregate never hides an
  individual failure: the combined verdict is "pass" only when every
  repetition passes, the combined gate passes (consistency and combined p95
  included) and the cumulative budget holds.
- Lifecycle gaps (interrupted segments, evidence not preserved, a segment
  without its end record, missing audit files) are reported, never hidden.
- Cumulative budget: the combined spend plus prior ledger spend must not
  exceed the approved ledger budget.
"""

import hashlib
import json
from datetime import datetime
from pathlib import Path

from claimsense_eval import checkpoint
from claimsense_eval.gate import LATENCY_P95_MS, REPEAT_DEPENDENT_METRICS, classify_variability, evaluate_gate
from claimsense_eval.report import build_report

MIN_REPETITIONS = 3
REPEAT_METRICS = REPEAT_DEPENDENT_METRICS       # need >= 2 or 3 runs; not judged per repetition
# Run-level fields that must be identical across repetitions (from each repetition's report.json).
IDENTICAL_RUN_FIELDS = ("mode", "python", "packages", "model_config", "case_schema", "fixture_bundles",
                        "mcp_contract_versions", "ruleset_versions")
COMBINE_VERSION = "eval-combine-1.0"


class CombineError(ValueError):
    """The repetitions cannot be combined; the message lists every problem."""


def _sha256(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def load_repetition(folder: Path) -> dict:
    folder = Path(folder).resolve()
    rep = {"folder": folder, "problems": []}
    if not (folder / "run.json").exists():
        rep["problems"].append(f"{folder.name}: no run.json")
        return rep
    rep["meta"] = json.loads((folder / "run.json").read_text())
    lines = [line for line in (folder / "checkpoint.jsonl").read_text(encoding="utf-8").splitlines()
             if line.strip()] if (folder / "checkpoint.jsonl").exists() else []
    records = []
    for n, line in enumerate(lines, 1):
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            rep["problems"].append(f"{folder.name}: checkpoint line {n} is not valid JSON")
    rep["records"] = records
    report_path = folder / "report.json"
    rep["report"] = json.loads(report_path.read_text()) if report_path.exists() else None
    rep["evidence"] = {"run.json": _sha256(folder / "run.json"),
                       "checkpoint.jsonl": _sha256(folder / "checkpoint.jsonl"),
                       "report.json": _sha256(report_path)}
    return rep


def lifecycle_gaps(rep: dict) -> list[str]:
    folder, gaps = rep["folder"], []
    segments = rep["meta"].get("segments") or []
    if len(segments) > 1:
        gaps.append(f"executed in {len(segments)} segments (resumed after an interruption); lifecycle evidence "
                    f"covers each segment separately")
    for seg in segments:
        n = seg.get("segment")
        for kind in ("audit_evidence", "lifecycle_evidence"):
            if str(seg.get(kind, "")).startswith("NOT"):
                gaps.append(f"segment {n}: {kind.replace('_', ' ')} {seg[kind]}")
        if seg.get("interrupted") or not seg.get("finished"):
            gaps.append(f"segment {n}: interrupted (no clean finish recorded)")
        lifecycle = folder / f"lifecycle-segment-{n}.jsonl"
        if lifecycle.exists():
            entries = checkpoint.read(lifecycle)
            if not any(e.get("label") == "segment end" for e in entries):
                gaps.append(f"segment {n}: no shutdown (segment end) record")
            exports = max((e.get("tracing") or {}).get("exports", 0) for e in entries) if entries else 0
            if exports:
                gaps.append(f"segment {n}: {exports} SDK trace export(s) recorded")
        elif not str(seg.get("lifecycle_evidence", "")).startswith("NOT"):
            gaps.append(f"segment {n}: lifecycle file missing")
        audit = [folder / "audit" / f"segment-{n}-{name}" for name in ("access_audit.jsonl", "claim_audit.jsonl")]
        if not all(p.exists() for p in audit) and not str(seg.get("audit_evidence", "")).startswith("NOT"):
            gaps.append(f"segment {n}: audit file(s) missing")
    return gaps


def _commits(rep) -> set:
    meta = rep["meta"]
    return {meta.get("commit")} | {seg.get("commit") for seg in meta.get("segments") or []}


def compatibility_problems(reps, dataset, configured_model, changed_files, allowed_prefixes, head) -> list[str]:
    """changed_files(a, b) -> list of paths that differ between two commits (None if a commit is unknown)."""
    problems = [p for rep in reps for p in rep["problems"]]
    if len(reps) < MIN_REPETITIONS:
        problems.append(f"{len(reps)} repetition(s) given; at least {MIN_REPETITIONS} are required")
    folders = [rep["folder"] for rep in reps]
    if len(set(folders)) != len(folders):
        problems.append("the same repetition folder was given more than once")
    loaded = [rep for rep in reps if "meta" in rep]
    identities = [(rep["meta"].get("started"), rep["meta"].get("pid"), rep["meta"].get("commit")) for rep in loaded]
    if len(set(identities)) != len(identities):
        problems.append("two folders hold the same run (identical start, process and commit)")
    sums = [rep["evidence"]["checkpoint.jsonl"] for rep in loaded]
    if len(set(sums)) != len(sums):
        problems.append("two folders hold an identical checkpoint (duplicate repetition)")
    commits = set()
    for rep in loaded:
        name, meta, records = rep["folder"].name, rep["meta"], rep["records"]
        ids = [r.get("case_id") for r in records]
        if not meta.get("finished"):
            problems.append(f"{name}: run not finished")
        if meta.get("cases") != len(dataset.cases):
            problems.append(f"{name}: ran {meta.get('cases')} of the dataset's {len(dataset.cases)} cases")
        if len(records) != meta.get("cases") or set(ids) != {c.case_id for c in dataset.cases[:meta.get('cases') or 0]}:
            problems.append(f"{name}: incomplete checkpoint ({len(set(ids))}/{meta.get('cases')} cases)")
        if len(ids) != len(set(ids)):
            problems.append(f"{name}: duplicate case ids in the checkpoint")
        if any("privacy_blocked" in r for r in records):
            problems.append(f"{name}: a checkpoint record was blocked by the privacy check")
        if meta.get("dataset_sha256") != dataset.sha256:
            problems.append(f"{name}: dataset SHA-256 differs from {dataset.path}")
        if meta.get("dirty") or any(seg.get("dirty") for seg in meta.get("segments") or []):
            problems.append(f"{name}: run from uncommitted code")
        if rep["report"] is None:
            problems.append(f"{name}: no report.json (finalize the run first)")
        elif rep["report"]["run"].get("partial"):
            problems.append(f"{name}: report is partial")
        models = {c.get("requested_model") for r in records
                  for c in ((r.get("result") or {}).get("model_execution") or {}).get("calls") or []}
        if models - {configured_model}:
            problems.append(f"{name}: model(s) {sorted(models - {configured_model})}, configured {configured_model}")
        commits |= _commits(rep)
    reports = [rep for rep in loaded if rep["report"]]
    for field in IDENTICAL_RUN_FIELDS:
        values = {json.dumps(rep["report"]["run"].get(field), sort_keys=True) for rep in reports}
        if len(values) > 1:
            problems.append(f"repetitions differ in {field}")
    pricing = {(rep["report"]["run"].get("pricing") or {}).get("version") for rep in reports}
    if len(pricing) > 1:
        problems.append("repetitions differ in pricing version")
    for commit in sorted(c for c in commits | {head} if c):
        changed = changed_files(commit, head)
        if changed is None:
            problems.append(f"commit {commit[:12]} is not in this repository")
            continue
        unexpected = [f for f in changed if not f.startswith(allowed_prefixes)]
        if unexpected:
            problems.append(f"application, scoring, data or configuration differ between {commit[:12]} and "
                            f"{head[:12]}: {', '.join(unexpected)}")
    return problems


def _outcomes(rep, repeat, terms):
    records = [{**r, "repeat": repeat} for r in rep["records"]]
    return checkpoint.outcomes_from_checkpoint(records, terms)


def _git(rep) -> dict:
    segments = rep["meta"].get("segments") or []
    commits = list(dict.fromkeys(seg["commit"] for seg in segments)) or [rep["meta"]["commit"]]
    return {"sha": commits[-1], "dirty": bool(rep["meta"].get("dirty")) or any(s.get("dirty") for s in segments),
            "segment_commits": commits}


def single_run_problems(report) -> tuple[list[str], list[str]]:
    """(threshold failures, other invalid reasons) of ONE repetition's report: every
    mandatory metric except those that need repeated runs must pass, and its own p95
    must be under the AC-10 limit. Used per repetition by combine and by the
    repetition series to stop early (Step 5.7B.4N)."""
    gate = report["gate"]
    required = [m for m in gate["metrics"] if m["id"] not in REPEAT_METRICS]
    not_passed = [f"{m['id']}: {m['status']} ({m['value']})" for m in required if m["status"] != "pass"]
    other_invalid = [r for r in gate["invalid_reasons"] if not r.startswith("mandatory metric(s) not measured")]
    p95 = report["aggregates"]["latency_ms"]["p95"]
    if p95 is None or p95 >= LATENCY_P95_MS:
        not_passed.append(f"p95 latency {p95} ms (threshold < {LATENCY_P95_MS})")
    return not_passed, other_invalid


def repetition_summary(n, rep, report) -> dict:
    gate = report["gate"]
    not_passed, other_invalid = single_run_problems(report)
    agg = report["aggregates"]
    return {
        "repetition": n, "folder": rep["folder"].name, "commits": _git(rep)["segment_commits"],
        "segments": len(rep["meta"].get("segments") or []) or 1,
        "started": rep["meta"].get("started"), "finished": rep["meta"].get("finished"),
        "status_counts": agg["status_counts"],
        "failed_cases": [c["case_id"] for c in report["cases"] if c["status"] != "pass"],
        "metrics": [{k: m.get(k) for k in ("id", "value", "threshold", "status")} for m in gate["metrics"]],
        "latency_ms": agg["latency_ms"], "cost_usd_total": agg["cost_usd_total"],
        "validator_rejection_rate": agg["validator_rejection_rate"],
        "warnings": gate["warnings"],
        "invalid_reasons": other_invalid,
        "meets_thresholds": not not_passed and not other_invalid,
        "threshold_failures": not_passed + other_invalid,
        "lifecycle_gaps": lifecycle_gaps(rep),
        "evidence_sha256": rep["evidence"],
    }


def combine(reps, dataset, *, terms=(), ledger_budget_usd: float, prior_spend_usd: float = 0.0,
            pricing=None) -> dict:
    """Combined report for compatible repetitions (check compatibility_problems first)."""
    cases = list(dataset.cases)
    summaries, all_outcomes, all_scores = [], [], []
    for n, rep in enumerate(reps, 1):
        outcomes, scores = _outcomes(rep, n, terms)
        single = build_report(dataset, rep["meta"]["mode"], cases, outcomes, scores,
                              datetime.fromisoformat(rep["meta"]["started"]), repeats=1,
                              budget_usd=rep["meta"].get("budget_usd"), pricing=pricing)
        single["run"]["git"] = _git(rep)
        single["gate"] = evaluate_gate(single)
        summaries.append(repetition_summary(n, rep, single))
        all_outcomes += outcomes
        all_scores += scores
    first = reps[0]
    report = build_report(dataset, first["meta"]["mode"], cases, all_outcomes, all_scores,
                          datetime.fromisoformat(first["meta"]["started"]), repeats=len(reps), pricing=pricing)
    for field in (*IDENTICAL_RUN_FIELDS, "pricing"):          # the runs' environment, not the combining one
        report["run"][field] = first["report"]["run"][field]
    commits = list(dict.fromkeys(c for s in summaries for c in s["commits"]))
    report["run"]["git"] = {"sha": commits[-1], "dirty": any(_git(r)["dirty"] for r in reps),
                            "segment_commits": commits}
    report["run"]["finished"] = max(r["meta"]["finished"] for r in reps)
    report["gate"] = evaluate_gate(report)

    spent = round(sum(s["cost_usd_total"] or 0.0 for s in summaries), 6)
    cumulative = round(prior_spend_usd + spent, 6)
    budget = {"ledger_budget_usd": ledger_budget_usd, "prior_spend_usd": prior_spend_usd,
              "repetitions_spend_usd": spent, "cumulative_spend_usd": cumulative,
              "remaining_usd": round(ledger_budget_usd - cumulative, 6),
              "within_budget": cumulative <= ledger_budget_usd}
    inconsistent = [c["case_id"] for c in report["cases"] if c["consistency"] == "inconsistent"]
    failing_reps = [s["repetition"] for s in summaries if not s["meets_thresholds"]]
    gaps = [f"repetition {s['repetition']}: {g}" for s in summaries for g in s["lifecycle_gaps"]]
    reasons = ([f"repetition {n} does not meet the acceptance thresholds on its own" for n in failing_reps]
               + ([f"cumulative spend ${cumulative:.4f} exceeds the ${ledger_budget_usd:.2f} ledger budget"]
                  if not budget["within_budget"] else []))
    combined = report["gate"]["verdict"]
    verdict = "invalid_for_gate" if combined == "invalid_for_gate" else (
        "fail" if combined == "fail" or reasons else "pass")
    report["combination"] = {
        "version": COMBINE_VERSION,
        "repetitions": summaries,
        "combined_gate_verdict": combined,
        "verdict": verdict,
        "verdict_reasons": reasons,
        "per_case_consistency": {"consistent": sum(c["consistency"] == "consistent" for c in report["cases"]),
                                 "inconsistent": len(inconsistent), "inconsistent_cases": inconsistent,
                                 "classification": {c["case_id"]: classify_variability(c) for c in report["cases"]
                                                    if c["consistency"] == "inconsistent"},
                                 "compared": "decision, specialist route, net payable, total-loss ratio, "
                                             "HTTP status, error"},
        "latency_p95_ms": {"per_repetition": [s["latency_ms"]["p95"] for s in summaries],
                           "combined": report["aggregates"]["latency_ms"]["p95"]},
        "lifecycle_gaps": gaps,
        "budget": budget,
    }
    report["gate"]["warnings"] += gaps
    if verdict != "pass":
        report["banner"] = report.get("banner") or f"COMBINED VERDICT: {verdict.upper()}"
    return report


def combination_markdown(report: dict) -> str:
    c = report["combination"]
    lines = [f"# Combined acceptance evaluation ({len(c['repetitions'])} repetitions)", "",
             f"**Combined verdict: {c['verdict']}** (combined gate: {c['combined_gate_verdict']})", ""]
    lines += [f"- {r}" for r in c["verdict_reasons"]]
    lines += ["", "| Rep | Folder | Commits | Segments | Pass / fail / inconclusive | p95 ms | Cost | "
              "Meets thresholds | Failed cases |", "|---|---|---|---|---|---|---|---|---|"]
    for s in c["repetitions"]:
        k = s["status_counts"]
        lines.append(f"| {s['repetition']} | {s['folder']} | {', '.join(x[:7] for x in s['commits'])} | "
                     f"{s['segments']} | {k['pass']} / {k['fail']} / {k['inconclusive']} | {s['latency_ms']['p95']} | "
                     f"${(s['cost_usd_total'] or 0):.4f} | {'yes' if s['meets_thresholds'] else 'NO'} | "
                     f"{', '.join(s['failed_cases']) or '—'} |")
    for s in c["repetitions"]:
        if s["threshold_failures"]:
            lines += ["", f"Repetition {s['repetition']} threshold failures:"]
            lines += [f"- {f}" for f in s["threshold_failures"]]
    p, b, cons = c["latency_p95_ms"], c["budget"], c["per_case_consistency"]
    gate = report["gate"]
    det = gate.get("contract_determinism") or {}
    lines += ["", f"- **Numbered acceptance criteria (SoW §4): {(gate.get('acceptance_criteria') or {}).get('status')}**",
              f"- **Contract determinism (tool contract §4): {det.get('status')}**; blocking figure / safety "
              f"inconsistencies: {(det.get('blocking_inconsistencies') or {}).get('figures') or 'none'} / "
              f"{(det.get('blocking_inconsistencies') or {}).get('safety') or 'none'}; disclosed non-safety deviations "
              f"(do not change the verdict): "
              f"{', '.join(d['case_id'] + ' ' + '/'.join(map(str, d['decisions'])) for d in det.get('non_safety_deviations') or []) or 'none'}",
              f"- p95 latency per repetition: {p['per_repetition']} ms; combined: {p['combined']} ms",
              f"- Per-case consistency ({cons['compared']}): {cons['consistent']} consistent, "
              f"{cons['inconsistent']} inconsistent {cons.get('classification') or ''}",
              f"- Budget: repetitions ${b['repetitions_spend_usd']:.4f} + prior ${b['prior_spend_usd']:.4f} = "
              f"${b['cumulative_spend_usd']:.4f} of ${b['ledger_budget_usd']:.2f} (remaining ${b['remaining_usd']:.4f})",
              "", "## Lifecycle gaps", ""]
    lines += [f"- {g}" for g in c["lifecycle_gaps"]] or ["- none"]
    lines += ["", "## Original evidence (SHA-256, unchanged)", ""]
    for s in c["repetitions"]:
        lines += [f"- {s['folder']}: " + ", ".join(f"{k} `{(v or 'missing')[:16]}`" for k, v in s["evidence_sha256"].items())]
    return "\n".join(lines) + "\n"
