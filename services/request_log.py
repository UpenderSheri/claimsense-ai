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
