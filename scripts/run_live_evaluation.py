"""Long evaluation runs with incremental checkpoints (Step 5.7B.3B).

Wraps the committed evaluation runner (claimsense_eval) for a run that may
outlive the terminal session. After EACH case the scored, sanitized result
is appended to <out>/checkpoint.jsonl (claimsense_eval/checkpoint.py; no
model prose, prompts, document text, tokens or names), and a progress line
to <out>/progress.log. At the end the report is built from the checkpoint
(report.json, report.md), plus lifecycle.json (resource samples, shutdown
cleanup, SDK tracing counters) and audit/ (this run's isolated audit logs).

Commands (from the project root):
  run       --allow-live | --simulate  --out DIR  [--budget USD] [--limit N] [--dataset FILE]
  run       --allow-live | --simulate  --out EXISTING_DIR --resume [--prior-unrecorded-usd USD]
            (Step 5.7B.3B: runs ONLY the cases missing from the checkpoint, as a new
            segment, after strict compatibility checks; see resume_problems)
  status    --out DIR                  (process alive?, cases done, spend, last progress line)
  finalize  --out DIR [--allow-partial] (rebuild the report from the checkpoint)
  check     --out DIR                  (Step 5.7B.4N: one repetition meets every mandatory threshold? exit 0/4)
  combine   --runs DIR DIR DIR [...] --out NEW_DIR --ledger-budget USD [--prior-spend USD]
            (Step 5.7B.4J: one acceptance report from >= 3 finished single-repetition runs;
            rejects duplicate, incomplete or incompatible runs; each repetition must meet
            the thresholds on its own; see claimsense_eval/combine.py)

Safeguards: one run at a time (lock file reports/.live_evaluation.lock);
--out must not exist; a live run needs a clean committed tree and loads .env
(the key is never printed); the runner's budget stops the run; SDK tracing
must stay off (a spy and a counting stand-in for the SDK exporter record it);
audit logs go to <out>/audit, never logs/. An interrupted run is NOT resumed
automatically: `finalize --allow-partial` reports what completed.

Detached live run that survives the terminal session (see docs/live_evaluation_runs.md):
  OUT=reports/live-r3-$(date -u +%Y%m%dT%H%M%SZ)
  setsid nohup .venv/bin/python scripts/run_live_evaluation.py run --allow-live --budget 4.80 \\
      --out "$OUT" > "$OUT.launch.log" 2>&1 < /dev/null &
  .venv/bin/python scripts/run_live_evaluation.py status --out "$OUT"
"""

import argparse
import asyncio
import fcntl
import gc
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "reports" / ".live_evaluation.lock"
DEFAULT_DATASET = "evals/datasets/acceptance_150.jsonl"
SIMULATED_CLAUSES = [{"clause_id": "CLS-COLL-001", "title": "Collision coverage",
                      "text": "Collision coverage applies to direct physical damage.", "distance": 0.1}]


def now():
    return datetime.now(timezone.utc).isoformat()


def git(*args):
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    except OSError:               # no git executable (release image): callers treat "" as unknown
        return ""


def personal_names(cases) -> tuple:
    """Policyholder and user names in the evaluation data (privacy check terms)."""
    from claimsense_eval import fixtures
    data = fixtures.load_instructor_data()
    bundles = [fixtures.load_bundle(b) for b in sorted({c.input.fixture_bundle for c in cases
                                                        if c.input.fixture_bundle})]
    names = {u["name"] for u in data["users"].values()}
    for source in [data, *bundles]:
        names |= {n for p in source.get("policies", []) for n in (p.get("holder_first"), p.get("holder_last")) if n}
        names |= {c["holder"] for c in source.get("claims", []) if c.get("holder")}
    return tuple(sorted(n for n in names if isinstance(n, str) and len(n) >= 3))


# A resumed run may only differ from the run's original commit in these paths
# (the execution script, tests, docs). Application, scoring, fixtures and
# configuration must be byte-identical.
RESUME_ALLOWED = ("scripts/run_live_evaluation.py", "scripts/analyse_live_evaluation.py", "tests/", "docs/",
                  "README.md")


def strict_records(path: Path) -> tuple[list[dict], list[str]]:
    """Checkpoint records and integrity problems (a resume needs none)."""
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] if path.exists() else []
    records, problems = [], []
    for n, line in enumerate(lines, 1):
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            problems.append(f"checkpoint line {n} is not valid JSON")
    ids = [r.get("case_id") for r in records]
    if len(ids) != len(set(ids)):
        problems.append("duplicate case ids in the checkpoint")
    if any("privacy_blocked" in r for r in records):
        problems.append("a checkpoint record was blocked by the privacy check")
    return records, problems


def resume_problems(meta, records, dataset, mode) -> list[str]:
    from services.model_config import AGENT_MODEL
    problems = []
    if meta.get("mode") != mode:
        problems.append(f"mode {mode} does not match the run's mode {meta.get('mode')}")
    if meta.get("dataset_sha256") != dataset.sha256:
        problems.append("the dataset changed since the run started (SHA-256 differs)")
    if meta.get("repeats") != 1:
        problems.append("only single-repeat runs can be resumed")
    allowed_ids = {c.case_id for c in dataset.cases[:meta.get("cases", 0)]}
    if any(r.get("case_id") not in allowed_ids for r in records):
        problems.append("the checkpoint holds case ids outside the run's dataset")
    if any(r.get("mode") != ("simulated" if mode == "simulated" else "live") for r in records):
        problems.append("checkpoint records come from a different mode")
    models = {c.get("requested_model") for r in records
              for c in ((r.get("result") or {}).get("model_execution") or {}).get("calls") or []}
    if models - {AGENT_MODEL}:
        problems.append(f"checkpoint used model(s) {sorted(models - {AGENT_MODEL})}, now {AGENT_MODEL}")
    for commit in {seg["commit"] for seg in meta.get("segments", [])} | {meta.get("commit")}:
        changed = git("diff", "--name-only", commit, "HEAD").splitlines()
        if not git("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"):
            problems.append(f"the run's commit {commit[:12]} is not in this repository")
        unexpected = [f for f in changed if not f.startswith(RESUME_ALLOWED)]
        if unexpected:
            problems.append(f"code changed since {commit[:12]} outside the execution script: {', '.join(unexpected)}")
    return problems


def run(args) -> int:
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    out = (ROOT / args.out).resolve()
    if args.resume and not (out / "run.json").exists():
        print(f"Not started: no run to resume at {out}.", file=sys.stderr)
        return 2
    if not args.resume and out.exists():
        print(f"Not started: {out} exists (evidence is never overwritten).", file=sys.stderr)
        return 2
    LOCK.parent.mkdir(exist_ok=True)
    lock = open(LOCK, "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)        # held until this process exits
    except BlockingIOError:
        print("Not started: another evaluation run holds reports/.live_evaluation.lock.", file=sys.stderr)
        return 2
    from claimsense_eval.report import git_state
    source = git_state()          # Step 5.8 (ADR-032): a git checkout, or the release image's build commit
    dirty = source["dirty"]
    if args.allow_live and (dirty or not source["sha"]):
        print("Not started: a live run needs a clean, committed working tree.", file=sys.stderr)
        return 2
    if args.limit and (args.allow_live or args.resume):
        print("Not started: --limit is only for new simulated runs.", file=sys.stderr)
        return 2

    if args.simulate:
        sys.path.insert(0, str(ROOT / "tests"))
        from support.fake_openai import FakeOpenAI
        fake = FakeOpenAI(delay_s=args.sim_delay).start()
        os.environ.update(OPENAI_API_KEY="test-key-not-real", OPENAI_BASE_URL=fake.base_url)
    else:
        from claimsense_eval.__main__ import load_environment
        os.environ.pop("OPENAI_BASE_URL", None)
        load_environment()
        if not os.environ.get("OPENAI_API_KEY"):
            print("Not started: OPENAI_API_KEY is not set (environment or .env).", file=sys.stderr)
            return 2
    os.environ["OPENAI_AGENTS_DISABLE_TRACING"] = "false"       # the application itself must disable it

    from agents.tracing import TracingProcessor, add_trace_processor, get_trace_provider
    from agents.tracing.processors import BackendSpanExporter
    trace = {"traces": 0, "spans": 0, "exports": 0}
    BackendSpanExporter.export = lambda self, items: trace.__setitem__("exports", trace["exports"] + len(items))

    class Spy(TracingProcessor):
        def on_trace_start(self, t): trace["traces"] += 1
        def on_trace_end(self, t): pass
        def on_span_start(self, s): trace["spans"] += 1
        def on_span_end(self, s): pass
        def shutdown(self): pass
        def force_flush(self): pass

    add_trace_processor(Spy())
    from claimsense_agents import agent_executor
    from claimsense_eval import checkpoint
    from claimsense_eval.cost import cost_usd, load_pricing, usage_of
    from claimsense_eval.loader import load_dataset
    from claimsense_eval.runner import RunnerError, run_cases
    from claimsense_eval.report import privacy_problems
    from claimsense_eval.scoring import score_case

    pricing = load_pricing()
    mode = "simulated" if args.simulate else "live"
    checkpoint_file, spent = out / "checkpoint.jsonl", {"usd": 0.0}
    head = source["sha"]
    segment = {"commit": head, "dirty": dirty, "pid": os.getpid(), "started": now(), "finished": None,
               "audit_evidence": "persisted incrementally", "lifecycle_evidence": "persisted incrementally"}
    if args.resume:
        meta = json.loads((out / "run.json").read_text())
        dataset = load_dataset(meta["dataset"])
        records, problems = strict_records(checkpoint_file)
        problems += resume_problems(meta, records, dataset, mode)
        if problems:
            print("Not resumed: " + "; ".join(problems), file=sys.stderr)
            return 2
        if not meta.get("segments"):                # the original segment, before --resume existed
            meta["segments"] = [{"segment": 1, "commit": meta["commit"], "dirty": meta["dirty"], "pid": meta["pid"],
                                 "started": meta["started"], "finished": None, "interrupted": True,
                                 "cases": len(records),
                                 "audit_evidence": "NOT PRESERVED (temporary folder lost when the process ended)",
                                 "lifecycle_evidence": "NOT PRESERVED (written only at the end of a run)"}]
        done_ids = {r["case_id"] for r in records}
        cases = [c for c in dataset.cases[:meta["cases"]] if c.case_id not in done_ids]
        if not cases:
            print("Not resumed: every case is already in the checkpoint.", file=sys.stderr)
            return 2
        recorded = sum((cost_usd(usage_of(r["result"]), pricing) or 0.0) for r in records if r.get("result"))
        budget = meta["budget_usd"] - recorded - args.prior_unrecorded_usd
        segment.update(segment=len(meta["segments"]) + 1, resumed_after=len(records),
                       prior_recorded_usd=round(recorded, 6), prior_unrecorded_usd=args.prior_unrecorded_usd,
                       budget_usd=round(budget, 6))
        start_at = len(records)
    else:
        dataset = load_dataset(args.dataset)
        cases = list(dataset.cases[:args.limit] if args.limit else dataset.cases)
        budget = args.budget
        meta = {"mode": mode, "commit": head, "dirty": dirty, "pid": os.getpid(), "started": segment["started"],
                "finished": None, "budget_usd": args.budget, "dataset": str(args.dataset),
                "dataset_sha256": dataset.sha256, "cases": len(cases), "repeats": 1, "segments": []}
        segment.update(segment=1, budget_usd=budget)
        start_at = 0
        out.mkdir(parents=True)
    meta["segments"].append(segment)
    meta["pid"] = os.getpid()
    names = personal_names(dataset.cases[:meta["cases"]])
    if args.simulate:
        import claimsense_agents.run_claim_workflow as wf
        wf.search_policy = lambda *a, **k: [dict(c) for c in SIMULATED_CLAUSES]
    (out / "run.json").write_text(json.dumps(meta, indent=2))
    progress = open(out / "progress.log", "a", buffering=1)
    seg = segment["segment"]
    audit_dir, offsets, done = out / "audit", {}, {"n": start_at}
    audit_dir.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="claimsense-eval-"))

    def log(line):
        progress.write(f"{now()} {line}\n")

    def persist_audit():
        """Append this segment's new audit lines (privacy-checked) to the evidence folder."""
        for name in ("access_audit.jsonl", "claim_audit.jsonl"):
            source = work / name
            if not source.exists():
                continue
            lines = source.read_text(encoding="utf-8").splitlines()
            new, offsets[name] = lines[offsets.get(name, 0):], len(lines)
            with open(audit_dir / f"segment-{seg}-{name}", "a", encoding="utf-8") as target:
                for line in new:
                    problems = privacy_problems(line, names)
                    target.write((json.dumps({"privacy_blocked": problems}) if problems else line) + "\n")

    def on_outcome(case, outcome):
        if args.simulate:
            outcome.mode = "simulated"          # never scored as real model evidence
        score = score_case(case, outcome)
        checkpoint.append(checkpoint_file, checkpoint.record_of(outcome, score, names))
        persist_audit()
        spent["usd"] += (cost_usd(usage_of(outcome.result), pricing) or 0.0) if outcome.result else 0.0
        done["n"] += 1
        log(f"[{done['n']}/{meta['cases']}] {case.case_id} http={outcome.http_status} status={score.status} "
            f"error={outcome.error} spent=${spent['usd']:.4f} (segment {seg})")

    samples, stop = [], threading.Event()

    def sample(label):
        gc.collect()
        return {"at": now(), "label": label, "cases_done": done["n"],
                "fds": len(os.listdir("/proc/self/fd")) if Path("/proc/self/fd").exists() else None,
                "open_event_loops": sum(1 for o in gc.get_objects()
                                        if isinstance(o, asyncio.AbstractEventLoop) and not o.is_closed()),
                "threads": threading.active_count(),
                "agent_threads": sum(t.name == agent_executor.THREAD_NAME for t in threading.enumerate())}

    lifecycle_file = out / f"lifecycle-segment-{seg}.jsonl"

    def record_sample(label):                    # appended as it happens: survives a shutdown
        entry = sample(label)
        samples.append(entry)
        with open(lifecycle_file, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({**entry, "tracing": dict(trace)}) + "\n")

    def monitor():
        while not stop.wait(30):
            record_sample("during")

    record_sample("start")
    threading.Thread(target=monitor, daemon=True).start()
    log(f"started {mode} segment {seg}: {len(cases)} case(s) from #{start_at + 1}, budget ${budget:.4f}, "
        f"commit {head[:12]}")
    try:
        with open(out / "console.log", "a") as console, redirect_stdout(console):
            print(f"===== segment {seg} started {segment['started']} =====")
            run_cases(cases, "live", allow_live=True, workdir=work, repeats=1, budget_usd=budget,
                      on_outcome=on_outcome)
        persist_audit()
    except RunnerError as error:
        log(f"not run: {error}")
        return 2
    finally:
        shutil.rmtree(work, ignore_errors=True)       # the evaluation data copy (document text) is not kept
    stop.set()
    record_sample("after run (application shut down)")
    get_trace_provider().force_flush()
    final = {"label": "segment end", "cleanup": agent_executor.last_cleanup(), "tracing": trace,
             "agent_thread_stats": agent_executor.stats()}
    with open(lifecycle_file, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(final) + "\n")
    segment.update(finished=now(), cases=done["n"] - start_at, spent_usd=round(spent["usd"], 6))
    meta["finished"] = segment["finished"]
    (out / "run.json").write_text(json.dumps(meta, indent=2))
    log(f"finished segment {seg}: {done['n'] - start_at} case(s), estimated spend ${spent['usd']:.4f}, "
        f"tracing {trace}, cleanup {final['cleanup']}")
    return finalize(argparse.Namespace(out=args.out, allow_partial=False))


def finalize(args) -> int:
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from claimsense_eval import checkpoint
    from claimsense_eval.loader import load_dataset
    from claimsense_eval.report import build_report, write_report
    out = (ROOT / args.out).resolve()
    meta = json.loads((out / "run.json").read_text())
    dataset = load_dataset(meta["dataset"])
    records = checkpoint.read(out / "checkpoint.jsonl")
    if len(records) < meta["cases"] and not args.allow_partial:
        print(f"Incomplete: {len(records)}/{meta['cases']} cases in the checkpoint. Use --allow-partial to "
              f"report what completed.", file=sys.stderr)
        return 2
    cases = list(dataset.cases[:meta["cases"]])
    present = {r["case_id"] for r in records}
    cases = [c for c in cases if c.case_id in present]
    outcomes, scores = checkpoint.outcomes_from_checkpoint(records, personal_names(cases))
    started = datetime.fromisoformat(meta["started"])
    report = build_report(dataset, meta["mode"], cases, outcomes, scores, started, repeats=1,
                          budget_usd=meta["budget_usd"])
    segments = meta.get("segments") or []
    commits = list(dict.fromkeys(seg["commit"] for seg in segments)) or [meta["commit"]]
    # The run's commit(s), not the current one; application code is identical across them (resume_problems).
    report["run"]["git"] = {"sha": commits[-1], "dirty": any(seg.get("dirty") for seg in segments) or meta["dirty"],
                            "segment_commits": commits}
    report["run"]["finished"] = meta["finished"]
    report["run"]["partial"] = len(records) < meta["cases"]
    report["run"]["segments"] = segments
    from claimsense_eval.gate import evaluate_gate
    report["gate"] = evaluate_gate(report)
    if len(segments) > 1:
        missing = [str(seg["segment"]) for seg in segments if seg.get("audit_evidence", "").startswith("NOT")]
        report["gate"]["warnings"].append(
            f"run executed in {len(segments)} segments (resumed after an interruption, commits "
            f"{', '.join(c[:7] for c in commits)}); resource-lifecycle evidence covers each segment separately, not "
            f"the whole run" + (f"; audit and lifecycle evidence NOT preserved for segment(s) {', '.join(missing)}"
                                if missing else ""))
    if report["run"]["partial"]:
        report["gate"]["invalid_reasons"].insert(0, f"partial run: {len(records)}/{meta['cases']} cases")
        report["gate"]["verdict"], report["gate"]["report_kind"] = "invalid_for_gate", "partial_baseline"
    json_path, md_path = write_report(report, out)
    counts = report["aggregates"]["status_counts"]
    print(f"{counts['pass']} pass, {counts['fail']} fail, {counts['inconclusive']} inconclusive; "
          f"gate {report['gate']['verdict']}; report {json_path}")
    return 0


def changed_files(a: str, b: str):
    if not git("rev-parse", "--verify", "--quiet", f"{a}^{{commit}}") or \
            not git("rev-parse", "--verify", "--quiet", f"{b}^{{commit}}"):
        return None
    return git("diff", "--name-only", a, b).splitlines()


def combine(args) -> int:
    """Combine finished repetitions into one report in a NEW folder (the runs are only read)."""
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from claimsense_eval import combine as cb
    from claimsense_eval.loader import load_dataset
    from claimsense_eval.report import write_report
    from services.model_config import AGENT_MODEL
    out = (ROOT / args.out).resolve()
    if out.exists():
        print(f"Not combined: {out} exists (evidence is never overwritten).", file=sys.stderr)
        return 2
    reps = [cb.load_repetition(ROOT / folder) for folder in args.runs]
    datasets = {rep["meta"].get("dataset") for rep in reps if "meta" in rep}
    if len(datasets) != 1:
        print(f"Not combined: the runs name {len(datasets)} different datasets.", file=sys.stderr)
        return 2
    dataset = load_dataset(datasets.pop())
    problems = cb.compatibility_problems(reps, dataset, AGENT_MODEL, changed_files, RESUME_ALLOWED,
                                         git("rev-parse", "HEAD"))
    if problems:
        print("Not combined:\n- " + "\n- ".join(problems), file=sys.stderr)
        return 2
    report = cb.combine(reps, dataset, terms=personal_names(dataset.cases), ledger_budget_usd=args.ledger_budget,
                        prior_spend_usd=args.prior_spend)
    json_path, _ = write_report(report, out)
    (out / "combination.md").write_text(cb.combination_markdown(report), encoding="utf-8")
    c = report["combination"]
    print(f"combined verdict {c['verdict']} (combined gate {c['combined_gate_verdict']}); repetitions meeting "
          f"thresholds: {sum(s['meets_thresholds'] for s in c['repetitions'])}/{len(c['repetitions'])}; "
          f"cumulative spend ${c['budget']['cumulative_spend_usd']:.4f}; report {json_path}")
    return 0


def check(args) -> int:
    """Step 5.7B.4N: does ONE finished repetition meet every mandatory threshold on its
    own? Prints its recorded cost (for the series' ledger guard). Exit 0 yes, 4 no,
    2 when there is no finished report (unfinished, interrupted or refused run)."""
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from claimsense_eval.combine import single_run_problems
    out = (ROOT / args.out).resolve()
    meta = json.loads((out / "run.json").read_text()) if (out / "run.json").exists() else {}
    if not (out / "report.json").exists() or not meta.get("finished"):
        print(f"cost_usd=unknown no finished report at {out}")
        return 2
    report = json.loads((out / "report.json").read_text())
    failures, invalid = single_run_problems(report)
    print(f"cost_usd={report['aggregates']['cost_usd_total'] or 0.0:.6f}")
    for problem in failures + invalid:
        print(f"problem: {problem}")
    return 4 if failures or invalid else 0


def status(args) -> int:
    out = (ROOT / args.out).resolve()
    if not (out / "run.json").exists():
        print(f"No run at {out}.")
        return 2
    meta = json.loads((out / "run.json").read_text())
    try:
        os.kill(meta["pid"], 0)
        alive = True
    except OSError:
        alive = False
    lines = (out / "progress.log").read_text().splitlines() if (out / "progress.log").exists() else []
    done = sum(1 for _ in open(out / "checkpoint.jsonl")) if (out / "checkpoint.jsonl").exists() else 0
    state = "finished" if meta["finished"] else ("running" if alive else "INTERRUPTED (process gone)")
    print(f"{state}: pid {meta['pid']}, {done}/{meta['cases']} cases checkpointed, mode {meta['mode']}, "
          f"commit {meta['commit'][:12]}, report {'yes' if (out / 'report.json').exists() else 'no'}")
    print(f"last: {lines[-1] if lines else '-'}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python scripts/run_live_evaluation.py")
    sub = parser.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run")
    mode = r.add_mutually_exclusive_group(required=True)
    mode.add_argument("--allow-live", action="store_true", help="REAL OpenAI calls (costs money)")
    mode.add_argument("--simulate", action="store_true", help="local simulated OpenAI server, no cost")
    r.add_argument("--out", required=True)
    r.add_argument("--budget", type=float, default=5.0)
    r.add_argument("--dataset", default=DEFAULT_DATASET)
    r.add_argument("--limit", type=int, default=None, help="first N cases (simulated runs only)")
    r.add_argument("--sim-delay", type=float, default=0.0, help=argparse.SUPPRESS)
    r.add_argument("--resume", action="store_true", help="run only the cases missing from --out's checkpoint")
    r.add_argument("--prior-unrecorded-usd", type=float, default=0.0,
                   help="spend not in the checkpoint (e.g. a lost in-flight case), deducted from the budget")
    f = sub.add_parser("finalize")
    f.add_argument("--out", required=True)
    f.add_argument("--allow-partial", action="store_true")
    s = sub.add_parser("status")
    s.add_argument("--out", required=True)
    c = sub.add_parser("combine")
    c.add_argument("--runs", nargs="+", required=True, help="finished single-repetition run folders")
    c.add_argument("--out", required=True)
    c.add_argument("--ledger-budget", type=float, required=True, help="approved cumulative budget (USD)")
    c.add_argument("--prior-spend", type=float, default=0.0, help="ledger spend before these repetitions (USD)")
    k = sub.add_parser("check")
    k.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    return {"run": run, "finalize": finalize, "status": status, "combine": combine, "check": check}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
