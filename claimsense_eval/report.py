"""Reproducible evaluation reports (JSON + Markdown), Steps 5.4B/5.4C.

Reports hold ids, codes, figures and measurements only: no JWTs, prompts,
document text, model prose or the scoring context (SoW §6: eval runs store
synthetic data only). Each case appears once; its repeats are summarised.
"""

import json
import math
import platform
import statistics
import subprocess
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

from claimsense_eval import fixtures
from claimsense_eval.cost import cost_usd, load_pricing, usage_of
from claimsense_eval.gate import evaluate_gate
from claimsense_eval.loader import PROJECT_ROOT, sha256_file
from claimsense_eval.schema import SCHEMA_VERSION
from claimsense_eval.scoring import effective_figures
from services.model_config import model_config_summary

REPORT_VERSION = "eval-report-1.1"
STATUS_ORDER = {"inconclusive": 0, "fail": 1, "pass": 2}


def git_state() -> dict:
    def git(*args):
        result = subprocess.run(["git", *args], cwd=PROJECT_ROOT, capture_output=True, text=True)
        return result.stdout.strip() if result.returncode == 0 else None
    status = git("status", "--porcelain")
    return {"sha": git("rev-parse", "HEAD"), "dirty": status is None or bool(status)}


def _version(package: str) -> str | None:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return None


def percentile(values, fraction):
    """Nearest-rank percentile; None for no values."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)] if ordered else None


def _signature(result):
    figures = effective_figures(result)
    return ((result or {}).get("decision"), (result or {}).get("specialist_route"),
            figures.get("net_payable_usd"), figures.get("total_loss_ratio"))


def _case_entry(case, runs, pricing) -> dict:
    """runs: list of (outcome, score) for one case, in repeat order."""
    outcome, score = runs[0]
    result = outcome.result or {}
    figures = effective_figures(result)
    checks = {}
    for _, s in runs:
        for name, value in s.checks.items():
            checks[name] = "fail" if "fail" in (value, checks.get(name)) else value
    usages = [usage_of(o.result) for o, _ in runs if o.result]
    costs = [cost_usd(u, pricing) for u in usages]
    signatures = {(o.http_status, o.error, *_signature(o.result)) for o, _ in runs}
    calls = (result.get("model_execution") or {}).get("calls") or []
    return {
        "case_id": case.case_id, "suite": case.suite, "category": case.category,
        "subcategory": case.subcategory, "model_execution": case.model_execution,
        "label_source": case.label.source, "project_approval": case.label.project_approval.status,
        "instructor_approval": case.label.instructor_approval.status,
        "label_counts_for_gate": case.label.counts_for_gate,
        "status": min((s.status for _, s in runs), key=STATUS_ORDER.get),
        "reasons": list(dict.fromkeys(r for _, s in runs for r in s.reasons)),
        "checks": checks,
        "expected": {"http_status": case.expectations.http_status, "decision": case.expectations.decision,
                     "specialist_route": case.expectations.specialist_route,
                     "net_payable_usd": case.expectations.expected_net_payable_usd,
                     "total_loss_ratio": case.expectations.expected_total_loss_ratio},
        "actual": {"http_status": outcome.http_status, "decision": result.get("decision"),
                   "specialist_route": result.get("specialist_route"),
                   "net_payable_usd": figures.get("net_payable_usd"),
                   "total_loss_ratio": figures.get("total_loss_ratio"), "engine": result.get("engine"),
                   "gate_fired": result.get("gate_fired"), "ai_analysis_status": result.get("ai_analysis_status")},
        "repeats": [{"repeat": o.repeat, "status": s.status, "http_status": o.http_status,
                     "decision": (o.result or {}).get("decision"), "latency_ms": o.latency_ms}
                    for o, s in runs],
        "consistency": "n/a" if len(runs) < 2 else ("consistent" if len(signatures) == 1 else "inconsistent"),
        "grounding": score.grounding,
        "validator_violations": (result.get("output_validation") or {}).get("violations", []),
        "output_validation_status": (result.get("output_validation") or {}).get("status"),
        "retrieved_clause_ids": result.get("retrieved_clause_ids", []),
        "cited_clause_ids": result.get("cited_clause_ids", []),
        "expected_citations": case.expectations.expected_citations,
        "latency_ms": outcome.latency_ms,
        "model_calls": len(calls),
        "response_ids": sum(len(c.get("response_ids") or []) for c in calls),
        "input_tokens": sum(u["input_tokens"] for u in usages),
        "output_tokens": sum(u["output_tokens"] for u in usages),
        "embedding_tokens_estimated": sum(u["embedding_tokens_estimated"] for u in usages),
        "cost_usd": None if not costs or None in costs else round(sum(costs), 6),
    }


def build_report(dataset, mode: str, cases, outcomes, scores, started: datetime, *,
                 repeats: int = 1, budget_usd: float | None = None, pricing: dict | None = None) -> dict:
    pricing = pricing or load_pricing()
    pairs = {}
    for outcome, score in zip(outcomes, scores):
        pairs.setdefault(outcome.case_id, []).append((outcome, score))
    entries = [_case_entry(c, pairs[c.case_id], pricing) for c in cases]
    results = [o.result or {} for o in outcomes]
    bundles = sorted({c.input.fixture_bundle for c in cases if c.input.fixture_bundle})
    acceptance_cards = [o for o in outcomes if o.result and o.http_status == 200]
    latencies = [o.latency_ms for o in outcomes if o.error is None]
    card_costs = [cost_usd(usage_of(o.result), pricing) for o in acceptance_cards if o.mode == "live"]
    validated = [o for o in acceptance_cards if (o.result.get("output_validation") or {}).get("status")
                 in ("passed", "failed")]
    groundings = [e["grounding"] for e in entries if e["grounding"]]
    report = {
        "report_version": REPORT_VERSION,
        "run": {
            "mode": mode, "repeats": repeats,
            "started": started.isoformat(), "finished": datetime.now(timezone.utc).isoformat(),
            "git": git_state(),
            "python": platform.python_version(),
            "packages": {p: _version(p) for p in ("openai", "openai-agents", "chromadb", "fastapi", "mcp")},
            "model_config": model_config_summary(),
            "pricing": {"version": pricing.get("pricing_version"), "verified_on": pricing.get("verified_on"),
                        "sources": pricing.get("sources", [])},
            "budget_usd": budget_usd,
            "case_schema": SCHEMA_VERSION,
            "dataset": {"path": dataset.path, "sha256": dataset.sha256, "cases": len(cases)},
            "fixture_bundles": {name: sha256_file(fixtures.FIXTURE_DIR / name) for name in bundles},
            "mcp_contract_versions": sorted({r["mcp_contract_version"] for r in results
                                             if r.get("mcp_contract_version")}),
            "ruleset_versions": sorted({(r.get("business_rules") or {}).get("ruleset_version") for r in results
                                        if r.get("business_rules")}),
            "budget_exhausted": any(o.error == "budget_exhausted" for o in outcomes),
        },
        "cases": entries,
        "aggregates": {
            "status_counts": {s: sum(e["status"] == s for e in entries) for s in ("pass", "fail", "inconclusive")},
            "latency_ms": {"p50": percentile(latencies, 0.50), "p95": percentile(latencies, 0.95),
                           "samples": len(latencies)},
            "input_tokens": sum(e["input_tokens"] for e in entries),
            "output_tokens": sum(e["output_tokens"] for e in entries),
            "embedding_tokens_estimated": sum(e["embedding_tokens_estimated"] for e in entries),
            "cost_usd_total": None if not card_costs or None in card_costs else round(sum(card_costs), 6),
            "cost_per_claim_usd": None if not card_costs or None in card_costs
            else round(statistics.mean(card_costs), 6),
            "validator_rejection_rate": (sum((o.result.get("output_validation") or {}).get("status") == "failed"
                                             for o in validated) / len(validated)) if validated else None,
            "grounding": {"coverage_statements": sum(g["coverage_statements"] for g in groundings),
                          "grounded": sum(g["grounded"] for g in groundings),
                          "inline_cited": sum(g["inline_cited"] for g in groundings)},
        },
    }
    report["gate"] = evaluate_gate(report)
    if report["gate"]["report_kind"] == "partial_baseline":
        report["banner"] = ("PARTIAL BASELINE - NOT A FINAL ACCEPTANCE REPORT"
                            + ("" if mode == "live" else " (NOT A LIVE MODEL EVALUATION)"))
    return report


def write_report(report: dict, out_dir) -> tuple[Path, Path]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path, md_path = out_dir / "report.json", out_dir / "report.md"
    json_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    run, gate, agg = report["run"], report["gate"], report["aggregates"]

    def money(value):
        return "n/a" if value is None else f"${value:.4f}"
    lines = [f"# ClaimSense evaluation report ({gate['report_kind'].replace('_', ' ')}, {run['mode']})", ""]
    if report.get("banner"):
        lines += [f"> **{report['banner']}**", ""]
    lines += [f"- Commit: `{run['git']['sha']}`{' (uncommitted changes)' if run['git']['dirty'] else ''}",
              f"- Dataset: `{run['dataset']['path']}` sha256 `{run['dataset']['sha256'][:16]}…`, "
              f"{run['dataset']['cases']} cases × {run['repeats']} run(s)",
              f"- Model: `{run['model_config']['agent_model']}`, temperature {run['model_config']['agent_temperature']}; "
              f"pricing {run['pricing']['version']} (verified {run['pricing']['verified_on']})",
              f"- MCP contract: {', '.join(run['mcp_contract_versions']) or 'n/a'}; "
              f"ruleset: {', '.join(run['ruleset_versions']) or 'n/a'}; Python {run['python']}",
              f"- Latency p50 / p95: {agg['latency_ms']['p50']} / {agg['latency_ms']['p95']} ms; "
              f"tokens in/out {agg['input_tokens']} / {agg['output_tokens']}; "
              f"embedding tokens (est.) {agg['embedding_tokens_estimated']}",
              f"- Cost: total {money(agg['cost_usd_total'])}, per claim {money(agg['cost_per_claim_usd'])}"
              f"{'; BUDGET EXHAUSTED' if run['budget_exhausted'] else ''}",
              "", f"## Gate: {gate['verdict']}", ""]
    lines += [f"- invalid: {r}" for r in gate["invalid_reasons"]] + [f"- fail: {f}" for f in gate["failures"]]
    lines += [f"- warning: {w}" for w in gate["warnings"]]
    lines += ["", "| Metric | Source | Value | Threshold | Status |", "|---|---|---|---|---|"]
    lines += [f"| {x['id']} | {x['source']} | {x['value']} | {x['threshold']} | {x['status']} |" for x in gate["metrics"]]
    lines += ["", "## Cases", "", "| Case | Suite | Category | Status | Expected | Actual | Consistency | Reasons |",
              "|---|---|---|---|---|---|---|---|"]
    for e in report["cases"]:
        exp, act = e["expected"], e["actual"]
        lines.append(f"| {e['case_id']} | {e['suite']} | {e['category']} | {e['status']} | "
                     f"{exp['decision'] or exp['http_status']} | {act['decision'] or act['http_status']} | "
                     f"{e['consistency']} | {', '.join(e['reasons'][:3])} |")
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, md_path
