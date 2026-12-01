"""Step 5.7B.2: SDK tracing is off on every execution path; agent-thread
lifecycle under concurrent shutdown/restart; per-call queue wait vs execution
time; the private SDK dependency of ADR-020.

The tracing probes run the real API, CLI and evaluation paths in separate
processes (fresh SDK state) with OPENAI_AGENTS_DISABLE_TRACING=false, so only
the application's own setting can switch tracing off. The SDK's OpenAI trace
exporter is replaced by a counter in the probe: nothing can leave the
process. Model calls go to the local OpenAI-compatible server only.
"""

import json
import os
import subprocess
import sys
import threading
import time
from importlib import metadata
from pathlib import Path

import pytest
from agents import Runner, trace
from agents.models import openai_provider
from agents.tracing.traces import NoOpTrace
from test_agent_event_loop import (  # noqa: F401  (fixtures)
    agent_threads,
    fake_openai,
    no_tracing,
    run_direct,
)

from claimsense_agents import agent_executor
from claimsense_agents.document_reader_agent import document_reader_agent

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "tests" / "support" / "tracing_probe.py"


def probe(path, tmp_path):
    env = {**os.environ, "OPENAI_AGENTS_DISABLE_TRACING": "false", "PYTHONPATH": f"{ROOT}:{ROOT / 'tests'}",
           "TEST_DECISION_LOG": str(tmp_path / "decision_log.jsonl")}
    done = subprocess.run([sys.executable, str(PROBE), path], cwd=ROOT, env=env, capture_output=True, text=True,
                          timeout=180)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.split("PROBE ")[1])


@pytest.mark.parametrize("path", ["api", "cli", "eval"])
def test_sdk_tracing_is_disabled_on_every_execution_path(path, fake_openai, tmp_path):  # noqa: F811
    result = probe(path, tmp_path)
    assert result["model_calls"] >= 1                     # agents really ran through the SDK
    assert (result["traces"], result["spans"], result["exports"]) == (0, 0, 0)
    assert len(fake_openai.calls) == result["model_calls"]  # every call reached the local server only
    if path != "eval":                                     # (the eval runner keeps its own decision log)
        assert (tmp_path / "decision_log.jsonl").read_text()   # our own decision log is still written


def test_the_probe_detects_tracing_when_it_is_on(fake_openai, tmp_path):  # noqa: F811
    result = probe("control", tmp_path)
    assert result["model_calls"] >= 1 and result["traces"] >= 1 and result["spans"] >= 1
    assert result["exports"] == 0                          # the spy was the only processor


def test_importing_the_agents_switches_the_trace_provider_off():
    import claimsense_agents  # noqa: F401
    with trace("probe") as current:
        assert isinstance(current, NoOpTrace)


# --- Agent-thread lifecycle (ADR-020, hardened in Step 5.7B.2) --------------------------------

def test_concurrent_shutdown_and_restart_never_overlap_workers(fake_openai):  # noqa: F811
    """Callers on 4 threads while another thread shuts the worker down every
    10 ms: every call succeeds on the real SDK, and only one agent thread
    (one loop, one shared client) exists whenever a call runs."""
    overlaps, errors, workers = [], [], set()
    stop = threading.Event()

    def guarded():
        alive = agent_threads()
        if len(alive) != 1:
            overlaps.append(len(alive))
        workers.add(threading.current_thread())        # objects: OS thread ids are reused
        return Runner.run_sync(document_reader_agent, "CLM-2024-1800")

    def caller():
        for _ in range(8):
            try:
                agent_executor.run_on_agent_thread(guarded)
            except Exception as error:
                errors.append(f"{type(error).__name__}: {error}")

    def stopper():
        while not stop.is_set():
            record = agent_executor.shutdown()
            if record is not None and record != {"http_client_closed": True, "loop_closed": True,
                                                  "thread_stopped": True}:
                errors.append(f"incomplete cleanup {record}")
            time.sleep(0.01)

    callers = [threading.Thread(target=caller) for _ in range(4)]
    shutter = threading.Thread(target=stopper)
    shutter.start()
    for thread in callers:
        thread.start()
    for thread in callers:
        thread.join()
    stop.set()
    shutter.join()
    assert errors == [] and overlaps == []
    assert len(workers) > 1                                 # restarts really happened
    assert len(fake_openai.calls) == 32


def test_shutdown_timeout_then_restart_waits_for_the_old_worker(fake_openai):  # noqa: F811
    started, results = threading.Event(), []

    def slow():
        started.set()
        time.sleep(0.5)
        return "slow call finished"

    caller = threading.Thread(target=lambda: results.append(agent_executor.run_on_agent_thread(slow)))
    caller.start()
    started.wait()
    record = agent_executor.shutdown(timeout=0.05)
    assert record["thread_stopped"] is False               # the call outlived the timeout
    # A new call must not start a second loop next to the unfinished one.
    assert agent_executor.run_on_agent_thread(lambda: len(agent_threads())) == 1
    caller.join()
    assert results == ["slow call finished"]


def test_calls_record_queue_wait_and_execution_time(fake_openai):  # noqa: F811
    result = run_direct("alice", "CLM-2024-1800")
    calls = result["model_execution"]["calls"]
    assert len(calls) == 4
    for call in calls:
        assert call["queue_wait_ms"] is not None and call["execution_ms"] is not None
        assert call["queue_wait_ms"] + call["execution_ms"] <= call["latency_ms"] + 1.0


def test_timing_reaches_the_caller_when_the_call_fails(fake_openai):  # noqa: F811
    timing = {}
    with pytest.raises(ZeroDivisionError):
        agent_executor.run_on_agent_thread(lambda: 1 / 0, timing=timing)
    assert set(timing) == {"queue_wait_ms", "execution_ms"}


def test_private_sdk_dependency_of_adr_020_is_still_there():
    """ADR-020 reads and resets agents.models.openai_provider._http_client.
    If the pinned SDK changes, re-check the agent thread's cleanup."""
    assert metadata.version("openai-agents") == "0.22.3"
    assert hasattr(openai_provider, "_http_client") and callable(openai_provider.shared_http_client)


def test_the_suite_cannot_reach_openai():
    """conftest forces a fake key and an unreachable base URL before the
    application's load_dotenv() runs, so .env or the shell cannot supply a real key."""
    assert os.environ["OPENAI_API_KEY"] == "test-key-not-real"
    assert os.environ["OPENAI_BASE_URL"] == "http://127.0.0.1:9"
