
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]


def extract_result(result):
    """Convert an MCP tool response into Python data."""
    if result.is_error:
        raise RuntimeError("MCP tool call failed")

    data = result.structured_content
    if data is None:
        data = json.loads(result.content[0].text)

    return data


async def get_claim_data(claim_id: str):
    """Retrieve a claim, its policy, and documents via MCP."""

    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(ROOT / "mcp_server" / "server.py")],
        cwd=str(ROOT),
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # Retrieve the claim
            claim_result = await session.call_tool(
                "get_claim",
                {"claim_id": claim_id},
            )
            claim = extract_result(claim_result)

            # Retrieve the associated policy
            policy_result = await session.call_tool(
                "get_policy",
                {"policy_id": claim["policy_id"]},
            )
            policy = extract_result(policy_result)

            # Retrieve supporting documents
            documents_result = await session.call_tool(
                "get_documents",
                {"claim_id": claim_id},
            )
            documents = extract_result(documents_result)

            if isinstance(documents, dict):
                documents = documents.get("result", [])

            return {
                "claim": claim,
                "policy": policy,
                "documents": documents,
            }
