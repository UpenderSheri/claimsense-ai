"""Daily recommendation quota per user (Step 5.9, cost control).

Each live recommendation costs model calls, so every user gets at most
CLAIMSENSE_DAILY_RECOMMENDATION_QUOTA recommendations per UTC day (default 25).
A request over the limit is refused with HTTP 429 before any MCP, RAG or agent
call, and audited.

LIMITATIONS (documented, accepted for the capstone deployment of ONE task):
- The counters live in this process's memory. A restart or redeploy resets
  them, and several tasks/processes would each keep their own count.
- It is a cost brake, not a hard spending limit: OpenAI project budget alerts
  are notifications, not caps.
"""

import os
import threading
from datetime import datetime, timezone

QUOTA_ENV = "CLAIMSENSE_DAILY_RECOMMENDATION_QUOTA"
DEFAULT_DAILY_QUOTA = 25

_lock = threading.Lock()
_counts: dict[tuple[str, str], int] = {}


def daily_limit() -> int:
    """The configured limit; invalid or negative values fail closed to 0."""
    raw = os.environ.get(QUOTA_ENV)
    if raw is None or raw.strip() == "":
        return DEFAULT_DAILY_QUOTA
    try:
        value = int(raw)
    except ValueError:
        return 0
    return max(value, 0)


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def try_consume(user_id: str) -> tuple[bool, int, int]:
    """Reserve one recommendation for user_id today.

    Returns (allowed, used_after, limit). Nothing is consumed when refused.
    """
    limit = daily_limit()
    key = (user_id, _today())
    with _lock:
        for stale in [k for k in _counts if k[1] != key[1]]:   # drop earlier days
            del _counts[stale]
        used = _counts.get(key, 0)
        if used >= limit:
            return False, used, limit
        _counts[key] = used + 1
        return True, used + 1, limit


def usage(user_id: str) -> tuple[int, int]:
    """(used today, limit) for display."""
    with _lock:
        return _counts.get((user_id, _today()), 0), daily_limit()


def reset() -> None:
    """Testing only."""
    with _lock:
        _counts.clear()
