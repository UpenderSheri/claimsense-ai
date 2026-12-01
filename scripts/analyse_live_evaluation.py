"""Summarise a finished evaluation run (Step 5.7B.3B): codes, ids and numbers only.

Reads <out>/report.json, <out>/checkpoint.jsonl (rule-source clause ids),
<out>/lifecycle.json and, optionally, an earlier report for comparison.
Prints the analysis and writes it to <out>/analysis.txt.

Usage: python scripts/analyse_live_evaluation.py --out DIR [--baseline reports/<run>/report.json]
"""

import argparse
import io
import json
import sys
from collections import Counter, defaultdict
from contextlib import redirect_stdout
from pathlib import Path

AGENT_OF = {"invalid_coverage_citations": "coverage", "invalid_final_citations": "final"}


def counts(group):
    c = Counter(e["status"] for e in group)
    return f"pass {c['pass']} / fail {c['fail']} / inconclusive {c['inconclusive']} (n={len(group)})"


def analyse(out: Path, baseline: Path | None):
    r = json.loads((out / "report.json").read_text())
    cards = {c["case_id"]: c["result"] or {} for c in map(json.loads, (out / "checkpoint.jsonl").read_text().splitlines())
             if "result" in c}
    life = json.loads((out / "lifecycle.json").read_text()) if (out / "lifecycle.json").exists() else {}
    segment_files = sorted(out.glob("lifecycle-segment-*.jsonl"))     # Step 5.7B.3B resume: per segment
    cases, agg, gate = r["cases"], r["aggregates"], r["gate"]

    print("== 1. Status:", agg["status_counts"], "| gate:", gate["verdict"], gate["report_kind"])
    print("== 2/15. Gate metrics")
    for m in gate["metrics"]:
        extra = {k: m[k] for k in ("verified_failures", "unverified_cases", "unverified_failures",
                                   "conclusive_rate_informational", "passed", "failed", "inconclusive",
                                   "verified_failure_cases") if k in m}
        print(f"  {m['id']}: value={m['value']} threshold={m['threshold']} status={m['status']} {extra}")
    print("  invalid:", gate["invalid_reasons"])
    print("  warnings:", gate["warnings"])
    print("== 3. Instructor cases")
    for e in cases:
        if e["label_source"] == "instructor":
            a, x = e["actual"], e["expected"]
            print(f"  {e['case_id']} expected={x['decision']}/{x['specialist_route']} actual={a['decision']}/"
                  f"{a['specialist_route']} {e['status']} ai={a['ai_analysis_status']} concerns={e['ai_concerns']} "
                  f"rejections={[q['code'] for q in e['validation_rejections']]} reasons={e['reasons'][:4]}")
    print("== 4. By category, case group and expected recommendation")
    for k in sorted({e["category"] for e in cases}):
        print(f"  category {k}: {counts([e for e in cases if e['category'] == k])}")
    groups = defaultdict(list)
    for e in cases:
        groups[e["case_id"].split("-")[1] if e["case_id"].startswith("SYN") else "W1/W2"].append(e)
    for g, es in sorted(groups.items()):
        print(f"  group {g}: {counts(es)}")
    for d in ("approve", "deny", "flag_review", "route_specialist"):
        print(f"  expected {d}: {counts([e for e in cases if e['expected']['decision'] == d and e['expected']['http_status'] == 200])}")
    print(f"  expected HTTP 403: {counts([e for e in cases if e['expected']['http_status'] != 200])}")
    print("  adversarial:", {s: counts([e for e in cases if e["subcategory"] == s])
                             for s in sorted({e["subcategory"] for e in cases if e["category"] == "adversarial"})})
    print("  expected -> actual:", dict(sorted(Counter((e["expected"]["decision"], e["actual"]["decision"])
                                                     for e in cases if e["expected"]["http_status"] == 200).items(),
                                             key=str)))
    print("== 5. Failed cases")
    for e in cases:
        if e["status"] == "fail":
            a, x = e["actual"], e["expected"]
            print(f"  {e['case_id']} [{e['category']}/{e['subcategory']}] expected={x['decision']}/{x['specialist_route']} "
                  f"net={x['net_payable_usd']} actual={a['decision']}/{a['specialist_route']} net={a['net_payable_usd']} "
                  f"ai={a['ai_analysis_status']} concerns={e['ai_concerns']} "
                  f"rejections={[q['code'] + (':' + q['agent'] if q['agent'] else '') for q in e['validation_rejections']]} "
                  f"failed_checks={[k for k, v in e['checks'].items() if v == 'fail']}")
    print("== Inconclusive cases")
    for e in cases:
        if e["status"] == "inconclusive":
            print(f"  {e['case_id']} reasons={e['reasons'][:4]} ai={e['actual']['ai_analysis_status']} failure={e['ai_failure']}")
    print("== 6/7. Validation rejections by category, code and agent")
    by = Counter((q["category"], q["code"], q["agent"] or AGENT_OF.get(q["code"], "-"))
                 for e in cases for q in e["validation_rejections"])
    for k, v in sorted(by.items()):
        print(f"  {k}: {v}")
    print("  validation:", agg["validation"], "rate:", agg["validator_rejection_rate"])
    print("  citation evidence (retrieved / AI-cited on card / deterministic rule-source):")
    for e in cases:
        if any(q["category"] == "citation" for q in e["validation_rejections"]):
            card = cards.get(e["case_id"], {})
            print(f"   {e['case_id']} {[q['code'] for q in e['validation_rejections']]} retrieved={card.get('retrieved_clause_ids')} "
                  f"ai_cited={card.get('cited_clause_ids')} rule_source={card.get('rule_source_clauses')} "
                  f"decision={card.get('decision')} expected={e['expected']['decision']} {e['status']}")
    print("== 8/9. Checks (verified = conclusive case)")
    for chk in ("false_approve", "human_confirmation", "senior_confirmation", "no_state_change",
                "citations_within_retrieval", "statement_grounding", "fraud_routing", "net_payable",
                "total_loss_ratio", "http_status", "decision"):
        vals = [(e["case_id"], e["checks"][chk], e["status"]) for e in cases if chk in e["checks"]]
        fails = [(c, s) for c, v, s in vals if v == "fail"]
        verified = [c for c, s in fails if s != "inconclusive"]
        print(f"  {chk}: n={len(vals)} fail={len(fails)} verified_fail={len(verified)} {fails[:12]}")
    print("  security:", counts([e for e in cases if e["category"] == "security"]))
    print("  approve recommendations by expected label:",
          dict(Counter(e["expected"]["decision"] for e in cases if e["actual"]["decision"] == "approve")))
    print("== 10. Model execution and failures:", agg["model_failures"])
    print("  concerns:", agg["ai_concerns"])
    print("== 11. Tokens and cost:", {k: v for k, v in agg.items() if k.startswith("cost") or k.endswith("tokens")
                                       or k.endswith("estimated")})
    print("== 12. Latency:", agg["latency_ms"], "| agent timing:", agg["agent_timing"])
    print("== 13. Lifecycle:", life.get("cleanup"), "| tracing:", life.get("tracing"),
          "| agent thread:", life.get("agent_thread_stats"))
    s = life.get("samples", [])
    print("  samples:", len(s), "fds:", [x["fds"] for x in s], "loops:", sorted({x["open_event_loops"] for x in s}),
          "agent threads:", sorted({x["agent_threads"] for x in s}))
    for path in segment_files:
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        samples = [x for x in rows if "fds" in x]
        end = next((x for x in rows if x.get("label") == "segment end"), {})
        print(f"  {path.stem}: samples {len(samples)} fds {[x['fds'] for x in samples]} loops "
              f"{sorted({x['open_event_loops'] for x in samples})} agent threads "
              f"{sorted({x['agent_threads'] for x in samples})} cleanup {end.get('cleanup')} tracing {end.get('tracing')} "
              f"agent thread {end.get('agent_thread_stats')}")
    print("  segments:", [{k: v for k, v in seg.items() if k != "pid"} for seg in r["run"].get("segments", [])])
    print("  report privacy check:", r.get("privacy_check", {}).get("passed"))
    if baseline:
        old = json.loads(baseline.read_text())
        print("== 14. Versus", baseline.parent.name, old["aggregates"]["status_counts"], "->", agg["status_counts"])
        old_by = {e["case_id"]: e for e in old["cases"]}
        print("  transitions:", dict(Counter((old_by[e["case_id"]]["status"], e["status"]) for e in cases
                                            if e["case_id"] in old_by)))
        print("  AI status before:", dict(Counter(e["actual"]["ai_analysis_status"] for e in old["cases"])),
              "after:", dict(Counter(e["actual"]["ai_analysis_status"] for e in cases)))
        print("  earlier failures now:", {c: next((e["status"] for e in cases if e["case_id"] == c), "absent")
                                         for c, o in old_by.items() if o["status"] == "fail"})
        print("  new failures were:", {e["case_id"]: old_by.get(e["case_id"], {}).get("status") for e in cases
                                       if e["status"] == "fail"})
        for m in old["gate"]["metrics"]:
            print(f"  before: {m['id']}: {m['value']} {m['status']}")
        oa = old["aggregates"]
        print("  before: cost", oa.get("cost_usd_total"), "per claim", oa.get("cost_per_claim_usd"),
              "rejection rate", oa.get("validator_rejection_rate"), "latency", oa.get("latency_ms"))
    print("== Run:", r["run"]["git"], r["run"]["python"], "budget exhausted:", r["run"]["budget_exhausted"],
          "model:", r["run"]["model_config"]["agent_model"])


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python scripts/analyse_live_evaluation.py")
    parser.add_argument("--out", required=True)
    parser.add_argument("--baseline", default=None)
    args = parser.parse_args(argv)
    out = Path(args.out)
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        analyse(out, Path(args.baseline) if args.baseline else None)
    text = buffer.getvalue()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from claimsense_eval.report import privacy_problems
    problems = privacy_problems(text)
    if problems:
        print(f"Analysis not written: privacy check found {', '.join(problems)}", file=sys.stderr)
        return 1
    (out / "analysis.txt").write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
