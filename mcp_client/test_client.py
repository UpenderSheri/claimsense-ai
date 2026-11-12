import asyncio
import json
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]

async def main():
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(ROOT / "mcp_server" / "server.py")],
        cwd=str(ROOT),
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools = await session.list_tools()
            print("Available MCP tools:")
            for tool in tools.tools:
                print("-", tool.name)

            claim_result = await session.call_tool(
                "get_claim",
                {"claim_id": "CLM-2024-1800"},
            )

            if claim_result.is_error:
                raise RuntimeError("get_claim failed")

            claim = claim_result.structured_content
            if claim is None:
                claim = json.loads(claim_result.content[0].text)

            print("\nClaim ID:", claim.get("claim_id"))

            policy_result = await session.call_tool(
                "get_policy",
                {"policy_id": claim["policy_id"]},
            )

            if policy_result.is_error:
                raise RuntimeError("get_policy failed")

            policy = policy_result.structured_content
            if policy is None:
                policy = json.loads(policy_result.content[0].text)

            print("Policy ID:", policy.get("policy_id"))

            documents_result = await session.call_tool(
                "get_documents",
                {"claim_id": "CLM-2024-1800"},
            )

            if documents_result.is_error:
                raise RuntimeError("get_documents failed")

            documents = documents_result.structured_content
            if documents is None:
                documents = json.loads(documents_result.content[0].text)

            # MCP may wrap list results in a structured dictionary.
            if isinstance(documents, dict):
                documents = documents.get("result", [])

            print("Documents retrieved:", len(documents))


if __name__ == "__main__":
    asyncio.run(main())
