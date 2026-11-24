"""ClaimSense MCP server over MCP Streamable HTTP (Milestone 4, Step 9C).

The SAME MCPServer, tools and run_tool() as the stdio server - this module
only exposes them as an ASGI app. Used locally with uvicorn and, in Step 9C-2,
inside AWS Lambda via the Lambda Web Adapter:

    uvicorn mcp_server.http_app:app --host 127.0.0.1 --port 8080

- Stateless JSON mode: each MCP request is one HTTP request with one JSON
  response (no server-side sessions or long-lived streams), which suits Lambda.
- Callers must send "Authorization: Bearer <user JWT>"; every tool verifies
  it and enforces claim-level RBAC (mcp_server/access.py).
- DNS-rebinding protection: only Host headers in CLAIMSENSE_MCP_ALLOWED_HOSTS
  (comma-separated, "host:*" allows any port) are accepted; others get 421.
- Audit records: set CLAIMSENSE_ACCESS_AUDIT_SINK=stdout so they reach
  CloudWatch Logs in Lambda (default remains the local file).
"""

import os

from mcp.server.transport_security import TransportSecuritySettings

from mcp_server.lambda_secrets import load_jwt_secret_if_configured
from mcp_server.server import mcp

# On Lambda (CLAIMSENSE_JWT_SECRET_SSM_PARAM set): load the JWT secret from SSM
# at cold start, failing closed so the app never starts without it.
# Locally this is a no-op.
load_jwt_secret_if_configured()

ALLOWED_HOSTS_ENV = "CLAIMSENSE_MCP_ALLOWED_HOSTS"
DEFAULT_ALLOWED_HOSTS = "127.0.0.1:*,localhost:*"
MCP_PATH = "/mcp"


def allowed_hosts() -> list[str]:
    raw = os.environ.get(ALLOWED_HOSTS_ENV, DEFAULT_ALLOWED_HOSTS)
    return [host.strip() for host in raw.split(",") if host.strip()]


def build_app():
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts(),
        allowed_origins=[],  # no browser callers
    )
    return mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=security,
    )


app = build_app()
