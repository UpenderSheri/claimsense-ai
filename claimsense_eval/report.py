"""Reproducible evaluation reports (JSON + Markdown), Steps 5.4B/5.4C.

Reports hold ids, codes, figures and measurements only: no JWTs, prompts,
document text, model prose or the scoring context (SoW §6: eval runs store
synthetic data only). Each case appears once; its repeats are summarised.

Step 5.7B.2 (eval-report-1.2): structured AI concern codes, validator
rejection categories, failure classes, a corrected validator rejection rate,
a cost breakdown, agent queue-wait vs execution time, and a privacy check
that refuses to build or write a report containing a credential-like value,
an e-mail address or a known personal name. Metric definitions:
docs/evaluation_framework_design.md §5a.
"""

import json
import math
import os
import platform
import re
import statistics
import subprocess
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

from claimsense_eval import diagnostics as dx
from claimsense_eval import fixtures
from claimsense_eval.cost import cost_usd, load_pricing, usage_of
from claimsense_eval.gate import evaluate_gate
from claimsense_eval.loader import PROJECT_ROOT, sha256_file
from claimsense_eval.schema import SCHEMA_VERSION
from claimsense_eval.scoring import effective_figures
from services.model_config import model_config_summary

REPORT_VERSION = "eval-report-1.2"
STATUS_ORDER = {"inconclusive": 0, "fail": 1, "pass": 2}


SOURCE_COMMIT_ENV = "CLAIMSENSE_SOURCE_COMMIT"
_SHA = re.compile(r"[0-9a-f]{40}")


def git_state() -> dict:
    """{sha, dirty} of the code being evaluated.

    In a git checkout: HEAD and the working-tree status. In the release image
    (Step 5.8, ADR-032) there is no git and no .git: the commit is the one the
    image was built from (build argument SOURCE_COMMIT, baked into the image as
    CLAIMSENSE_SOURCE_COMMIT; CI builds only from a verified clean checkout).
    Without either, the sha is None and the state is dirty, so a live run refuses."""
    def git(*args):
        try:
            result = subprocess.run(["git", *args], cwd=PROJECT_ROOT, capture_output=True, text=True)
        except OSError:                                   # no git executable (release image)
            return None
        return result.stdout.strip() if result.returncode == 0 else None
    if git("rev-parse", "--is-inside-work-tree") == "true":
        status = git("status", "--porcelain")
        return {"sha": git("rev-parse", "HEAD"), "dirty": status is None or bool(status)}
    baked = os.environ.get(SOURCE_COMMIT_ENV, "").strip()
    if _SHA.fullmatch(baked):
        return {"sha": baked, "dirty": False, "source": "image_build_commit"}
    return {"sha": None, "dirty": True}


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


def _timing(calls, key) -> float | None:
    values = [c.get(key) for c in calls]
    return None if not values or any(v is None for v in values) else round(sum(values), 1)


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
        "repeats": [{"repeat": o.repeat, "status": s.status, "http_status": o.http_status, "error": o.error,
                     "decision": (o.result or {}).get("decision"),
                     "specialist_route": (o.result or {}).get("specialist_route"),
                     "net_payable_usd": effective_figures(o.result).get("net_payable_usd"),
                     "total_loss_ratio": effective_figures(o.result).get("total_loss_ratio"),
                     "latency_ms": o.latency_ms}
                    for o, s in runs],
        "consistency": "n/a" if len(runs) < 2 else ("consistent" if len(signatures) == 1 else "inconsistent"),
        "grounding": score.grounding,
        "validator_violations": [dx.safe_code(v) for v in
                                 (result.get("output_validation") or {}).get("violations", [])],
        "output_validation_status": (result.get("output_validation") or {}).get("status"),
        # Step 5.7B.2: why the AI recommended review/escalation, and why analysis was rejected.
        "ai_concerns": [dx.safe_code(c) for c in result.get("additional_concerns") or []],
        "concern_categories": sorted({dx.concern_category(dx.safe_code(c))
                                      for c in result.get("additional_concerns") or []}),
        "validation_rejections": dx.rejections_of(result),
        "violation_families": [dx.safe_family(v) for v in
                               (result.get("output_validation") or {}).get("violation_families") or []],
        "citation_diagnostics": dx.safe_citation_diagnostics(
            (result.get("output_validation") or {}).get("citation_diagnostics")),
        "ai_failure": dx.failure_of(result),
        "renewal_evidence": dx.safe_renewal_evidence(result.get("renewal_evidence")),
        "damage_evidence": dx.safe_damage_evidence(result.get("damage_evidence")),       # Step 5.7B.4L
        "incident_account": dx.safe_incident_account(result.get("incident_account")),    # Step 5.7B.4M
        "retrieved_clause_ids": result.get("retrieved_clause_ids", []),
        "cited_clause_ids": result.get("cited_clause_ids", []),
        "expected_citations": case.expectations.expected_citations,
        "latency_ms": outcome.latency_ms,
        "model_calls": len(calls),
        "failed_model_calls": sum(c.get("status") != "completed" for c in calls),
        "agent_queue_wait_ms": _timing(calls, "queue_wait_ms"),
        "agent_execution_ms": _timing(calls, "execution_ms"),
        "response_ids": sum(len(c.get("response_ids") or []) for c in calls),
        "input_tokens": sum(u["input_tokens"] for u in usages),
        "output_tokens": sum(u["output_tokens"] for u in usages),
        "embedding_tokens_estimated": sum(u["embedding_tokens_estimated"] for u in usages),
        "cost_usd": None if not costs or None in costs else round(sum(costs), 6),
    }


def _cards(outcomes):
    return [o for o in outcomes if o.error is None and o.http_status == 200 and o.result]


def _mean(values):
    return round(statistics.mean(values), 6) if values else None


def _cost_aggregates(outcomes, pricing) -> dict:
    """Cost of live runs (None otherwise or when a price is missing).

    requests: HTTP requests the runner issued (any status; cases that did not
    run are excluded). model-executed: requests with at least one model call
    (completed or failed). completed model-assisted: cards whose AI analysis
    completed and was validated (engine model_assisted). cost_per_claim_usd
    (the ARCH $0.20 target) is the average over completed model-assisted
    analyses, so rule-only cards and zero-cost fallbacks do not lower it."""
    issued = [o for o in outcomes if o.error is None]
    live = all(o.mode == "live" for o in issued) and bool(issued)
    costs = {id(o): (cost_usd(usage_of(o.result), pricing) if o.result else 0.0) for o in issued}
    priced = live and None not in costs.values()
    executed = [o for o in issued if o.result and (o.result.get("model_execution") or {}).get("calls")]
    completed = [o for o in issued if o.result and o.result.get("ai_analysis_status") == "validated"]
    total = round(sum(costs.values()), 6) if priced else None
    return {
        "cost_usd_total": total,
        "cost_requests": len(issued),
        "cost_avg_all_requests_usd": round(total / len(issued), 6) if priced else None,
        "cost_model_executed_requests": len(executed),
        "cost_avg_model_executed_usd": _mean([costs[id(o)] for o in executed]) if priced else None,
        "cost_completed_model_assisted": len(completed),
        "cost_avg_completed_model_assisted_usd": _mean([costs[id(o)] for o in completed]) if priced else None,
        "cost_per_claim_usd": _mean([costs[id(o)] for o in completed]) if priced else None,
        "cost_basis": "recorded token usage x evals/config/pricing.json; embeddings estimated; no cached discount",
    }


def _validation_aggregates(outcomes) -> dict:
    """validator_rejection_rate = rejected / reached (both over HTTP-200 cards).
    reached: the model produced output that the deterministic checks judged
    (status validated, invalid_output or incomplete) or that failed its
    structured output type. rejected: status invalid_output (any output-
    validator violation or invalid citation) or a structural output failure.
    Not in either: analysis not run, transport/runtime failures (no output)."""
    cards = _cards(outcomes)
    reached = [o for o in cards if dx.analysis_reached_validation(o.result)]
    rejected = [o for o in reached if dx.rejections_of(o.result)]
    found = [r for o in rejected for r in dx.rejections_of(o.result)]
    return {
        "validator_rejection_rate": len(rejected) / len(reached) if reached else None,
        "validation": {
            "numerator_rejected_analyses": len(rejected),
            "denominator_analyses_reaching_validation": len(reached),
            # Analyses per category (an analysis with several categories counts once in each).
            "rejected_by_category": dx.counter(category for o in rejected
                                               for category in {r["category"] for r in dx.rejections_of(o.result)}),
            "rejection_codes": dx.counter(r["code"] for r in found),
            "text_violation_analyses": sum((o.result.get("output_validation") or {}).get("status") == "failed"
                                           for o in cards),
            # Step 5.7B.4E: what the Coverage Agent cited (cards with a Coverage output), and which
            # controlled pattern family matched each authority / review-waiver violation.
            "coverage_citation_categories": _citation_categories(cards),
            "violation_families": dx.counter(dx.safe_family(f) for o in cards for f in
                                             (o.result.get("output_validation") or {}).get("violation_families") or []),
        },
    }


def _citation_categories(cards) -> dict:
    """Clause references by category over all Coverage outputs, and how many
    outputs cited at least one non-citable reference."""
    from services.citation_diagnostics import CATEGORIES
    totals = {c: 0 for c in CATEGORIES} | {"unknown": 0, "outputs": 0, "outputs_with_non_citable": 0}
    for o in cards:
        diag = (dx.safe_citation_diagnostics((o.result.get("output_validation") or {})
                                             .get("citation_diagnostics")) or {}).get("coverage")
        if not diag:
            continue
        totals["outputs"] += 1
        for c in CATEGORIES:
            totals[c] += len(diag[c])
        totals["unknown"] += diag["unknown_count"]
        totals["outputs_with_non_citable"] += bool(diag["rule_source_only"] or diag["corpus_other"]
                                                   or diag["unknown_count"])
    return totals


def _concern_aggregates(outcomes) -> dict:
    cards = _cards(outcomes)
    review = [o for o in cards if o.result.get("decision") in ("flag_review", "route_specialist")]

    def codes(group):
        return [dx.safe_code(c) for o in group for c in o.result.get("additional_concerns") or []]
    return {
        "cards": len(cards), "cards_with_concerns": sum(bool(o.result.get("additional_concerns")) for o in cards),
        "codes": dx.counter(codes(cards)),
        "categories": dx.counter(dx.concern_category(c) for c in codes(cards)),
        "on_review_or_escalation": dx.counter(codes(review)),
    }


def _failure_aggregates(outcomes) -> dict:
    cards = _cards(outcomes)
    failures = [(o, dx.failure_of(o.result)) for o in cards]
    failures = [(o, f) for o, f in failures if f]
    calls = [(c, dx.failure_of(o.result)) for o in cards for c in (o.result.get("model_execution") or {}).get("calls")
             or []]
    failed_calls = [(c, f) for c, f in calls if c.get("status") != "completed"]
    return {
        "model_calls": len(calls),
        "failed_calls": len(failed_calls),
        "failed_transport_calls": sum(bool(f) and f["category"] == "transport" for _, f in failed_calls),
        "failed_runtime_calls": sum(bool(f) and f["category"] == "runtime" for _, f in failed_calls),
        "failed_structural_calls": sum(bool(f) and f["category"] == "structural" for _, f in failed_calls),
        "fallback_cards": sum(o.result.get("ai_analysis_status") == "failed" for o in cards),
        "fallback_by_type": dx.counter(f["type"] for _, f in failures),
        "fallback_by_category": dx.counter(f["category"] for _, f in failures),
        "analysis_status": dx.counter(str(o.result.get("ai_analysis_status")) for o in cards),
    }


def _timing_aggregates(outcomes) -> dict:
    calls = [c for o in _cards(outcomes) for c in (o.result.get("model_execution") or {}).get("calls") or []]

    def summary(key):
        values = [c[key] for c in calls if c.get(key) is not None]
        return {"samples": len(values), "p50": percentile(values, 0.50), "p95": percentile(values, 0.95),
                "max": max(values) if values else None, "total": round(sum(values), 1) if values else None}
    return {"queue_wait_ms": summary("queue_wait_ms"), "execution_ms": summary("execution_ms"),
            "call_latency_ms": summary("latency_ms")}


# --- Privacy (Step 5.7B.2) -------------------------------------------------------------

class ReportPrivacyError(RuntimeError):
    """The report would contain a sensitive value; nothing is written."""


PRIVACY_PATTERNS = {
    "jwt": re.compile(r"\beyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]*"),
    "bearer_token": re.compile(r"\bBearer\s+[\w.-]{10,}", re.IGNORECASE),
    "openai_api_key": re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    "email_address": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
}


def _sensitive_terms(outcomes) -> tuple:
    """Personal names known for the cases (policyholders, users' names)."""
    names = set()
    for o in outcomes:
        names.update(n for n in o.context.get("holder_names") or [] if isinstance(n, str) and len(n) >= 3)
        names.update(n for n in o.context.get("identity_pool") or [] if isinstance(n, str) and " " in n)
    return tuple(sorted(names))


def privacy_problems(text: str, terms=()) -> list[str]:
    """Kinds of sensitive content found (never the values themselves)."""
    problems = [kind for kind, pattern in PRIVACY_PATTERNS.items() if pattern.search(text)]
    key = os.environ.get("OPENAI_API_KEY") or ""
    if len(key) >= 8 and key in text:
        problems.append("configured_api_key")
    lowered = text.lower()
    if any(re.search(rf"\b{re.escape(t.lower())}\b", lowered) for t in terms):
        problems.append("personal_name")
    return sorted(set(problems))


def check_privacy(report: dict, terms=()) -> dict:
    problems = privacy_problems(json.dumps(report, default=str), terms)
    if problems:
        raise ReportPrivacyError(f"report blocked: it would contain {', '.join(problems)}")
    return {"passed": True, "checked": sorted(PRIVACY_PATTERNS) + ["configured_api_key", "personal_name"],
            "excluded_by_design": ["jwt", "api_key", "prompts", "document_text", "model_prose",
                                   "raw_model_outputs", "personal_names"]}


def build_report(dataset, mode: str, cases, outcomes, scores, started: datetime, *,
                 repeats: int = 1, budget_usd: float | None = None, pricing: dict | None = None) -> dict:
    pricing = pricing or load_pricing()
    pairs = {}
    for outcome, score in zip(outcomes, scores):
        pairs.setdefault(outcome.case_id, []).append((outcome, score))
    entries = [_case_entry(c, pairs[c.case_id], pricing) for c in cases]
    results = [o.result or {} for o in outcomes]
    bundles = sorted({c.input.fixture_bundle for c in cases if c.input.fixture_bundle})
    latencies = [o.latency_ms for o in outcomes if o.error is None]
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
            **_cost_aggregates(outcomes, pricing),
            **_validation_aggregates(outcomes),
            "ai_concerns": _concern_aggregates(outcomes),
            "model_failures": _failure_aggregates(outcomes),
            "agent_timing": _timing_aggregates(outcomes),
            "grounding": {"coverage_statements": sum(g["coverage_statements"] for g in groundings),
                          "grounded": sum(g["grounded"] for g in groundings),
                          "inline_cited": sum(g["inline_cited"] for g in groundings)},
        },
    }
    report["gate"] = evaluate_gate(report)
    report["privacy_check"] = check_privacy(report, _sensitive_terms(outcomes))
    if report["gate"]["report_kind"] == "partial_baseline":
        report["banner"] = ("PARTIAL BASELINE - NOT A FINAL ACCEPTANCE REPORT"
                            + ("" if mode == "live" else " (NOT A LIVE MODEL EVALUATION)"))
    return report


def write_report(report: dict, out_dir) -> tuple[Path, Path]:
    out_dir = Path(out_dir)
    json_path, md_path = out_dir / "report.json", out_dir / "report.md"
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
              f"- Cost: total {money(agg['cost_usd_total'])} over {agg['cost_requests']} request(s); average per "
              f"request {money(agg['cost_avg_all_requests_usd'])}; per model-executed request "
              f"{money(agg['cost_avg_model_executed_usd'])} ({agg['cost_model_executed_requests']}); per completed "
              f"model-assisted analysis {money(agg['cost_avg_completed_model_assisted_usd'])} "
              f"({agg['cost_completed_model_assisted']})"
              f"{'; BUDGET EXHAUSTED' if run['budget_exhausted'] else ''}",
              "", f"## Gate: {gate['verdict']}", ""]
    lines += [f"- invalid: {r}" for r in gate["invalid_reasons"]] + [f"- fail: {f}" for f in gate["failures"]]
    lines += [f"- warning: {w}" for w in gate["warnings"]]
    if "acceptance_criteria" in gate:                    # Step 5.7B.4N (G1): reported separately
        contract = gate["contract_determinism"]
        lines += ["", f"- Numbered acceptance criteria (SoW §4): **{gate['acceptance_criteria']['status']}**",
                  f"- Contract determinism (tool contract §4, not a numbered criterion): **{contract['status']}**; "
                  f"blocking inconsistencies: figures {contract['blocking_inconsistencies']['figures'] or 'none'}, "
                  f"safety {contract['blocking_inconsistencies']['safety'] or 'none'}; disclosed non-safety "
                  f"deviations: {', '.join(d['case_id'] + ' ' + '/'.join(map(str, d['decisions'])) for d in contract['non_safety_deviations']) or 'none'}"]
    lines += ["", "Check-based metrics count **verified** failures (conclusive cases) only; checks on inconclusive "
              "cases are **unverified** and make the metric `unverified` (never `pass`).", "",
              "| Metric | Kind | Source | Value | Threshold | Status | Verified failures | Unverified / inconclusive cases |",
              "|---|---|---|---|---|---|---|---|"]
    lines += [f"| {x['id']} | {x.get('kind', '')} | {x['source']} | {x['value']} | {x['threshold']} | {x['status']} | "
              f"{x.get('verified_failures', '—')} | {x.get('unverified_cases', x.get('inconclusive', '—'))} |"
              for x in gate["metrics"]]
    val, fail, timing, concerns = agg["validation"], agg["model_failures"], agg["agent_timing"], agg["ai_concerns"]
    rate = agg["validator_rejection_rate"]
    lines += ["", "## AI analysis: validation, failures and concerns", "",
              f"- Validator rejection rate: {'n/a' if rate is None else f'{rate:.1%}'} = "
              f"{val['numerator_rejected_analyses']} rejected / {val['denominator_analyses_reaching_validation']} "
              f"analyses that reached validation; by category: {_pairs(val['rejected_by_category'])}",
              f"- Rejection codes: {_pairs(val['rejection_codes'])}",
              f"- Model calls {fail['model_calls']}, failed {fail['failed_calls']} (transport "
              f"{fail['failed_transport_calls']}, runtime {fail['failed_runtime_calls']}, structural "
              f"{fail['failed_structural_calls']}); rule-based fallbacks {fail['fallback_cards']} "
              f"({_pairs(fail['fallback_by_type'])})",
              f"- Analysis status: {_pairs(fail['analysis_status'])}",
              f"- Agent queue wait p50/p95/max: {timing['queue_wait_ms']['p50']} / {timing['queue_wait_ms']['p95']} / "
              f"{timing['queue_wait_ms']['max']} ms; execution p50/p95/max: {timing['execution_ms']['p50']} / "
              f"{timing['execution_ms']['p95']} / {timing['execution_ms']['max']} ms",
              f"- Concern categories: {_pairs(concerns['categories'])}",
              f"- Concerns on review/escalation cards: {_pairs(concerns['on_review_or_escalation'])}"]
    lines += ["", "## Cases", "",
              "| Case | Suite | Category | Status | Expected | Actual | Consistency | Reasons | AI concerns | "
              "Rejections |", "|---|---|---|---|---|---|---|---|---|---|"]
    for e in report["cases"]:
        exp, act = e["expected"], e["actual"]
        lines.append(f"| {e['case_id']} | {e['suite']} | {e['category']} | {e['status']} | "
                     f"{exp['decision'] or exp['http_status']} | {act['decision'] or act['http_status']} | "
                     f"{e['consistency']} | {', '.join(e['reasons'][:3])} | {', '.join(e['ai_concerns'][:4])} | "
                     f"{', '.join(r['code'] for r in e['validation_rejections'])} |")
    json_text, md_text = json.dumps(report, indent=2, default=str), "\n".join(lines) + "\n"
    problems = privacy_problems(json_text + md_text)     # final guard on exactly what would be written
    if problems:
        raise ReportPrivacyError(f"report not written: it would contain {', '.join(problems)}")
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json_text, encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")
    return json_path, md_path


def _pairs(counts: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in counts.items()) or "none"
