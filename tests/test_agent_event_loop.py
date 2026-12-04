"""Step 5.7B.1: event loop / shared HTTP client lifecycle (ADR-020).

Live run 5.7A failed 63 of 127 agent-running cases with
"RuntimeError: <asyncio.locks.Event> is bound to a different event loop":
the SDK's process-wide async HTTP client kept a pooled connection bound to
the previous claim's event loop. These tests run the REAL OpenAI Agents SDK
(Runner.run_sync, shared HTTP client, keep-alive pooling), the real workflow,
the real stdio MCP server, JWT and RBAC against a LOCAL OpenAI-compatible
server (tests/support/fake_openai.py). No call reaches OpenAI: tracing is
switched off and OPENAI_BASE_URL points at the local server. Retrieval
(ChromaDB + embeddings) is out of scope and patched.
"""

import asyncio
import gc
import io
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest
from agents import Runner
from agents.models import openai_provider
from agents.tracing import get_trace_provider, set_tracing_disabled
from support.fake_openai import FakeOpenAI

from claimsense_agents import agent_executor
from claimsense_agents import run_claim_workflow as wf
from mcp_client.client import MCPToolError
from services.auth import AuthenticatedUser, create_access_token
from services.request_context import current_access_token, current_request_id, current_user_id, request_context

ROOT = Path(__file__).resolve().parents[1]
CLAUSES = [{"clause_id": "CLS-COLL-001", "title": "Collision", "text": "Collision is covered.", "distance": 0.1}]
# Instructor claims that run all four agents; the user is assigned to the claim.
FULL = [("alice", "CLM-2024-1800"), ("alice", "CLM-2024-3041"), ("alice", "CLM-2024-2749"),
        ("david", "CLM-2024-2311"), ("david", "CLM-2024-2895"), ("carol", "CLM-2024-2603")]
GROUPS = {"alice": "adjuster", "david": "adjuster", "bob": "senior-adjuster", "carol": "fraud-investigator"}
AGENTS = ["Document Reader Agent", "Coverage Agent", "ClaimSense Fraud SIU Agent", "ClaimSense Final Recommendation Agent"]


def open_event_loops() -> int:
    return sum(1 for o in gc.get_objects() if isinstance(o, asyncio.AbstractEventLoop) and not o.is_closed())


def open_fds() -> int:
    return len(os.listdir("/proc/self/fd"))


def agent_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == agent_executor.THREAD_NAME]


@pytest.fixture
def no_tracing():
    """Belt and braces: the SDK trace exporter would otherwise send to OpenAI."""
    provider = get_trace_provider()
    previous = provider._manual_disabled
    set_tracing_disabled(True)
    yield
    provider.set_disabled(previous)


@pytest.fixture
def fake_openai(api_env, monkeypatch, no_tracing):
    agent_executor.shutdown()            # start every test without an agent thread
    agent_executor.reset_stats()
    server = FakeOpenAI().start()
    monkeypatch.setenv("OPENAI_BASE_URL", server.base_url)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    monkeypatch.setattr("claimsense_agents.run_claim_workflow.search_policy", lambda *a, **k: list(CLAUSES))
    yield server
    agent_executor.shutdown()
    server.stop()


def token(user):
    return create_access_token(AuthenticatedUser(user, user.title(), GROUPS[user]))


def run_direct(user, claim_id, request_id="req"):
    """The workflow exactly as the API runs it, minus HTTP (output silenced)."""
    with request_context(user, request_id, GROUPS[user], access_token=token(user)), redirect_stdout(io.StringIO()):
        return wf.run_claim_workflow(claim_id)


def assert_model_assisted(result, server):
    calls = result["model_execution"]["calls"]
    assert [c["agent"] for c in calls] == AGENTS, result["claim_id"]
    assert all(c["status"] == "completed" and len(c["response_ids"]) == 1 for c in calls), calls
    assert result["ai_analysis_status"] == "validated", result["claim_id"]
    # Every response this card cites was produced for THIS claim's prompt (the
    # Final agent's prompt carries no claim id; its response id is still unique).
    owners = [server.response_claims()[c["response_ids"][0]] for c in calls]
    assert owners[:3] == [[result["claim_id"]]] * 3 and owners[3] == []


# 1. Reproduction of the original defect, and the fix --------------------------------------------

def test_1a_without_the_agent_thread_the_original_defect_reproduces(fake_openai, monkeypatch):
    """Guard for the harness: the pre-fix call path (Runner.run_sync on the
    request thread) must fail here exactly as in live run 5.7A."""
    monkeypatch.setattr(openai_provider, "_http_client", None)     # a fresh SDK client; restored after
    errors = []

    # Every event loop the pre-fix path creates, held by a strong reference. Counting
    # them through gc.get_objects() made the result depend on GC timing: abandoned open
    # loops are cyclic garbage, so a cycle collection before the count hid them (CI run
    # 47425153938: 2 instead of 6). Holding them measures the defect itself.
    created = []
    policy = asyncio.get_event_loop_policy()
    real_new_event_loop = policy.new_event_loop

    def recording_new_event_loop():
        loop = real_new_event_loop()
        created.append(loop)
        return loop

    monkeypatch.setattr(policy, "new_event_loop", recording_new_event_loop)

    def direct(fn, *args, timing=None):                             # the pre-fix call path
        try:
            return fn(*args)
        except Exception as error:
            errors.append(f"{type(error).__name__}: {error}")
            raise

    monkeypatch.setattr(wf, "run_on_agent_thread", direct)
    results = []
    try:
        worker = threading.Thread(target=lambda: results.extend(run_direct(u, c) for u, c in FULL))
        worker.start()
        worker.join()

        failed = [r["claim_id"] for r in results if r["ai_analysis_status"] != "validated"]
        assert len(failed) >= 2, results
        assert any("bound to a different event loop" in e for e in errors), errors
        # One event loop per claim that is never closed (the original defect).
        never_closed = [loop for loop in created if not loop.is_closed()]
        assert len(never_closed) >= len(FULL), (len(created), len(never_closed))
    finally:
        for loop in created:                                        # do not leak them into later tests
            if not loop.is_closed() and not loop.is_running():
                loop.close()


def test_1b_sequential_claims_in_one_request_thread_all_complete(fake_openai):
    results = []
    worker = threading.Thread(target=lambda: results.extend(run_direct(u, c) for u, c in FULL))
    worker.start()
    worker.join()
    assert len(results) == len(FULL)
    for result in results:
        assert_model_assisted(result, fake_openai)
    assert fake_openai.connections() == 1          # one pooled keep-alive connection, reused safely


# 2. Full API path, sequential; FastAPI shutdown releases everything -----------------------------

def test_2_api_sequential_claims_then_clean_shutdown(api_env, fake_openai, audit_records):
    from fastapi.testclient import TestClient

    from api.main import app

    with TestClient(app) as client:
        headers = {}
        for user, claim_id in FULL[:3]:
            headers.setdefault(user, {"Authorization": f"Bearer {token(user)}"})
            response = client.post(f"/claims/{claim_id}/recommendation", headers=headers[user])
            assert response.status_code == 200, response.text
            assert response.json()["claim_id"] == claim_id
            assert_model_assisted(response.json(), fake_openai)
        assert len(agent_threads()) == 1
        mcp = [r for r in audit_records() if r["event"] == "mcp_call"]
        assert len(mcp) == 9 and {r["user_id"] for r in mcp} == {"alice"}
    # Lifespan shutdown: HTTP client closed on its loop, loop closed, thread gone.
    assert agent_executor.last_cleanup() == {"http_client_closed": True, "loop_closed": True, "thread_stopped": True}
    assert agent_threads() == []
    assert openai_provider._http_client is None


# 3. Full API path, concurrent: isolation, unauthorised access, queue latency ---------------------

def test_3_api_concurrent_requests_are_isolated_and_queued(api_env, fake_openai, audit_records, capsys):
    from fastapi.testclient import TestClient

    from api.main import app

    fake_openai.delay_s = 0.05                      # simulated model latency per call
    denied = [("alice", "CLM-2024-2311"), ("david", "CLM-2024-1800")]       # not their claims
    requests = [(u, c, 200) for u, c in FULL] + [(u, c, 403) for u, c in denied]
    with TestClient(app) as client:
        def call(item):
            user, claim_id, _ = item
            started = time.perf_counter()
            response = client.post(f"/claims/{claim_id}/recommendation",
                                   headers={"Authorization": f"Bearer {token(user)}"})
            return response, (time.perf_counter() - started) * 1000

        wall = time.perf_counter()
        with ThreadPoolExecutor(max_workers=len(requests)) as pool:
            outcomes = list(pool.map(call, requests))
        wall_ms = (time.perf_counter() - wall) * 1000

    for (user, claim_id, expected), (response, _) in zip(requests, outcomes):
        assert response.status_code == expected, (user, claim_id, response.text)
        if expected == 200:
            assert response.json()["claim_id"] == claim_id
            assert_model_assisted(response.json(), fake_openai)
            request_id = response.headers["X-Request-ID"]
            mcp = [r for r in audit_records() if r["event"] == "mcp_call" and r["request_id"] == request_id]
            assert len(mcp) == 3 and {(r["user_id"], r["resource_id"]) for r in mcp} == {(user, claim_id)}
    # Unauthorised requests reached neither MCP nor the model.
    seen = {c for call in fake_openai.calls for c in call["claim_ids"]}
    assert seen == {c for _, c in FULL}
    assert not [r for r in audit_records() if r["event"] == "mcp_call" and
                (r["user_id"], r["resource_id"]) in set(denied)]

    # Single worker: model calls never overlapped; requests waited in the queue.
    spans = sorted((c["started"], c["finished"]) for c in fake_openai.calls)
    assert all(a_end <= b_start for (_, a_end), (b_start, _) in zip(spans, spans[1:]))
    stats = agent_executor.stats()
    assert stats["calls"] == 4 * len(FULL) and stats["queue_wait_ms_max"] > 0
    latencies = sorted(ms for (_, _, code), (_, ms) in zip(requests, outcomes) if code == 200)
    with capsys.disabled():
        print(f"\n[5.7B.1 concurrency] {len(FULL)} concurrent claims x 4 agent calls, "
              f"{fake_openai.delay_s * 1000:.0f} ms simulated model latency per call: wall {wall_ms:.0f} ms; "
              f"request latency min {latencies[0]:.0f} / max {latencies[-1]:.0f} ms; "
              f"queue wait avg {stats['queue_wait_ms_avg']} / max {stats['queue_wait_ms_max']} ms; "
              f"connections {fake_openai.connections()}")


# 4. Resource usage: initial allocation vs continuous leakage -------------------------------------

@pytest.mark.skipif(not Path("/proc/self/fd").exists(), reason="needs /proc (Linux)")
def test_4_resources_stay_bounded_over_repeated_claims(fake_openai, capsys):
    def snapshot():
        gc.collect()                                  # count only what is still referenced/open
        return open_fds(), open_event_loops(), threading.active_count()

    pool = ThreadPoolExecutor(max_workers=4)          # like FastAPI's threadpool: varying request threads
    try:
        before = snapshot()
        for user, claim_id in FULL[:2]:                # warm-up: thread, loop, client, connection
            assert_model_assisted(pool.submit(run_direct, user, claim_id).result(), fake_openai)
        warm = snapshot()
        for n in range(20):
            user, claim_id = FULL[n % len(FULL)]
            assert_model_assisted(pool.submit(run_direct, user, claim_id).result(), fake_openai)
        after = snapshot()
    finally:
        pool.shutdown()
    cleanup = agent_executor.shutdown()
    time.sleep(0.2)                                   # let the server side see the closed connection
    released = snapshot()[:2]
    with capsys.disabled():
        print(f"\n[5.7B.1 resources] (fds, open loops, threads): before {before}, after warm-up {warm}, "
              f"after 20 more claims {after}; after shutdown (fds, loops) {released}; "
              f"server connections {fake_openai.connections()}")

    assert warm[1] - before[1] == 1                   # initial allocation: exactly one agent loop
    assert after[0] - warm[0] <= 2                    # no per-claim fd growth (was ~3.5 per claim)
    assert after[1] == warm[1]                        # no new event loops per claim
    assert after[2] == warm[2]                        # no new threads per claim
    assert fake_openai.connections() == 1
    assert cleanup == {"http_client_closed": True, "loop_closed": True, "thread_stopped": True}
    assert released[1] == before[1]                   # the agent loop is closed
    assert released[0] <= before[0] + 2               # the initial allocation is released


# 5. Isolation and exception propagation ----------------------------------------------------------

def test_5a_agent_thread_never_sees_the_request_identity_or_jwt(fake_openai):
    seen = []

    def spy(agent, prompt):
        seen.append((threading.current_thread().name, current_user_id.get(), current_request_id.get(),
                     current_access_token.get()))
        raise RuntimeError("model off")

    with patch.object(Runner, "run_sync", side_effect=spy):
        result = run_direct("alice", "CLM-2024-1800", request_id="req-secret")
    assert seen == [(agent_executor.THREAD_NAME, None, None, None)]
    assert result["decision"] != "approve"                       # rule-based fallback, unchanged


def test_5b_agent_errors_propagate_to_the_fallback_and_do_not_poison_the_thread(fake_openai):
    fake_openai.fail_agents = {"coverage"}
    failed = run_direct("alice", "CLM-2024-1800")
    assert [c["status"] for c in failed["model_execution"]["calls"]] == ["completed", "failed"]
    assert failed["ai_analysis_status"] != "validated" and failed["decision"] != "approve"
    fake_openai.fail_agents = set()
    assert_model_assisted(run_direct("alice", "CLM-2024-3041"), fake_openai)     # same thread, same loop

    class Boom(Exception):
        pass

    def boom():
        raise Boom("from the agent thread")

    with pytest.raises(Boom, match="from the agent thread"):
        agent_executor.run_on_agent_thread(boom)
    assert agent_executor.run_on_agent_thread(lambda: threading.current_thread().name) == agent_executor.THREAD_NAME
    assert len(agent_threads()) == 1


def test_5c_mcp_refusal_still_fails_closed_before_any_model_call(fake_openai):
    with pytest.raises(MCPToolError):
        run_direct("alice", "CLM-2024-2311")          # david's claim: refused at the MCP boundary
    assert fake_openai.calls == []


# 6. CLI: one claim, clean exit, resources released by atexit -------------------------------------

CLI_SCRIPT = """
import atexit, json, os, sys
from pathlib import Path
from unittest.mock import patch
import services.audit_logger
services.audit_logger.AUDIT_FILE = Path(os.environ["TEST_DECISION_LOG"])   # never the real logs/
# Registered first, so it runs LAST: after agent_executor's own atexit shutdown.
atexit.register(lambda: print("CLEANUP " + json.dumps(__import__("claimsense_agents.agent_executor",
                fromlist=["x"]).last_cleanup()), flush=True))
from claimsense_agents import run_claim_workflow as wf
with patch.object(wf, "search_policy", return_value=[{"clause_id": "CLS-COLL-001", "title": "t",
                  "text": "Collision is covered.", "distance": 0.1}]):
    code = wf.cli_main(["CLM-2024-1800"])
sys.exit(code)
"""


def test_6_cli_runs_a_claim_and_exits_cleanly(fake_openai, tmp_path):
    decision_log = tmp_path / "decision_log.jsonl"
    env = {**os.environ, "CLAIMSENSE_ACCESS_TOKEN": token("alice"), "OPENAI_AGENTS_DISABLE_TRACING": "1",
           "PYTHONPATH": str(ROOT), "TEST_DECISION_LOG": str(decision_log)}
    done = subprocess.run([sys.executable, "-c", CLI_SCRIPT], cwd=ROOT, env=env, capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    assert env["CLAIMSENSE_ACCESS_TOKEN"] not in done.stdout + done.stderr
    result = json.loads(done.stdout.split("CENTRAL COORDINATOR RESULT")[1].split("CLEANUP")[0])
    assert_model_assisted(result, fake_openai)
    cleanup = json.loads(done.stdout.split("CLEANUP ")[1])
    assert cleanup == {"http_client_closed": True, "loop_closed": True, "thread_stopped": True}
    assert "Traceback" not in done.stderr and "ResourceWarning" not in done.stderr
    assert len(decision_log.read_text().splitlines()) == 1        # our own decision log is still written
