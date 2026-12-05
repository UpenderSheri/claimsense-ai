"""Access audit log (Milestone 4).

Appends one JSON object per line to logs/access_audit.jsonl (override with
CLAIMSENSE_ACCESS_AUDIT_FILE), or to stdout when
CLAIMSENSE_ACCESS_AUDIT_SINK=stdout (AWS Lambda -> CloudWatch Logs). Covers logins, token failures, authorization
decisions, workflow runs and every MCP tool call (SoW AC-6: user id, action,
resource id, result).

Security rules:
- There are no parameters for passwords or tokens, so they cannot be logged.
- Free-text values are truncated; JSON encoding escapes newlines, so a
  crafted username cannot forge extra log lines.
- Writes are serialized with a lock and the file is created owner-only (0600).
- If the audit write fails, the exception propagates (fail closed).

The Milestone 3 decision log (services/audit_logger.py) is unchanged.
"""

import json
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_AUDIT_FILE = PROJECT_ROOT / "logs" / "access_audit.jsonl"
AUDIT_FILE_ENV = "CLAIMSENSE_ACCESS_AUDIT_FILE"
AUDIT_SINK_ENV = "CLAIMSENSE_ACCESS_AUDIT_SINK"
AUDIT_SINKS = {"file", "stdout"}

EVENTS = {"login", "token_validation", "authorization", "workflow", "mcp_call", "configuration"}
RESULTS = {"allowed", "denied", "success", "error"}
# SoW MCP contract AuditRecord: result is allowed | denied | error.
MCP_RESULTS = {"allowed", "denied", "error"}
# Version of OUR MCP contract (get_claim, get_policy, get_documents, get_document_pdf),
# recorded on every line so audit queries survive a contract change.
# 2.0 (Step 5.3E): breaking changes under contract §6 - get_documents returns
# an envelope {contract_version, claim_id, documents, count}, contract document
# ids, null text unless OCR Completed, and no holder/access/user fields.
# 2.1 (Step 5.9): additive - get_document_pdf (the original PDF of an inventory
# document whose OCR is Completed, for authorized human review in the console).
CONTRACT_VERSION = "claimsense-mcp-2.1"
MAX_VALUE_LENGTH = 200

_write_lock = threading.Lock()


def audit_file() -> Path:
    return Path(os.environ.get(AUDIT_FILE_ENV, DEFAULT_AUDIT_FILE))


def audit_sink() -> str:
    """"file" (default) or "stdout" (Lambda: stdout is collected by CloudWatch Logs).

    Never use "stdout" for the stdio MCP server, whose stdout is the protocol
    channel (mcp_server/server.py forces "file" there). Unknown values fail closed.
    """
    sink = os.environ.get(AUDIT_SINK_ENV, "file")
    if sink not in AUDIT_SINKS:
        raise ValueError(f"{AUDIT_SINK_ENV} must be one of {sorted(AUDIT_SINKS)}")
    return sink


def _clean(value):
    """Convert to a bounded string, or keep None."""
    if value is None:
        return None
    return str(value)[:MAX_VALUE_LENGTH]


def log_access_event(
    event: str,
    *,
    action: str,
    result: str,
    user_id: str | None = None,
    user_group: str | None = None,
    attempted_user_id: str | None = None,
    tool: str | None = None,
    resource_id: str | None = None,
    reason_code: str | None = None,
    reason: str | None = None,
    request_id: str | None = None,
    duration_ms: float | None = None,
    decision: str | None = None,
    specialist_route: str | None = None,
    engine: str | None = None,
    gate_fired: str | None = None,
    old_value: str | int | None = None,
    new_value: str | int | None = None,
) -> dict:
    """Append one access-audit record and return it.

    user_id:           verified identity, or None when unknown.
    user_group:        the user's CMS group from the instructor data.
    attempted_user_id: username supplied at a failed login (unverified).
    tool:              MCP tool name (mcp_call events).
    request_id:        links an API request to the MCP calls it caused.
    duration_ms:       elapsed time of the audited operation (workflow events).
    decision, specialist_route, engine, gate_fired: the recommendation outcome
                       (workflow success events, Step 5.3C). Codes only - never
                       prompts, document text, model prose or tokens.
    old_value, new_value: a setting before and after an administrator change
                       (configuration events, Step 11.5). Never secrets.
    """
    if event not in EVENTS:
        raise ValueError(f"Unknown audit event: {event}")
    if result not in RESULTS:
        raise ValueError(f"Unknown audit result: {result}")
    if event == "mcp_call" and result not in MCP_RESULTS:
        raise ValueError(f"MCP audit result must be one of {sorted(MCP_RESULTS)}: {result}")
    if duration_ms is not None and (
        isinstance(duration_ms, bool) or not isinstance(duration_ms, (int, float)) or duration_ms < 0
    ):
        raise ValueError(f"duration_ms must be a non-negative number: {duration_ms!r}")

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": event,
        "request_id": _clean(request_id),
        "user_id": _clean(user_id),
        "user_group": _clean(user_group),
        "attempted_user_id": _clean(attempted_user_id),
        "action": _clean(action),
        "tool": _clean(tool),
        "resource_id": _clean(resource_id),
        "result": result,
        "reason_code": _clean(reason_code),
        "reason": _clean(reason),
        "duration_ms": duration_ms,
        "decision": _clean(decision),
        "specialist_route": _clean(specialist_route),
        "engine": _clean(engine),
        "gate_fired": _clean(gate_fired),
        "old_value": _clean(old_value),
        "new_value": _clean(new_value),
        "contract_version": CONTRACT_VERSION,
    }
    line = json.dumps(record, ensure_ascii=True) + "\n"

    sink = audit_sink()
    with _write_lock:
        if sink == "stdout":
            sys.stdout.write(line)
            sys.stdout.flush()
        else:
            path = audit_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as file:
                file.write(line)

    return record
