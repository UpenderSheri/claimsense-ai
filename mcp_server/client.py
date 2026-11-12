import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


ROOT = Path(__file__).resolve().parents[1]


def parse_mcp_result(result, tool_name):
    """
    Convert an MCP tool response into Python data.
    """

    if result.is_error:
        raise RuntimeError(f"MCP tool failed: {tool_name}")

    data = result.structured_content

    if data is None:
        if not result.content:
            raise RuntimeError(
                f"MCP tool returned no content: {tool_name}"
            )

        data = json.loads(result.content[0].text)

    if data is None:
        raise ValueError(f"MCP tool returned no data: {tool_name}")

    return data


async def fetch_claim_data(claim_id):
    """
    Retrieve claim, policy and documents through MCP.
    """

    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(ROOT / "mcp_server" / "server.py")],
        cwd=str(ROOT),
    )

    async with stdio_client(server_params) as (read, write):

        async with ClientSession(read, write) as session:

            await session.initialize()

            # 1. Retrieve claim
            claim_result = await session.call_tool(
                "get_claim",
                {"claim_id": claim_id},
            )

            claim = parse_mcp_result(
                claim_result,
                "get_claim",
            )

            if not isinstance(claim, dict) or not claim.get("policy_id"):
                raise ValueError("MCP returned an invalid claim")

            # 2. Retrieve policy
            policy_result = await session.call_tool(
                "get_policy",
                {"policy_id": claim["policy_id"]},
            )

            policy = parse_mcp_result(
                policy_result,
                "get_policy",
            )

            if not isinstance(policy, dict):
                raise ValueError("MCP returned an invalid policy")

            # 3. Retrieve documents
            documents_result = await session.call_tool(
                "get_documents",
                {"claim_id": claim_id},
            )

            documents = parse_mcp_result(
                documents_result,
                "get_documents",
            )

            # MCP may wrap a list in a dictionary
            if isinstance(documents, dict):
                documents = documents.get("result", [])

            if not isinstance(documents, list):
                raise ValueError("MCP returned invalid documents")

            return claim, policy, documents


def get_claim_data(claim_id):
    """
    Synchronous entry point for the Central Coordinator.
    """

    return asyncio.run(fetch_claim_data(claim_id))