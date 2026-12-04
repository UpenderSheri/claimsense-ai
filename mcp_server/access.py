"""MCP-boundary authentication, authorization and audit (Milestone 4, Step 9A).

Every MCP tool goes through run_tool(), which:
  1. verifies the caller's JWT independently (services.auth),
  2. checks claim-level RBAC from the instructor data (services.rbac),
  3. only then reads data (the tool's fetch function),
  4. writes exactly one audit record for the call,
  5. returns the data, or a contract error envelope with a generic message.

Identity comes only from the caller's JWT, never from tool arguments:
- stdio transport: the JWT is in the MCP request metadata (TOKEN_META_KEY).
- HTTP transport:  the JWT must be in the "Authorization: Bearer" header.
  A JWT in the metadata is only accepted if it is identical to the header.

The token is never logged, echoed or included in an error. Errors are
returned, not raised, so no traceback is printed for a denied call.
"""

import re
import uuid

from services.access_audit import log_access_event
from services.auth import TokenError, decode_access_token
from services.rbac import check_claim_access
from services.request_context import REQUEST_ID_META_KEY, TOKEN_META_KEY  # noqa: F401 (re-exported)

_BEARER = re.compile(r"Bearer ([A-Za-z0-9._~+/=-]+)", re.IGNORECASE)


def _text(value) -> str | None:
    return value if isinstance(value, str) and value else None


def request_credentials(ctx) -> tuple[str | None, str | None, str | None]:
    """Return (access_token, request_id, credential_error) for this MCP call.

    credential_error is an audit reason code when the credentials are
    unusable: "malformed_authorization" or "conflicting_credentials".
    A missing token is reported later by JWT verification ("missing_token").
    """
    request_context = ctx.request_context
    meta = request_context.meta or {}
    meta_token = _text(meta.get(TOKEN_META_KEY))
    request_id = _text(meta.get(REQUEST_ID_META_KEY))

    http_request = getattr(request_context, "request", None)
    if http_request is None:  # stdio: the token travels in the metadata
        return meta_token, request_id, None

    # HTTP: the token must come from exactly one well-formed Bearer header.
    headers = http_request.headers.getlist("authorization")
    if not headers:
        return None, request_id, None  # -> missing_token
    if len(headers) > 1:
        return None, request_id, "malformed_authorization"
    match = _BEARER.fullmatch(headers[0].strip())
    if match is None:
        return None, request_id, "malformed_authorization"
    header_token = match.group(1)
    if meta_token is not None and meta_token != header_token:
        return None, request_id, "conflicting_credentials"
    return header_token, request_id, None


def error_envelope(code: str, message: str, request_id: str) -> dict:
    """SoW MCP contract error shape."""
    return {"error": {"code": code, "message": message, "request_id": request_id, "retryable": False}}


def run_tool(tool: str, claim_id: str, access_token: str | None, request_id: str | None, fetch,
             credential_error: str | None = None, resource_id: str | None = None):
    """Authenticate, authorize, fetch, and audit one MCP tool call.

    RBAC is always decided on claim_id; resource_id only names a narrower
    audited resource (e.g. "CLM-.../DOC-..." for one document)."""
    request_id = request_id or uuid.uuid4().hex
    audit = {"action": tool, "tool": tool, "resource_id": resource_id or claim_id, "request_id": request_id}

    # 0. Unusable credentials (malformed or conflicting): reject before decoding.
    if credential_error is not None:
        log_access_event("mcp_call", result="denied", reason_code=credential_error, **audit)
        return error_envelope("UNAUTHENTICATED", "Authentication required.", request_id)

    # 1. Authentication: verify the JWT independently of the API.
    try:
        user = decode_access_token(access_token)
    except TokenError as error:
        log_access_event("mcp_call", result="denied", reason_code=error.reason, **audit)
        return error_envelope("UNAUTHENTICATED", "Authentication required.", request_id)
    except Exception as error:  # e.g. JWT secret not configured: fail closed
        log_access_event("mcp_call", result="error", reason_code="auth_unavailable",
                         reason=type(error).__name__, **audit)
        return error_envelope("INTERNAL", "Internal error.", request_id)

    # 2. Authorization: claim-level RBAC from the instructor data.
    decision = check_claim_access(user.user_id, claim_id)
    audit.update(user_id=user.user_id, user_group=decision.group)
    if not decision.allowed:
        log_access_event("mcp_call", result="denied", reason_code=decision.reason_code,
                         reason=decision.reason, **audit)
        return error_envelope("FORBIDDEN", f"Claim {claim_id} is not available to you.", request_id)

    # 3. Data access only after both checks pass.
    try:
        data = fetch()
    except Exception as error:
        log_access_event("mcp_call", result="error", reason_code="tool_failed",
                         reason=type(error).__name__, **audit)
        return error_envelope("INTERNAL", "Internal error.", request_id)

    log_access_event("mcp_call", result="allowed", **audit)
    return data
