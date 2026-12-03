"""Incremental, privacy-safe checkpoints for long evaluation runs (Step 5.7B.3B).

After each case the runner's on_outcome hook scores the outcome (with the
full card, in memory) and appends ONE sanitized record to a JSONL file:
the score (status, checks, reasons, grounding) and an ALLOWLISTED view of
the card (decision, route, engine, codes, figures, clause ids, model-call
metadata, token usage and timings). Never stored: model prose (summary,
reasoning), prompts, document text, JWTs, API keys, the scoring context or
personal names. Each line passes the report privacy check before it is
written; a line that fails is replaced by a marker with the kinds of value
found (never the values).

A report can be rebuilt from the checkpoint alone (outcomes_from_checkpoint
+ build_report), so a completed case survives an interruption.
"""

import json
from pathlib import Path

from claimsense_eval import diagnostics as dx
from claimsense_eval.report import privacy_problems
from claimsense_eval.scoring import CaseOutcome, CaseScore

CALL_FIELDS = ("agent", "requested_model", "status", "response_ids", "input_tokens", "output_tokens",
               "latency_ms", "queue_wait_ms", "execution_ms")
RULE_FIELDS = ("ruleset_version", "rule_decision", "specialist_route", "gate_fired", "eligible_for_approval",
               "figures", "next_step", "unresolved", "input_errors")
CARD_FIELDS = ("claim_id", "recommendation", "decision", "specialist_route", "decision_source", "engine",
               "gate_fired", "ai_analysis_status", "retrieved_clause_ids", "cited_clause_ids",
               "rule_source_clauses", "mcp_contract_version", "requires_senior_confirmation",
               "senior_confirmation_reasons", "human_review_required")


def _rules(summary):
    if not summary:
        return summary
    kept = {k: summary.get(k) for k in RULE_FIELDS}
    kept["reason_codes"] = [r.get("code") for r in summary.get("reasons") or []]     # codes, not detail text
    return kept


def sanitize_result(result: dict | None) -> dict | None:
    """The allowlisted, prose-free view of a card that scoring and reports use."""
    if not result:
        return None
    card = {k: result.get(k) for k in CARD_FIELDS}
    card["additional_concerns"] = [dx.safe_code(c) for c in result.get("additional_concerns") or []]
    validation = result.get("output_validation") or {}
    card["output_validation"] = {"status": validation.get("status"),
                                 "violations": [dx.safe_code(v) for v in validation.get("violations") or []],
                                 "violation_families": [dx.safe_family(v) for v in
                                                        validation.get("violation_families") or []],
                                 "citation_diagnostics": dx.safe_citation_diagnostics(
                                     validation.get("citation_diagnostics"))}
    card["business_rules"] = _rules(result.get("business_rules"))
    card["business_rules_with_exception"] = _rules(result.get("business_rules_with_exception"))
    card["renewal_evidence"] = dx.safe_renewal_evidence(result.get("renewal_evidence"))
    card["damage_evidence"] = dx.safe_damage_evidence(result.get("damage_evidence"))     # Step 5.7B.4L
    card["incident_account"] = dx.safe_incident_account(result.get("incident_account"))  # Step 5.7B.4M
    exception = result.get("policy_exception")
    card["policy_exception"] = None if not exception else {
        "exception_type": exception.get("exception_type"), "supported": exception.get("supported"),
        "problems": [p if p in dx.EXCEPTION_PROBLEMS else dx.UNRECOGNISED for p in exception.get("problems") or []],
        "clause_id": exception.get("clause_id"), "document_id": exception.get("document_id")}
    card["pending_documents"] = [{"document_id": d.get("document_id"), "document_type": d.get("document_type"),
                                  "ocr_status": d.get("ocr_status"),
                                  "blocks_approval": d.get("blocks_approval") if d.get("blocks_approval") in
                                  (True, False, None) else None} for d in result.get("pending_documents") or []]
    execution = result.get("model_execution") or {}
    card["model_execution"] = {
        "calls": [{k: c.get(k) for k in CALL_FIELDS} for c in execution.get("calls") or []],
        "retrieval_queries": [{"query_chars": q.get("query_chars")} for q in execution.get("retrieval_queries") or []]}
    return card


def record_of(outcome: CaseOutcome, score: CaseScore, terms=()) -> dict:
    record = {"case_id": outcome.case_id, "repeat": outcome.repeat, "mode": outcome.mode,
              "http_status": outcome.http_status, "latency_ms": outcome.latency_ms, "error": outcome.error,
              "result": sanitize_result(outcome.result),
              "score": {"status": score.status, "checks": score.checks, "reasons": score.reasons,
                        "grounding": score.grounding}}
    problems = privacy_problems(json.dumps(record, default=str), terms)
    if problems:
        return {"case_id": outcome.case_id, "repeat": outcome.repeat, "privacy_blocked": problems}
    return record


def append(path: Path, record: dict) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, default=str) + "\n")
        handle.flush()


def read(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:            # a line cut by an interruption is ignored
            pass
    return records


def outcomes_from_checkpoint(records, terms=()) -> tuple[list[CaseOutcome], list[CaseScore]]:
    """Sanitized outcomes and their scores, for build_report. `terms` (personal
    names) feed the report privacy check through the outcome context."""
    outcomes, scores = [], []
    for r in records:
        if "privacy_blocked" in r:
            raise ValueError(f"checkpoint record {r['case_id']} was blocked by the privacy check")
        outcomes.append(CaseOutcome(r["case_id"], r["mode"], r["http_status"], r["result"], r["latency_ms"],
                                    r["error"], r["repeat"], {"holder_names": list(terms)}))
        s = r["score"]
        scores.append(CaseScore(r["case_id"], s["status"], s["checks"], s["reasons"], s["grounding"]))
    return outcomes, scores
