"""Per-request context (Milestone 4).

Carries the caller's identity, request ID and JWT from the API layer (or the
CLI) down to the MCP client, without changing run_claim_workflow().

How it propagates:
- The API sets these values inside the (sync) endpoint, i.e. in the worker
  thread that then calls run_claim_workflow().
- asyncio.run() copies the calling thread's context into its event loop,
  so get_claim_data() sees the same values.
- The MCP client forwards the JWT and request ID to the MCP server in the
  request metadata (TOKEN_META_KEY / REQUEST_ID_META_KEY), never as tool
  arguments. The server verifies the JWT itself.

Rules:
- The access token is a credential: it is never logged, printed, or put in
  an error message.
- None of these values are added to agent prompts: the model never learns
  who is asking (SoW DEC-005).
"""

from contextlib import contextmanager
from contextvars import ContextVar

# MCP request-metadata keys shared by the MCP client and server.
TOKEN_META_KEY = "claimsense/access_token"
REQUEST_ID_META_KEY = "claimsense/request_id"

current_user_id: ContextVar[str | None] = ContextVar("claimsense_user_id", default=None)
current_request_id: ContextVar[str | None] = ContextVar("claimsense_request_id", default=None)
current_user_group: ContextVar[str | None] = ContextVar("claimsense_user_group", default=None)
current_access_token: ContextVar[str | None] = ContextVar("claimsense_access_token", default=None)


@contextmanager
def request_context(
    user_id: str | None,
    request_id: str | None,
    user_group: str | None = None,
    access_token: str | None = None,
):
    """Set the request values for the enclosed block, then restore them."""
    tokens = [
        (current_user_id, current_user_id.set(user_id)),
        (current_request_id, current_request_id.set(request_id)),
        (current_user_group, current_user_group.set(user_group)),
        (current_access_token, current_access_token.set(access_token)),
    ]
    try:
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)
