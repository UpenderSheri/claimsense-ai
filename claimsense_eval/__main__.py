"""Command line: python -m claimsense_eval --dataset FILE.jsonl --mode deterministic [--out DIR]

Live mode calls OpenAI and also needs --allow-live (and OPENAI_API_KEY).
For a permitted live run the project's .env is loaded BEFORE the runner checks
for the key (Step 5.7B.2); existing environment variables win, and the key is
never printed.
Exit codes: 0 = no case failed, 1 = at least one case failed or the gate
failed, 2 = the run could not start.
"""

import argparse
import sys
from datetime import datetime, timezone

from claimsense_eval.loader import PROJECT_ROOT, DatasetError, load_dataset
from claimsense_eval.report import build_report, write_report
from claimsense_eval.runner import MODES, RunnerError, run_cases
from claimsense_eval.scoring import score_case

ENV_FILE = PROJECT_ROOT / ".env"


def load_environment() -> None:
    """Load .env without overriding variables already set; prints nothing."""
    from dotenv import load_dotenv
    load_dotenv(ENV_FILE, override=False)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m claimsense_eval")
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--mode", choices=MODES, default="deterministic")
    parser.add_argument("--out", default=None, help="report directory (default reports/<timestamp>)")
    parser.add_argument("--allow-live", action="store_true", help="permit real model calls (costs money)")
    parser.add_argument("--repeats", type=int, default=1, help="runs per case (final acceptance needs 3)")
    parser.add_argument("--budget", type=float, default=None, help="USD ceiling for live runs (default: config)")
    args = parser.parse_args(argv)

    if args.mode == "live" and args.allow_live:
        load_environment()      # only for a permitted live run; the key itself is never printed
    started = datetime.now(timezone.utc)
    try:
        dataset = load_dataset(args.dataset)
        outcomes = run_cases(dataset.cases, args.mode, allow_live=args.allow_live, repeats=args.repeats,
                             budget_usd=args.budget)
    except (DatasetError, RunnerError) as error:
        print(f"Evaluation not started: {error}", file=sys.stderr)
        return 2
    case_by_id = {case.case_id: case for case in dataset.cases}
    scores = [score_case(case_by_id[o.case_id], o) for o in outcomes]
    report = build_report(dataset, args.mode, dataset.cases, outcomes, scores, started, repeats=args.repeats,
                          budget_usd=args.budget)
    out = args.out or f"reports/{started.strftime('%Y%m%dT%H%M%SZ')}-{args.mode}"
    json_path, md_path = write_report(report, out)

    counts = report["aggregates"]["status_counts"]
    print(f"{counts['pass']} pass, {counts['fail']} fail, {counts['inconclusive']} inconclusive; "
          f"gate: {report['gate']['verdict']} ({report['gate']['report_kind'].replace('_', ' ')})")
    print(f"Report: {json_path} and {md_path}")
    return 1 if counts["fail"] or report["gate"]["verdict"] == "fail" else 0


if __name__ == "__main__":
    sys.exit(main())
