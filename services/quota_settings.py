"""Administrator-managed daily recommendation limit (Step 11.5).

Storage:
- When CLAIMSENSE_QUOTA_PARAMETER names an SSM parameter (the deployment:
  /claimsense/app/daily-recommendation-quota, a Standard-tier String), the
  setting lives there, so it survives restarts and redeployments. The task role
  may only GetParameter and PutParameter on that one parameter.
- Otherwise (local runs, tests, CI evaluations) it lives in process memory and
  is lost on restart; until an administrator sets it, the deployment value applies.

Read policy when SSM is configured (fails closed, never open):
- A valid value is an integer from 0 to MAX_DAILY_QUOTA. It is re-read every
  CACHE_SECONDS.
- No valid value retrieved yet (SSM unreachable, parameter missing, or a
  stored value that is invalid): status "unavailable" -> new recommendations
  are blocked. There is NO fallback to the deployment value.
- A read fails after a valid value was retrieved: the last valid value stays
  in force ("stale") for at most MAX_STALE_SECONDS after the last successful
  read, retried every RETRY_SECONDS; after that, "unavailable" (blocked).
- A successful read of an invalid value is "unavailable" at once (the stored
  configuration is wrong; it is not a transient failure).
Only recommendations depend on this setting: sign-in, claim lists, claim
details and PDFs never read it.

Write policy: SSM is written first; the cached value changes only after a
successful write. On failure SettingsUnavailable is raised, the previous
setting stays in force and the API answers 503.

The value is not secret. Errors are logged by exception class only.
"""

import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timezone

PARAMETER_ENV = "CLAIMSENSE_QUOTA_PARAMETER"
MAX_DAILY_QUOTA = 100
CACHE_SECONDS = 60            # refresh interval after a successful read
RETRY_SECONDS = 10            # retry interval after a failed read
MAX_STALE_SECONDS = 15 * 60   # a last valid value is used at most this long after the last successful read
SSM_TIMEOUT_SECONDS = 3

OK, STALE, UNAVAILABLE, MEMORY = "ok", "stale", "unavailable", "memory"

_lock = threading.Lock()
_memory_value: int | None = None
_state: dict = {"value": None, "last_ok": None, "last_attempt": None, "status": UNAVAILABLE}
_client = None

logger = logging.getLogger("claimsense.settings")
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


class SettingsUnavailable(RuntimeError):
    """The setting store could not be written."""


class _InvalidStoredValue(ValueError):
    pass


def parameter_name() -> str | None:
    name = (os.environ.get(PARAMETER_ENV) or "").strip()
    return name or None


def storage() -> str:
    """"ssm" (persistent) or "memory" (lost on restart)."""
    return "ssm" if parameter_name() else "memory"


def valid(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and 0 <= value <= MAX_DAILY_QUOTA


def _log(problem: str, error: BaseException | None = None) -> None:
    logger.info(json.dumps({
        "event": "settings_error",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "setting": "daily_recommendation_quota",
        "problem": problem,
        "error": type(error).__name__ if error else None,      # class name only, never the message
    }, ensure_ascii=True))


def _ssm():
    global _client
    if _client is None:
        import boto3                                     # imported only when SSM is configured
        from botocore.config import Config
        _client = boto3.client("ssm", config=Config(
            connect_timeout=SSM_TIMEOUT_SECONDS, read_timeout=SSM_TIMEOUT_SECONDS,
            retries={"max_attempts": 2, "mode": "standard"}))
    return _client


def _read_ssm(name: str) -> int:
    """The stored value. Raises _InvalidStoredValue (missing or invalid) or the client's error."""
    client = _ssm()
    try:
        raw = client.get_parameter(Name=name)["Parameter"]["Value"]
    except client.exceptions.ParameterNotFound:
        raise _InvalidStoredValue("parameter_missing") from None
    try:
        value = int(str(raw).strip())
    except ValueError:
        raise _InvalidStoredValue("stored_value_invalid") from None
    if not valid(value):
        raise _InvalidStoredValue("stored_value_out_of_range")
    return value


def read(now: float | None = None) -> tuple[int | None, str]:
    """(value, status). Status: "memory" (value may be None = no setting), "ok",
    "stale" (last valid value after a failed read) or "unavailable" (value None: block)."""
    name = parameter_name()
    if name is None:
        with _lock:
            return _memory_value, MEMORY
    now = time.monotonic() if now is None else now
    with _lock:
        s = _state
        due = (s["last_attempt"] is None
               or now - s["last_attempt"] >= (CACHE_SECONDS if s["status"] == OK else RETRY_SECONDS))
        if due:
            s["last_attempt"] = now
            try:
                value = _read_ssm(name)
            except _InvalidStoredValue as problem:
                _log(str(problem))
                s.update(value=None, last_ok=None, status=UNAVAILABLE)
            except Exception as error:                   # transient: keep the last valid value for a while
                _log("read_failed", error)
                s["status"] = STALE if s["last_ok"] is not None else UNAVAILABLE
            else:
                s.update(value=value, last_ok=now, status=OK)
        if s["status"] == STALE and now - s["last_ok"] > MAX_STALE_SECONDS:
            s["status"] = UNAVAILABLE                    # too old: block until a read succeeds
        if s["status"] == UNAVAILABLE:
            return None, UNAVAILABLE
        return s["value"], s["status"]


def set_limit(value: int, now: float | None = None) -> None:
    """Store a new limit (already validated by the caller). Raises SettingsUnavailable."""
    if not valid(value):
        raise ValueError(f"limit must be an integer from 0 to {MAX_DAILY_QUOTA}")
    global _memory_value
    name = parameter_name()
    with _lock:
        if name is None:
            _memory_value = value
            return
        try:
            _ssm().put_parameter(Name=name, Value=str(value), Type="String", Tier="Standard", Overwrite=True)
        except Exception as error:
            _log("write_failed", error)
            raise SettingsUnavailable("The quota setting could not be saved.") from None
        now = time.monotonic() if now is None else now
        _state.update(value=value, last_ok=now, last_attempt=now, status=OK)


def reset() -> None:
    """Testing only (also simulates a process restart: nothing cached survives)."""
    global _memory_value, _client
    with _lock:
        _memory_value = None
        _state.update(value=None, last_ok=None, last_attempt=None, status=UNAVAILABLE)
        _client = None
