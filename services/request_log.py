"""Structured HTTP request metrics (Milestone 4 observability).

One JSON line per request on stdout (logger "claimsense.request"), which
CloudWatch Logs collects from containers and Lambda. Fields are fixed:

    event, timestamp, request_id, method, path, status, duration_ms

Never logged: headers (Authorization), query strings, request or response
bodies (passwords, tokens, claim data).

Error rate = share of requests with status >= 500; latency = duration_ms.
"""

import json
import logging
import sys
import time
from datetime import datetime, timezone

logger = logging.getLogger("claimsense.request")
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False  # avoid duplicate lines if the root logger is configured


def elapsed_ms(start: float) -> float:
    """Milliseconds since a time.perf_counter() start value, rounded to 0.1 ms."""
    return round((time.perf_counter() - start) * 1000, 1)


def log_http_request(
    *, request_id: str, method: str, path: str, status: int, duration_ms: float
) -> dict:
    record = {
        "event": "http_request",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "request_id": request_id,
        "method": method,
        "path": path[:200],
        "status": status,
        "duration_ms": duration_ms,
    }
    logger.info(json.dumps(record, ensure_ascii=True))
    return record


def log_mcp_timing(*, request_id: str | None, operation: str, transport: str, outcome: str,
                   session_open_ms: float | None, tools_ms: dict, total_ms: float) -> dict:
    """Step 11.5: where an MCP read spends its time (no data, ids or tokens).

    session_open_ms: connecting and the MCP initialize round trip.
    tools_ms:        each tool call's round trip (Lambda execution plus network).
    total_ms:        the whole read, including closing the session.
    The rest of the HTTP request (http_request.duration_ms - total_ms) is
    application processing.
    """
    record = {
        "event": "mcp_timing",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "request_id": request_id,
        "operation": operation[:60],
        "transport": transport,
        "outcome": outcome,
        "session_open_ms": session_open_ms,
        "tools_ms": {str(k)[:40]: v for k, v in tools_ms.items()},
        "total_ms": total_ms,
    }
    logger.info(json.dumps(record, ensure_ascii=True))
    return record
