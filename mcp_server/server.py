import json
import sys
import pymupdf

from pathlib import Path

# Allow `python mcp_server/server.py` to import project packages (services, mcp_server).
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from mcp.server.mcpserver import Context, MCPServer  # noqa: E402

from mcp_server.access import request_credentials, run_tool  # noqa: E402

# Create MCP server
mcp = MCPServer("ClaimSense MCP Server")

DATA_FILE = (
    PROJECT_ROOT
    / "data"
    / "instructor"
    / "claimsense_data.json"
)


def load_data():
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


# --- Data access (Milestone 3 logic, unchanged) --------------------------------

def _read_claim(claim_id: str) -> dict:
    data = load_data()

    for claim in data["claims"]:
        if claim["claim_id"] == claim_id:
            return claim

    return {"error": "Claim not found"}


def _read_policy_for_claim(claim_id: str) -> dict:
    """Return the policy of the given claim (DEC-013: policy access goes through a claim)."""
    data = load_data()

    claim = next((c for c in data["claims"] if c["claim_id"] == claim_id), None)
    if claim is None:
        return {"error": "Claim not found"}

    for policy in data["policies"]:
        if policy["policy_id"] == claim["policy_id"]:
            return policy

    return {"error": "Policy not found"}


def _read_documents(claim_id: str) -> list[dict]:
    document_folder = (
        PROJECT_ROOT
        / "data"
        / "instructor"
        / "session_pack"
        / "synthetic_documents"
        / "claims"
        / claim_id
    )

    documents = []

    for file_path in sorted(document_folder.glob("*.pdf")):
        with pymupdf.open(file_path) as pdf:
            content = "\n".join(
                page.get_text() for page in pdf
            )

        documents.append({
            "document_id": file_path.stem,
            "content": content,
        })

    return documents


# --- MCP tools: JWT verification + claim-level RBAC + audit (Step 9A) ----------
# The caller's JWT arrives in the request metadata (stdio) or the
# Authorization header (HTTP), never as a tool argument, so it is not part of
# any tool's input schema. The same tools serve both transports.

@mcp.tool()
def get_claim(claim_id: str, ctx: Context) -> dict:
    """Retrieve a claim the caller is authorized to read."""
    token, request_id, problem = request_credentials(ctx)
    return run_tool("get_claim", claim_id, token, request_id,
                    lambda: _read_claim(claim_id), credential_error=problem)


@mcp.tool()
def get_policy(claim_id: str, ctx: Context) -> dict:
    """Retrieve the policy of a claim the caller is authorized to read."""
    token, request_id, problem = request_credentials(ctx)
    return run_tool("get_policy", claim_id, token, request_id,
                    lambda: _read_policy_for_claim(claim_id), credential_error=problem)


@mcp.tool()
def get_documents(claim_id: str, ctx: Context) -> list[dict] | dict:
    """Retrieve instructor PDF documents for a claim the caller is authorized to read.

    Returns a list of documents, or an error envelope (dict) when denied.
    """
    token, request_id, problem = request_credentials(ctx)
    return run_tool("get_documents", claim_id, token, request_id,
                    lambda: _read_documents(claim_id), credential_error=problem)


if __name__ == "__main__":
    import os

    # In stdio mode stdout IS the MCP protocol channel: audit records must
    # never be written there, whatever the environment says.
    os.environ["CLAIMSENSE_ACCESS_AUDIT_SINK"] = "file"
    mcp.run(transport="stdio")
