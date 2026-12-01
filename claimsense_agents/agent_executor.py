"""Dedicated agent thread (Step 5.7B.1, ADR-020; lifecycle hardened in 5.7B.2).

Why this exists
---------------
The OpenAI Agents SDK sends every model call through ONE process-wide async
HTTP client (agents.models.openai_provider.shared_http_client). Its pooled
keep-alive connections are bound to the event loop that first used them.
Runner.run_sync() runs on the calling thread's default event loop, and the
workflow's asyncio.run() (MCP) resets that default on every claim, so each
claim used a NEW loop with the OLD pooled connection:
"RuntimeError: <asyncio.locks.Event> is bound to a different event loop"
on every second claim (63 of 127 agent-running cases in live run 5.7A). Each
claim also left one event loop that was never closed (about 3.5 file
descriptors), reclaimed only if and when the garbage collector ran.

The fix
-------
Every Runner.run_sync() call is handed to one long-lived worker thread that
owns ONE event loop for its whole life. The shared HTTP client therefore only
ever sees that loop.

- Callers block until their own call finishes; exceptions are re-raised in
  the caller (the workflow's rule-based fallback is unchanged).
- Each call runs in an EMPTY contextvars.Context: the request's user, group,
  request id and JWT (services.request_context) never reach the agents
  (SoW DEC-005). MCP, JWT forwarding and RBAC stay on the request thread.
- Limitation: agent calls from concurrent requests are SERIALISED (queued).
  Each call's queue wait and execution time are returned to the caller
  (`timing`) and summarised by stats(). See DECISIONS.md ADR-020.

Lifecycle (shutdown / restart)
------------------------------
shutdown() closes the shared HTTP client ON the owning loop, shuts down
pending async generators and the loop's default executor, closes the loop and
stops the thread. It is called by the FastAPI lifespan on shutdown and by
atexit (CLI and any other process). A call after shutdown starts a new worker.

Worker creation and shutdown are serialised by one lifecycle lock, and
shutdown holds it until the old worker has finished its queued calls and its
cleanup. So at most one agent thread uses the SDK's shared client at a time:
a new worker can never pick up a client that belongs to a loop that is being
closed, and the old worker's cleanup can never close a client created by the
new worker. Calls queued before shutdown complete; calls made during shutdown
wait and then run on a new worker. If an agent call is still running when the
shutdown timeout expires, the next worker waits for that thread to finish
before it starts.

Private SDK dependency (re-check on every openai-agents upgrade; pinned
0.22.3): the module global `agents.models.openai_provider._http_client` (read,
closed and reset at shutdown), and the documented behaviour that
Runner.run_sync() reuses the calling thread's open default event loop.
tests/test_agent_event_loop.py fails if either changes.
"""

from __future__ import annotations

import asyncio
import atexit
import contextvars
import logging
import queue
import threading
import time
from concurrent.futures import Future

from agents.models import openai_provider

logger = logging.getLogger(__name__)

THREAD_NAME = "claimsense-agents"
_STOP = object()


class _AgentThread:
    def __init__(self) -> None:
        self.jobs: queue.SimpleQueue = queue.SimpleQueue()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.cleanup: dict = {}
        self._ready = threading.Event()
        # Daemon: a non-daemon thread would block interpreter exit before the
        # atexit handler that stops it could run.
        self.thread = threading.Thread(target=self._main, name=THREAD_NAME, daemon=True)
        self.thread.start()
        self._ready.wait()

    def _main(self) -> None:
        # The one loop this thread owns. Runner.run_sync() reuses the thread's
        # default loop when it is set and open, so every agent call runs here.
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self._ready.set()
        try:
            while (job := self.jobs.get()) is not _STOP:
                future, fn, args, submitted, timing = job
                if not future.set_running_or_notify_cancel():
                    continue
                started = time.perf_counter()
                wait_ms = (started - submitted) * 1000
                _record_wait(wait_ms)
                try:
                    # Fresh, empty context per call: no request identity or JWT.
                    result = contextvars.Context().run(fn, *args)
                except BaseException as error:  # re-raised in the caller
                    _fill(timing, wait_ms, started)
                    future.set_exception(error)
                else:
                    _fill(timing, wait_ms, started)
                    future.set_result(result)
        finally:
            self.cleanup = _close_loop(self.loop)

    def submit(self, fn, args, timing) -> Future:
        future: Future = Future()
        self.jobs.put((future, fn, args, time.perf_counter(), timing))
        return future

    def stop(self, timeout: float | None) -> bool:
        self.jobs.put(_STOP)
        self.thread.join(timeout)
        return not self.thread.is_alive()


def _fill(timing: dict | None, wait_ms: float, started: float) -> None:
    if timing is not None:     # written before the caller's future resolves
        timing["queue_wait_ms"] = round(wait_ms, 1)
        timing["execution_ms"] = round((time.perf_counter() - started) * 1000, 1)


def _close_loop(loop: asyncio.AbstractEventLoop) -> dict:
    """Release everything bound to the agent loop, on the agent loop."""
    result = {"http_client_closed": False, "loop_closed": False}
    try:
        client = openai_provider._http_client  # the SDK's shared client (private module global)
        if client is not None:
            try:
                if not client.is_closed:
                    loop.run_until_complete(client.aclose())
                result["http_client_closed"] = client.is_closed
            except Exception as error:  # never block shutdown; report it
                logger.warning("Agent HTTP client did not close cleanly: %s", type(error).__name__)
            finally:
                # A later agent call creates a new client on the new worker's loop.
                if openai_provider._http_client is client:
                    openai_provider._http_client = None
        else:
            result["http_client_closed"] = True     # nothing was ever opened
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.run_until_complete(loop.shutdown_default_executor())
    finally:
        asyncio.set_event_loop(None)
        loop.close()
        result["loop_closed"] = loop.is_closed()
    return result


_lifecycle = threading.Lock()     # creating and stopping workers (never taken by the worker itself)
_stats_lock = threading.Lock()
_worker: _AgentThread | None = None
_unfinished: _AgentThread | None = None   # stopped worker whose last call outlived the shutdown timeout
_last_cleanup: dict | None = None
_stats = {"calls": 0, "queue_wait_ms_total": 0.0, "queue_wait_ms_max": 0.0}


def _record_wait(wait_ms: float) -> None:
    with _stats_lock:
        _stats["calls"] += 1
        _stats["queue_wait_ms_total"] += wait_ms
        _stats["queue_wait_ms_max"] = max(_stats["queue_wait_ms_max"], wait_ms)


def run_on_agent_thread(fn, *args, timing: dict | None = None):
    """Run fn(*args) on the agent thread and return its result (or raise).

    timing: optional dict that receives "queue_wait_ms" (time waiting for the
    agent thread) and "execution_ms" (time running fn)."""
    global _worker, _unfinished
    if threading.current_thread().name == THREAD_NAME:   # already there: no self-deadlock
        started = time.perf_counter()
        try:
            return fn(*args)
        finally:
            _fill(timing, 0.0, started)
    with _lifecycle:
        if _worker is None or not _worker.thread.is_alive():
            if _unfinished is not None:              # its cleanup must finish before a new loop starts
                _unfinished.thread.join()
                _unfinished = None
            _worker = _AgentThread()
        future = _worker.submit(fn, args, timing)
    return future.result()


def shutdown(timeout: float | None = 30.0) -> dict | None:
    """Stop the agent thread after its queued calls and release its resources.

    Returns the cleanup record ({"http_client_closed", "loop_closed",
    "thread_stopped"}), or None when no worker was running."""
    global _worker, _unfinished, _last_cleanup
    with _lifecycle:
        worker, _worker = _worker, None
        if worker is None:
            return None
        stopped = worker.stop(timeout)     # holds the lifecycle lock: no new worker meanwhile
        if not stopped:
            _unfinished = worker
            logger.warning("Agent thread did not stop within %ss (an agent call is still running).", timeout)
        _last_cleanup = {**worker.cleanup, "thread_stopped": stopped}
        return _last_cleanup


def last_cleanup() -> dict | None:
    return _last_cleanup


def stats() -> dict:
    """Agent calls run and the time they waited in the queue (since start)."""
    with _stats_lock:
        calls = _stats["calls"]
        return {"calls": calls,
                "queue_wait_ms_avg": round(_stats["queue_wait_ms_total"] / calls, 1) if calls else 0.0,
                "queue_wait_ms_max": round(_stats["queue_wait_ms_max"], 1)}


def reset_stats() -> None:
    with _stats_lock:
        _stats.update(calls=0, queue_wait_ms_total=0.0, queue_wait_ms_max=0.0)


atexit.register(shutdown)
