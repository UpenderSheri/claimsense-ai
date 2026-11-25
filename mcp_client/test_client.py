"""MCP smoke test (also the Docker CMD).

Lists the MCP tools and fetches one claim, its policy and documents through
the authenticated MCP tools, as a real user.

Usage:
    export CLAIMSENSE_ACCESS_TOKEN=$(python scripts/get_token.py bob)
    python -m mcp_client.test_client [CLAIM_ID]

Exit codes: 0 success, 1 MCP refused the call, 2 no token provided.
"""

import asyncio
import os
import sys
import uuid

from mcp_client.client import (
    MCPToolError,
    _find_mcp_tool_error,
    call_tool_checked,
    open_session,
)
from services.request_context import request_context


async def main(claim_id: str):
    # stdio subprocess by default; MCP Streamable HTTP when CLAIMSENSE_MCP_URL is set.
    async with open_session() as session:
        tools = await session.list_tools()
        print("Available MCP tools:")
        for tool in tools.tools:
            print("-", tool.name)

        claim = await call_tool_checked(session, "get_claim", {"claim_id": claim_id})
        print("\nClaim ID:", claim.get("claim_id"))

        # Policy access is authorized through the claim (DEC-013).
        policy = await call_tool_checked(session, "get_policy", {"claim_id": claim_id})
        print("Policy ID:", policy.get("policy_id"))

        documents = await call_tool_checked(session, "get_documents", {"claim_id": claim_id})
        # Contract v2 envelope: {contract_version, claim_id, documents, count}.
        print("Contract version:", documents.get("contract_version"))
        print("Documents retrieved:", documents.get("count"))


def run(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    claim_id = argv[0] if argv else "CLM-2024-1800"
    token = os.environ.get("CLAIMSENSE_ACCESS_TOKEN")
    if not token:
        print("CLAIMSENSE_ACCESS_TOKEN is not set. Get one with: "
              "python scripts/get_token.py <username>", file=sys.stderr)
        return 2

    try:
        with request_context(None, uuid.uuid4().hex, access_token=token):
            asyncio.run(main(claim_id))
    except (MCPToolError, BaseExceptionGroup) as error:  # may arrive inside an ExceptionGroup
        found = _find_mcp_tool_error(error)
        if found is None:
            raise
        print(f"MCP refused the call: {found.code}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run())
