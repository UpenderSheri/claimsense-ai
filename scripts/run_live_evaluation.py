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
  status    --out DIR                  (process alive?, cases done, spend, last progress line)
  finalize  --out DIR [--allow-partial] (rebuild the report from the checkpoint)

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
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()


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


def run(args) -> int:
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    out = (ROOT / args.out).resolve()
    if out.exists():
        print(f"Not started: {out} exists (evidence is never overwritten).", file=sys.stderr)
        return 2
    LOCK.parent.mkdir(exist_ok=True)
    lock = open(LOCK, "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)        # held until this process exits
    except BlockingIOError:
        print("Not started: another evaluation run holds reports/.live_evaluation.lock.", file=sys.stderr)
        return 2
    dirty = bool(git("status", "--porcelain"))
    if args.allow_live and dirty:
        print("Not started: a live run needs a clean, committed working tree.", file=sys.stderr)
        return 2
    if args.limit and args.allow_live:
        print("Not started: --limit is only for simulated runs.", file=sys.stderr)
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
    from claimsense_eval.scoring import score_case

    dataset = load_dataset(args.dataset)
    cases = list(dataset.cases[:args.limit] if args.limit else dataset.cases)
    names, pricing = personal_names(cases), load_pricing()
    mode = "simulated" if args.simulate else "live"
    if args.simulate:
        import claimsense_agents.run_claim_workflow as wf
        wf.search_policy = lambda *a, **k: [dict(c) for c in SIMULATED_CLAUSES]

    out.mkdir(parents=True)
    meta = {"mode": mode, "commit": git("rev-parse", "HEAD"), "dirty": dirty, "pid": os.getpid(),
            "started": now(), "finished": None, "budget_usd": args.budget, "dataset": str(args.dataset),
            "dataset_sha256": dataset.sha256, "cases": len(cases), "repeats": 1}
    (out / "run.json").write_text(json.dumps(meta, indent=2))
    progress = open(out / "progress.log", "a", buffering=1)
    checkpoint_file, spent, done = out / "checkpoint.jsonl", {"usd": 0.0}, {"n": 0}

    def log(line):
        progress.write(f"{now()} {line}\n")

    def on_outcome(case, outcome):
        if args.simulate:
            outcome.mode = "simulated"          # never scored as real model evidence
        score = score_case(case, outcome)
        checkpoint.append(checkpoint_file, checkpoint.record_of(outcome, score, names))
        spent["usd"] += (cost_usd(usage_of(outcome.result), pricing) or 0.0) if outcome.result else 0.0
        done["n"] += 1
        log(f"[{done['n']}/{len(cases)}] {case.case_id} http={outcome.http_status} status={score.status} "
            f"error={outcome.error} spent=${spent['usd']:.4f}")

    samples, stop = [], threading.Event()

    def sample(label):
        gc.collect()
        return {"at": now(), "label": label, "cases_done": done["n"],
                "fds": len(os.listdir("/proc/self/fd")) if Path("/proc/self/fd").exists() else None,
                "open_event_loops": sum(1 for o in gc.get_objects()
                                        if isinstance(o, asyncio.AbstractEventLoop) and not o.is_closed()),
                "threads": threading.active_count(),
                "agent_threads": sum(t.name == agent_executor.THREAD_NAME for t in threading.enumerate())}

    def monitor():
        while not stop.wait(30):
            samples.append(sample("during"))

    samples.append(sample("start"))
    threading.Thread(target=monitor, daemon=True).start()
    log(f"started {mode} run of {len(cases)} cases, budget ${args.budget:.2f}, commit {meta['commit'][:12]}")
    try:
        with tempfile.TemporaryDirectory() as work, open(out / "console.log", "w") as console, \
                redirect_stdout(console):
            run_cases(cases, "live", allow_live=True, workdir=work, repeats=1, budget_usd=args.budget,
                      on_outcome=on_outcome)
            (out / "audit").mkdir()
            for name in ("access_audit.jsonl", "claim_audit.jsonl"):     # isolated audit logs of this run
                if (Path(work) / name).exists():
                    shutil.copy(Path(work) / name, out / "audit" / name)
    except RunnerError as error:
        log(f"not run: {error}")
        return 2
    stop.set()
    samples.append(sample("after run (application shut down)"))
    get_trace_provider().force_flush()
    lifecycle = {"samples": samples, "cleanup": agent_executor.last_cleanup(), "tracing": trace,
                 "agent_thread_stats": agent_executor.stats()}
    (out / "lifecycle.json").write_text(json.dumps(lifecycle, indent=2))
    meta["finished"] = now()
    (out / "run.json").write_text(json.dumps(meta, indent=2))
    log(f"finished: {done['n']} cases, estimated spend ${spent['usd']:.4f}, tracing {trace}, "
        f"cleanup {lifecycle['cleanup']}")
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
    report["run"]["git"] = {"sha": meta["commit"], "dirty": meta["dirty"]}      # the run's commit, not now
    report["run"]["finished"] = meta["finished"]
    report["run"]["partial"] = len(records) < meta["cases"]
    from claimsense_eval.gate import evaluate_gate
    report["gate"] = evaluate_gate(report)
    if report["run"]["partial"]:
        report["gate"]["invalid_reasons"].insert(0, f"partial run: {len(records)}/{meta['cases']} cases")
        report["gate"]["verdict"], report["gate"]["report_kind"] = "invalid_for_gate", "partial_baseline"
    json_path, md_path = write_report(report, out)
    counts = report["aggregates"]["status_counts"]
    print(f"{counts['pass']} pass, {counts['fail']} fail, {counts['inconclusive']} inconclusive; "
          f"gate {report['gate']['verdict']}; report {json_path}")
    return 0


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
    f = sub.add_parser("finalize")
    f.add_argument("--out", required=True)
    f.add_argument("--allow-partial", action="store_true")
    s = sub.add_parser("status")
    s.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    return {"run": run, "finalize": finalize, "status": status}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
