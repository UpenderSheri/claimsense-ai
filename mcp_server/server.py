import json
from pathlib import Path


from mcp.server.mcpserver import MCPServer

# Create MCP server
mcp = MCPServer("ClaimSense MCP Server")

DATA_FILE = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "instructor"
    / "claimsense_data.json"
)


def load_data():
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


@mcp.tool()
def get_claim(claim_id: str) -> dict:
    """Retrieve a claim by its claim ID."""
    data = load_data()

    for claim in data["claims"]:
        if claim["claim_id"] == claim_id:
            return claim

    return {"error": "Claim not found"}


@mcp.tool()
def get_policy(policy_id: str) -> dict:
    """Retrieve a policy by its policy ID."""
    data = load_data()

    for policy in data["policies"]:
        if policy["policy_id"] == policy_id:
            return policy

    return {"error": "Policy not found"}


@mcp.tool()
def get_documents(claim_id: str) -> list[dict]:
    """Retrieve synthetic text documents associated with a claim."""
    document_folder = (
        Path(__file__).resolve().parents[1]
        / "data"
        / "synthetic_documents"
        / claim_id
    )

    documents = []

    for file_path in sorted(document_folder.glob("*.txt")):
        documents.append({
            "document_id": file_path.stem,
            "content": file_path.read_text(encoding="utf-8"),
        })

    return documents


if __name__ == "__main__":
    mcp.run(transport="stdio")
