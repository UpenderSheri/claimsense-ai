"""Daily recommendation quota per user (Step 5.9, cost control; Step 11.5).

Each live recommendation costs model calls, so every user gets at most
`daily_limit()` recommendations per UTC day. The limit is ONE application-wide
setting that applies to each user separately (alice and bob each get the full
limit). A request over the limit is refused with HTTP 429 before any MCP, RAG
or agent call, and audited.

Where the limit comes from:
- With SSM configured (the deployment): ONLY the administrator setting in SSM
  (`services/quota_settings.py`). If no valid value can be read, new
  recommendations are blocked (status "unavailable"); there is no fallback.
- Otherwise: the in-memory administrator setting if one was made, else
  CLAIMSENSE_DAILY_RECOMMENDATION_QUOTA, else DEFAULT_DAILY_QUOTA (100).
Invalid values fail closed to 0 (no recommendations), never to unlimited.
A limit of 0 disables new recommendations.

LIMITATIONS (documented, accepted for the capstone deployment of ONE task):
- The usage COUNTERS live in this process's memory. A restart or redeploy
  resets them to zero (a user can then make up to a full limit again that
  day), and several tasks/processes would each keep their own count. The
  administrator's LIMIT persists in SSM; the counters do not (no database).
- It is a cost brake, not a hard spending limit: OpenAI project budget alerts
  are notifications, not caps.
"""

import os
import threading
from datetime import datetime, timezone

from services import quota_settings

QUOTA_ENV = "CLAIMSENSE_DAILY_RECOMMENDATION_QUOTA"
DEFAULT_DAILY_QUOTA = 100
MAX_DAILY_QUOTA = quota_settings.MAX_DAILY_QUOTA

_lock = threading.Lock()
_counts: dict[tuple[str, str], int] = {}


def deployment_limit() -> int:
    """The deployment value (environment or default); invalid or negative values fail closed to 0."""
    raw = os.environ.get(QUOTA_ENV)
    if raw is None or raw.strip() == "":
        return DEFAULT_DAILY_QUOTA
    try:
        value = int(raw)
    except ValueError:
        return 0
    return max(value, 0)


def current_limit() -> tuple[int, str]:
    """(limit in force, status). Status: "ok" / "stale" (SSM), "memory" (in-memory
    administrator setting), "deployment" (no setting) or "unavailable" (limit 0: blocked)."""
    value, status = quota_settings.read()
    if status == quota_settings.UNAVAILABLE:
        return 0, status
    if value is None:
        return deployment_limit(), "deployment"
    return value, status


def daily_limit() -> int:
    return current_limit()[0]


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def try_consume(user_id: str) -> tuple[bool, int, int, str]:
    """Reserve one recommendation for user_id today.

    Returns (allowed, used_after, limit, status). Nothing is consumed when refused.
    """
    limit, status = current_limit()
    key = (user_id, _today())
    with _lock:
        for stale in [k for k in _counts if k[1] != key[1]]:   # drop earlier days
            del _counts[stale]
        used = _counts.get(key, 0)
        if used >= limit:
            return False, used, limit, status
        _counts[key] = used + 1
        return True, used + 1, limit, status


def usage(user_id: str) -> tuple[int, int]:
    """(used today, limit) for display."""
    with _lock:
        used = _counts.get((user_id, _today()), 0)
    return used, daily_limit()


def usage_today(user_ids) -> dict[str, int]:
    """Recommendations used today for each given user (0 if none)."""
    today = _today()
    with _lock:
        return {user_id: _counts.get((user_id, today), 0) for user_id in user_ids}


def reset() -> None:
    """Testing only: clears the counters and any in-memory administrator setting."""
    with _lock:
        _counts.clear()
    quota_settings.reset()
