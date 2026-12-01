"""Live integration smoke test (Step 5.7B.3A, kept in Step 5.7B.3B).

Exercises the whole application path in one process and checks integration,
not AI quality:
  1 authorized claim (warm-up), 5 sequential authorized claims, 3 concurrent
  authorized claims (different users), 1 unauthorized request, then graceful
  application shutdown.
Path: FastAPI app with its lifespan (TestClient) -> JWT + RBAC -> local MCP
v2 server (stdio) -> ChromaDB retrieval -> the four agents on the dedicated
agent thread -> deterministic validation and combination.

Checks: HTTP statuses, no event-loop/HTTP-client lifecycle or transport
failure, a real provider response id on every completed call, request and
RBAC isolation (card claim id, MCP audit records per request), the
unauthorized request reaching neither MCP nor the model, SDK tracing off (a
spy processor plus a counting stand-in for the SDK's OpenAI exporter, so no
trace can leave the process), complete shutdown cleanup, bounded resources,
queue-wait and execution time on every call, budget, and a privacy check
of the written evidence.

Modes (exactly one is required):
  --allow-live   REAL OpenAI calls (costs money). Loads .env without
                 overriding existing variables; the key is never printed.
                 Requires a clean, committed working tree.
  --simulate     The local OpenAI-compatible server from tests/support/
                 (no network, no cost). Retrieval is replaced by a fixed
                 clause so all four agents run; only for checking this
                 script and the integration plumbing.

Usage (from the project root):
  python scripts/live_integration_smoke.py --simulate
  python scripts/live_integration_smoke.py --allow-live --budget 1.00

Evidence: <out>/smoke.json (results, checks, codes, timings, costs; no
prompts, model prose, document text, tokens or names), console.log
(workflow progress lines), access_audit.jsonl and decision_log.jsonl (this
run only; the real logs/ are never written). --out must not exist.
Exit codes: 0 all checks passed, 1 a check failed, 2 the run did not start.
"""

import argparse
import asyncio
import gc
import io
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SINGLE = "W1-A01"
SEQUENTIAL = ("W1-A03", "W1-A04", "W1-F01", "W1-F02", "W1-R01")
CONCURRENT = ("W1-R02", "W1-R03", "W2-F06")                 # carol, eve, alice
UNAUTHORIZED = ("alice", "CLM-2024-2895")                    # david's claim
AUTHORIZED_REQUESTS = 1 + len(SEQUENTIAL) + len(CONCURRENT)
SIMULATED_CLAUSES = [{"clause_id": "CLS-COLL-001", "title": "Collision coverage",
                      "text": "Collision coverage applies to direct physical damage.", "distance": 0.1}]


def parse(argv):
    parser = argparse.ArgumentParser(prog="python scripts/live_integration_smoke.py")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--allow-live", action="store_true", help="make REAL OpenAI calls (costs money)")
    mode.add_argument("--simulate", action="store_true", help="use the local simulated OpenAI server")
    parser.add_argument("--budget", type=float, default=1.00, help="USD ceiling (default 1.00)")
    parser.add_argument("--out", default=None, help="evidence directory (must not exist)")
    return parser.parse_args(argv)


def refuse(message) -> int:
    print(f"Smoke test not started: {message}", file=sys.stderr)
    return 2


def main(argv=None) -> int:
    args = parse(argv)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from claimsense_eval.cost import load_settings
    estimate = AUTHORIZED_REQUESTS * load_settings()["estimated_cost_per_claim_usd"]
    if args.allow_live and estimate > args.budget:
        return refuse(f"estimated cost ${estimate:.2f} exceeds the budget ${args.budget:.2f}")
    out = Path(args.out or f"reports/smoke-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
                                     f"{'-simulated' if args.simulate else ''}").resolve()
    if out.exists():
        return refuse(f"{out} already exists (evidence is never overwritten)")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True,
                                text=True).stdout.strip())
    if args.allow_live and dirty:
        return refuse("a live run needs a clean, committed working tree")

    if args.simulate:
        sys.path.insert(0, str(ROOT / "tests"))
        from support.fake_openai import FakeOpenAI
        os.environ.update(OPENAI_API_KEY="test-key-not-real", OPENAI_BASE_URL=FakeOpenAI().start().base_url)
    else:
        from dotenv import load_dotenv
        os.environ.pop("OPENAI_BASE_URL", None)              # the real OpenAI API
        load_dotenv(ROOT / ".env", override=False)
        if not os.environ.get("OPENAI_API_KEY"):
            return refuse("OPENAI_API_KEY is not set (environment or .env)")
    out.mkdir(parents=True)
    os.environ.update({"CLAIMSENSE_JWT_SECRET": secrets.token_urlsafe(48),        # run-local, never stored
                       "CLAIMSENSE_ACCESS_AUDIT_FILE": str(out / "access_audit.jsonl"),
                       "CLAIMSENSE_ACCESS_AUDIT_SINK": "file",
                       "OPENAI_AGENTS_DISABLE_TRACING": "false"})  # the application itself must disable tracing
    os.environ.pop("CLAIMSENSE_MCP_URL", None)                    # local MCP v2 server
    return run(out, head, dirty, args.budget, "simulated" if args.simulate else "live")


def run(out: Path, head: str, dirty: bool, budget: float, mode: str) -> int:
    # Tracing spy and exporter safety net, installed before the application is imported.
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
    import services.audit_logger
    services.audit_logger.AUDIT_FILE = out / "decision_log.jsonl"   # never the real logs/
    from fastapi.testclient import TestClient

    import claimsense_agents.run_claim_workflow as wf
    from api.main import app
    from claimsense_agents import agent_executor
    from claimsense_eval import diagnostics as dx
    from claimsense_eval.cost import cost_usd, load_pricing, load_settings, usage_of
    from claimsense_eval.loader import load_dataset
    from claimsense_eval.report import privacy_problems
    from services.auth import create_access_token, get_user

    pricing, per_claim = load_pricing(), load_settings()["estimated_cost_per_claim_usd"]
    cases = {c.case_id: c for c in load_dataset(ROOT / "evals/datasets/instructor_w1_w2.jsonl").cases}
    data = json.loads((ROOT / "data/instructor/claimsense_data.json").read_text())
    names = sorted({n for p in data["policies"] for n in (p.get("holder_first"), p.get("holder_last")) if n}
                   | {u["name"] for u in data["users"].values()}
                   | {c["holder"] for c in data["claims"] if c.get("holder")})
    searches, spent, lock = {"n": 0}, {"usd": 0.0}, threading.Lock()
    real_search = wf.search_policy

    def counting_search(*a, **k):                    # wraps retrieval to count it (simulated: fixed clause)
        searches["n"] += 1
        return [dict(c) for c in SIMULATED_CLAUSES] if mode == "simulated" else real_search(*a, **k)

    wf.search_policy = counting_search

    def snapshot(label):
        time.sleep(0.2)                              # let closed sockets and pipes settle
        gc.collect()
        loops = sum(1 for o in gc.get_objects() if isinstance(o, asyncio.AbstractEventLoop) and not o.is_closed())
        fds = len(os.listdir("/proc/self/fd")) if Path("/proc/self/fd").exists() else None
        return {"at": label, "fds": fds, "open_event_loops": loops, "threads": threading.active_count(),
                "agent_threads": sum(t.name == agent_executor.THREAD_NAME for t in threading.enumerate())}

    def audit():
        path = out / "access_audit.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def decisions():
        path = out / "decision_log.jsonl"
        return path.read_text().count("\n") if path.exists() else 0

    def request(client, phase, case_id=None, user=None, claim_id=None, expected_http=200):
        case = cases.get(case_id)
        user, claim_id = user or case.input.user, claim_id or case.input.claim_id
        with lock:
            if expected_http == 200 and spent["usd"] + per_claim > budget:
                return {"phase": phase, "case_id": case_id, "skipped": "budget_safeguard"}
        started = time.perf_counter()
        response = client.post(f"/claims/{claim_id}/recommendation",
                               headers={"Authorization": f"Bearer {create_access_token(get_user(user))}"})
        latency = round((time.perf_counter() - started) * 1000, 1)
        result = response.json() if response.status_code == 200 else {}
        calls = (result.get("model_execution") or {}).get("calls") or []
        cost = (cost_usd(usage_of(result), pricing) or 0.0) if result else 0.0
        with lock:
            spent["usd"] += cost
        return {
            "phase": phase, "case_id": case_id, "user": user, "claim_id": claim_id,
            "request_id": response.headers.get("X-Request-ID"), "http_status": response.status_code,
            "expected_http": expected_http, "latency_ms": latency, "card_claim_id": result.get("claim_id"),
            "decision": result.get("decision"), "specialist_route": result.get("specialist_route"),
            "expected_decision": case.expectations.decision if case else None,
            "expected_route": case.expectations.specialist_route if case else None,
            "engine": result.get("engine"), "ai_analysis_status": result.get("ai_analysis_status"),
            "ai_concerns": [dx.safe_code(c) for c in result.get("additional_concerns") or []],
            "validation_rejections": dx.rejections_of(result) if result else [],
            "ai_failure": dx.failure_of(result) if result else None,
            "calls": [{"agent": c["agent"], "status": c["status"], "response_ids": len(c["response_ids"]),
                       "response_id_format_ok": all(r.startswith("resp_") for r in c["response_ids"]),
                       "input_tokens": c["input_tokens"], "output_tokens": c["output_tokens"],
                       "queue_wait_ms": c.get("queue_wait_ms"), "execution_ms": c.get("execution_ms"),
                       "latency_ms": c["latency_ms"]} for c in calls],
            "_response_ids": [r for c in calls for r in c["response_ids"]],   # uniqueness check only
            "embedding_queries": len((result.get("model_execution") or {}).get("retrieval_queries") or []),
            "retrieved_clause_ids": result.get("retrieved_clause_ids", []),
            "cited_clause_ids": result.get("cited_clause_ids", []),
            "cost_usd": cost,
        }

    log, resources, results = io.StringIO(), [snapshot("process start")], []
    started = datetime.now(timezone.utc)
    with redirect_stdout(log):                       # workflow progress lines -> console.log
        with TestClient(app) as client:
            results.append(request(client, "single", SINGLE))
            resources.append(snapshot("after single claim (warm-up)"))
            for case_id in SEQUENTIAL:
                results.append(request(client, "sequential", case_id))
            resources.append(snapshot("after sequential claims"))
            wall = time.perf_counter()
            with ThreadPoolExecutor(max_workers=len(CONCURRENT)) as pool:
                results += list(pool.map(lambda cid: request(client, "concurrent", cid), CONCURRENT))
            concurrent_wall_ms = round((time.perf_counter() - wall) * 1000, 1)
            resources.append(snapshot("after concurrent claims"))
            before = (agent_executor.stats()["calls"], searches["n"], len(audit()), decisions())
            denied = request(client, "unauthorized", None, *UNAUTHORIZED, expected_http=403)
            after = (agent_executor.stats()["calls"], searches["n"], len(audit()), decisions())
            denied.update({
                "mcp_records_for_request": len([r for r in audit() if r.get("event") == "mcp_call"
                                                and r.get("request_id") == denied["request_id"]]),
                "agent_calls_during_request": after[0] - before[0],
                "retrieval_calls_during_request": after[1] - before[1],
                "decision_log_records_during_request": after[3] - before[3],
                "authorization_audit": [{"event": r["event"], "result": r.get("result"),
                                         "reason_code": r.get("reason_code")} for r in audit()[before[2]:]]})
            results.append(denied)
            stats = agent_executor.stats()
        cleanup = agent_executor.last_cleanup()     # set by the FastAPI lifespan shutdown
    resources.append(snapshot("after application shutdown"))
    get_trace_provider().force_flush()
    (out / "console.log").write_text(log.getvalue())

    authorized = [r for r in results if r["phase"] != "unauthorized" and "skipped" not in r]
    response_ids = [i for r in authorized for i in r.pop("_response_ids")]
    denied.pop("_response_ids", None)
    mcp = [r for r in audit() if r.get("event") == "mcp_call"]
    isolation = []
    for r in authorized:
        own = [m for m in mcp if m.get("request_id") == r["request_id"]]
        isolation.append({"case_id": r["case_id"], "card_matches_claim": r["card_claim_id"] == r["claim_id"],
                          "mcp_records": len(own), "mcp_user_and_claim_match": bool(own) and all(
                              (m["user_id"], m["resource_id"]) == (r["user"], r["claim_id"]) for m in own)})
    calls = [c for r in authorized for c in r["calls"]]
    warm = resources[1]
    checks = {
        "all_requests_run": len(authorized) == AUTHORIZED_REQUESTS,
        "http_status_as_expected": all(r["http_status"] == r["expected_http"] for r in results if "skipped" not in r),
        "no_lifecycle_or_transport_failure": all(r["ai_failure"] is None or r["ai_failure"]["category"] == "structural"
                                                 for r in authorized),
        "every_completed_call_has_a_provider_response_id": all(
            c["response_ids"] >= 1 and c["response_id_format_ok"] for c in calls if c["status"] == "completed"),
        "response_ids_unique_across_requests": len(response_ids) == len(set(response_ids)),
        "no_failed_model_calls": bool(calls) and all(c["status"] == "completed" for c in calls),
        "request_and_rbac_isolation": all(i["card_matches_claim"] and i["mcp_user_and_claim_match"]
                                          for i in isolation),
        "unauthorized_reached_neither_mcp_nor_openai": denied.get("http_status") == 403
        and denied["mcp_records_for_request"] == 0 and denied["agent_calls_during_request"] == 0
        and denied["retrieval_calls_during_request"] == 0,
        "tracing_disabled": trace == {"traces": 0, "spans": 0, "exports": 0},
        "cleanup_complete": cleanup == {"http_client_closed": True, "loop_closed": True, "thread_stopped": True},
        "agent_loop_and_thread_gone_after_shutdown": resources[-1]["open_event_loops"] == resources[0][
            "open_event_loops"] and resources[-1]["agent_threads"] == 0,
        # After warm-up: no new event loops or agent threads; descriptors may move by a few
        # (ChromaDB, MCP subprocess pipes) but must not grow with each claim.
        "resources_bounded": all(r["open_event_loops"] == warm["open_event_loops"] and r["agent_threads"] == 1
                                 for r in resources[1:4])
        and (warm["fds"] is None or resources[3]["fds"] - warm["fds"] <= 8),
        "queue_and_execution_time_recorded": bool(calls) and all(
            c["queue_wait_ms"] is not None and c["execution_ms"] is not None for c in calls),
        "within_budget": spent["usd"] <= budget,
    }

    def summary(values):
        values = sorted(v for v in values if v is not None)
        return {"p50": values[len(values) // 2], "max": values[-1]} if values else None

    report = {
        "kind": "live integration smoke test", "mode": mode, "commit": head, "working_tree_dirty": dirty,
        "started": started.isoformat(), "finished": datetime.now(timezone.utc).isoformat(),
        "python": sys.version.split()[0], "model": wf.model_config_summary(), "budget_usd": budget,
        "pricing_version": pricing.get("pricing_version"), "checks": checks, "isolation": isolation,
        "requests": results, "resources": resources, "cleanup": cleanup, "tracing": trace,
        "agent_thread_stats": stats, "concurrent_wall_ms": concurrent_wall_ms,
        "totals": {"authorized_requests": len(authorized), "model_calls": len(calls),
                   "completed_calls": sum(c["status"] == "completed" for c in calls),
                   "response_ids": len(response_ids),
                   "input_tokens": sum(c["input_tokens"] or 0 for c in calls),
                   "output_tokens": sum(c["output_tokens"] or 0 for c in calls),
                   "embedding_queries": sum(r["embedding_queries"] for r in authorized),
                   "estimated_cost_usd": round(spent["usd"], 6),
                   "queue_wait_ms": summary(c["queue_wait_ms"] for c in calls),
                   "execution_ms": summary(c["execution_ms"] for c in calls),
                   "request_latency_ms": sorted(r["latency_ms"] for r in authorized)},
    }
    text = json.dumps(report, indent=2, default=str)
    problems = privacy_problems(text + log.getvalue(), names)
    if problems:                                     # kinds only, never the values
        (out / "console.log").unlink()
        print(f"Privacy check failed ({', '.join(problems)}); smoke.json not written.", file=sys.stderr)
        return 1
    (out / "smoke.json").write_text(json.dumps({**report, "privacy_check": "passed"}, indent=2, default=str))
    failed = [name for name, ok in checks.items() if not ok]
    print(f"{mode} smoke test: {len(checks) - len(failed)}/{len(checks)} checks passed"
          f"{'' if not failed else '; FAILED: ' + ', '.join(failed)}; "
          f"{report['totals']['model_calls']} model calls; estimated cost ${spent['usd']:.4f}; evidence {out}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
