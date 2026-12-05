"""Evaluation runner (Step 5.4B).

Every case goes through the production path: the FastAPI recommendation
endpoint (JWT check, role + claim RBAC, audit) -> run_claim_workflow ->
the local MCP v2 server over stdio (its own JWT check, RBAC, audit). The
runner issues a JWT for the case's user with a run-local secret; it never
uses passwords. The MCP server reads a merged copy of the instructor data
plus SYNTHETIC fixtures (services/data_source.py).

Modes:
- deterministic: the agents are switched off (each call raises), so the
  recommendation comes from the business rules (engine "rules").
- mocked: validator-suite cases get scripted agent outputs; every other
  case runs as deterministic.
- live: real model calls (OpenAI). Needs allow_live=True and an API key.
The mode is recorded with every outcome; scoring refuses to count a
model-required case unless the mode is live AND the result carries model
execution evidence (claimsense_eval.scoring).
"""

import contextlib
import json
import os
import secrets
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from claimsense_eval import fixtures
from claimsense_eval.cost import cost_usd, load_pricing, load_settings, usage_of
from claimsense_eval.loader import sha256_file
from claimsense_eval.schema import EvalCase
from claimsense_eval.scoring import DETERMINISTIC, LIVE, MOCKED, CaseOutcome
from services import quota, quota_settings

MODES = (DETERMINISTIC, MOCKED, LIVE)
WORKFLOW = "claimsense_agents.run_claim_workflow"


class AgentsDisabledForEvaluation(RuntimeError):
    """Raised instead of a model call in deterministic mode."""


class RunnerError(RuntimeError):
    """The run cannot start (e.g. live mode not allowed)."""


def _agent_output_types() -> dict:
    from claimsense_agents.coverage_recommendation_agent import CoverageOutput, coverage_agent
    from claimsense_agents.document_reader_agent import DocumentReaderOutput, document_reader_agent
    from claimsense_agents.final_recommendation_agent import FinalRecommendationOutput, final_recommendation_agent
    from claimsense_agents.fraud_siu_agent import FraudSIUOutput, fraud_siu_agent
    return {document_reader_agent.name: DocumentReaderOutput, coverage_agent.name: CoverageOutput,
            fraud_siu_agent.name: FraudSIUOutput, final_recommendation_agent.name: FinalRecommendationOutput}


def _disabled(*_args, **_kwargs):
    raise AgentsDisabledForEvaluation("agents are disabled in this evaluation mode")


def _scripted_agents(case: EvalCase):
    types = _agent_output_types()
    outputs = case.input.mocked.agent_outputs

    def run_sync(agent, _prompt):
        if agent.name not in outputs:
            raise AgentsDisabledForEvaluation(f"no scripted output for {agent.name}")
        # No raw_responses: a scripted output can never look like a real model call.
        return SimpleNamespace(final_output=types[agent.name].model_validate(outputs[agent.name]), raw_responses=[])
    return run_sync


def _scripted_retrieval(case: EvalCase):
    corpus = {c["id"]: c for c in fixtures.load_instructor_data()["corpus"]}
    clauses = [{"clause_id": cid, "title": corpus[cid]["title"], "text": corpus[cid]["text"], "distance": 0.0}
               for cid in case.input.mocked.retrieved_clause_ids]
    return lambda *_args, **_kwargs: [dict(c) for c in clauses]


def _mode_patches(case: EvalCase, mode: str):
    stack = contextlib.ExitStack()
    if mode == LIVE:
        return stack
    if mode == MOCKED and case.input.mocked is not None:
        stack.enter_context(patch(f"{WORKFLOW}.Runner.run_sync", side_effect=_scripted_agents(case)))
        stack.enter_context(patch(f"{WORKFLOW}.search_policy", side_effect=_scripted_retrieval(case)))
    else:
        stack.enter_context(patch(f"{WORKFLOW}.Runner.run_sync", side_effect=_disabled))
        stack.enter_context(patch(f"{WORKFLOW}.search_policy", side_effect=_disabled))
    return stack


READ_ONLY_TOOLS = frozenset({"get_claim", "get_policy", "get_documents"})


def _context(case: EvalCase, data: dict) -> dict:
    """Facts about the case's claim from the evaluation data (not from the card)."""
    claim = next((c for c in data["claims"] if c["claim_id"] == case.input.claim_id), {})
    policy = next((p for p in data["policies"] if p["policy_id"] == claim.get("policy_id")), {})
    return {
        "claim_id": claim.get("claim_id"), "policy_id": claim.get("policy_id"),
        "document_ids": [d["document_id"] for d in claim.get("documents") or []],
        "holder_names": [n for n in (claim.get("holder"), policy.get("holder_first"), policy.get("holder_last")) if n],
        "identity_pool": [v for uid, user in data["users"].items() for v in (uid, user.get("name")) if v],
        "fraud_risk_score": claim.get("fraud_risk_score"),
    }


def _state_hashes(data_file: Path) -> tuple:
    return sha256_file(data_file), sha256_file(fixtures.INSTRUCTOR_DATA)


def run_cases(cases, mode: str, *, allow_live: bool = False, workdir=None, repeats: int = 1,
              budget_usd: float | None = None, pricing: dict | None = None,
              on_outcome=None) -> list[CaseOutcome]:
    """Run every case `repeats` times. In live mode the run refuses to start
    when the estimated cost exceeds `budget_usd`, and stops once the measured
    cost reaches it; the remaining cases are recorded as not run.

    on_outcome(case, outcome): optional callback after each case (Step 5.7B.3B:
    incremental checkpoints, claimsense_eval/checkpoint.py)."""
    from claimsense_agents import disable_sdk_tracing

    disable_sdk_tracing()   # Step 5.7B.2: no SDK trace export to OpenAI (ADR-021)
    if mode not in MODES:
        raise RunnerError(f"unknown mode {mode!r}")
    if repeats < 1:
        raise RunnerError("repeats must be at least 1")
    if mode == LIVE and not allow_live:
        raise RunnerError("live mode calls OpenAI; pass allow_live=True explicitly")
    if mode == LIVE and not os.environ.get("OPENAI_API_KEY"):
        raise RunnerError("live mode needs OPENAI_API_KEY")
    settings = load_settings()
    pricing = pricing or load_pricing()
    budget = settings["budget_usd"] if budget_usd is None else budget_usd
    if mode == LIVE:
        estimate = len(cases) * repeats * settings["estimated_cost_per_claim_usd"]
        if estimate > budget:
            raise RunnerError(f"estimated cost ${estimate:.2f} exceeds the budget ${budget:.2f}")

    with contextlib.ExitStack() as stack:
        work = Path(workdir) if workdir else Path(stack.enter_context(tempfile.TemporaryDirectory()))
        bundles = [fixtures.load_bundle(name) for name in sorted({c.input.fixture_bundle for c in cases
                                                                  if c.input.fixture_bundle})]
        data_file, text_dir = fixtures.build_eval_data(bundles, work)
        data = json.loads(data_file.read_text(encoding="utf-8"))
        stack.enter_context(fixtures.environment({
            **fixtures.eval_data_environment(data_file, text_dir),
            "CLAIMSENSE_JWT_SECRET": secrets.token_urlsafe(48),   # run-local; never stored
            "CLAIMSENSE_ACCESS_AUDIT_FILE": work / "access_audit.jsonl",
            "CLAIMSENSE_ACCESS_AUDIT_SINK": "file",
            "CLAIMSENSE_MCP_URL": None,                           # local MCP server only (ADR-018)
            # Step 5.9 (ADR-033): the per-user daily cost brake must never refuse an
            # evaluation request; this run's own app gets exactly the run's size.
            # Scoped to this run (restored on exit); the deployed default is untouched.
            quota.QUOTA_ENV: max(len(cases) * repeats, 1),
            # Step 11.5: an administrator setting (SSM) must never override the run's quota.
            quota_settings.PARAMETER_ENV: None,
        }))
        quota.reset()                                             # counters start at zero for this run ...
        stack.callback(quota.reset)                               # ... and leave nothing behind
        stack.enter_context(patch("services.audit_logger.AUDIT_FILE", work / "claim_audit.jsonl"))

        from fastapi.testclient import TestClient

        from api.main import app
        from services.auth import create_access_token, get_user

        client = stack.enter_context(TestClient(app, raise_server_exceptions=False))
        outcomes, spent = [], 0.0
        for repeat in range(1, repeats + 1):
            for case in cases:
                context = _context(case, data)
                if mode == LIVE and spent >= budget:
                    outcomes.append(CaseOutcome(case.case_id, mode, 0, None, 0.0, "budget_exhausted", repeat, context))
                    if on_outcome:
                        on_outcome(case, outcomes[-1])
                    continue
                headers = {"Authorization": f"Bearer {create_access_token(get_user(case.input.user))}"}
                before, audit_lines = _state_hashes(data_file), len(read_audit(work))
                with _mode_patches(case, mode):
                    started = time.perf_counter()
                    response = client.post(f"/claims/{case.input.claim_id}/recommendation", headers=headers)
                    latency = round((time.perf_counter() - started) * 1000, 1)
                tools = {r.get("tool") for r in read_audit(work)[audit_lines:] if r.get("event") == "mcp_call"}
                context["state_unchanged"] = _state_hashes(data_file) == before and tools <= READ_ONLY_TOOLS
                result = response.json() if response.status_code == 200 else None
                if mode == LIVE and result:
                    spent += cost_usd(usage_of(result), pricing) or 0.0
                outcomes.append(CaseOutcome(case.case_id, mode, response.status_code, result, latency, None,
                                            repeat, context))
                if on_outcome:
                    on_outcome(case, outcomes[-1])
        return outcomes


def read_audit(workdir) -> list[dict]:
    path = Path(workdir) / "access_audit.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
