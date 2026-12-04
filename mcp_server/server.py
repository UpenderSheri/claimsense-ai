import base64
import json
import re
import sys
import pymupdf

from pathlib import Path

# Allow `python mcp_server/server.py` to import project packages (services, mcp_server).
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from mcp.server.mcpserver import Context, MCPServer  # noqa: E402

from mcp_server.access import request_credentials, run_tool  # noqa: E402
from services.access_audit import CONTRACT_VERSION  # noqa: E402
from services.data_source import data_file, document_text_dir  # noqa: E402
from services.model_input import redact_holder_names  # noqa: E402

# Create MCP server
mcp = MCPServer("ClaimSense MCP Server")

DATA_FILE = (
    PROJECT_ROOT
    / "data"
    / "instructor"
    / "claimsense_data.json"
)


def load_data():
    # Evaluation runs may substitute a fixture dataset (services/data_source.py).
    return json.loads(data_file(DATA_FILE).read_text(encoding="utf-8"))


# --- Data access: contract shapes (SoW contract §1, data shapes §1-§3) ----------
# Step 5.3E (G-01): the tools return contract fields only. The full internal
# records (holder name, access map, assigned adjuster, uploader) stay on the
# server, where RBAC (mcp_server/access.py) reads them; they never leave it.
# assigned_adjuster and uploaded_by are listed in the contract but marked
# "never sent to the model"; no consumer of the tools needs them, so under
# contract §1 "Minimum data" they are withheld too (project decision).

CLAIM_FIELDS = (
    "claim_id", "policy_id", "vehicle_vin", "vehicle_year", "vehicle_make", "vehicle_model",
    "vehicle_acv_usd", "incident_date", "incident_type", "incident_description",
    "damage_description", "repair_estimate_usd", "injuries_reported", "police_report_filed",
    "prior_claims_12mo", "fraud_risk_score", "claim_status", "created_at",
)
POLICY_FIELDS = (
    "policy_id", "vehicle_vin", "vehicle_year", "vehicle_make", "vehicle_model", "vehicle_acv_usd",
    "coverage_type", "collision_coverage", "comprehensive_coverage", "collision_deductible_usd",
    "comprehensive_deductible_usd", "liability_limit", "medpay_limit_usd", "policy_status",
    "policy_start", "policy_end",
)  # holder_first / holder_last are not in the contract (DEC-013)
DOCUMENT_FIELDS = ("document_id", "claim_id", "document_type", "description", "upload_date",
                   "page_count", "ocr_status")


def _project(record: dict, fields) -> dict:
    return {field: record[field] for field in fields if field in record}


def _internal_records(claim_id: str):
    """(claim, policy) internal records, or (None, None)."""
    data = load_data()
    claim = next((c for c in data["claims"] if c["claim_id"] == claim_id), None)
    if claim is None:
        return None, None
    policy = next((p for p in data["policies"] if p["policy_id"] == claim["policy_id"]), None)
    return claim, policy


def _read_claim(claim_id: str) -> dict:
    claim, _ = _internal_records(claim_id)
    return _project(claim, CLAIM_FIELDS) if claim else {"error": "Claim not found"}


def _read_policy_for_claim(claim_id: str) -> dict:
    """Return the policy of the given claim (DEC-013: policy access goes through a claim)."""
    claim, policy = _internal_records(claim_id)
    if claim is None:
        return {"error": "Claim not found"}
    return _project(policy, POLICY_FIELDS) if policy else {"error": "Policy not found"}


DOCUMENT_ROOT = PROJECT_ROOT / "data" / "instructor" / "session_pack" / "synthetic_documents" / "claims"
OCR_COMPLETED = "Completed"


def _pdf_paths(claim_id: str) -> dict[str, Path]:
    """PDF files of the claim keyed by contract document id (file names are DOC-ddddd_TYPE.pdf)."""
    return {path.stem.split("_", 1)[0]: path for path in sorted((DOCUMENT_ROOT / claim_id).glob("*.pdf"))}


def _read_documents(claim_id: str) -> dict:
    """The claim's document inventory with OCR text (Steps 5.3C/5.3E).

    - Every inventory record is returned (contract §3.3 list), in contract
      fields only; files outside the inventory are never served.
    - Contract §3.4: text is null unless ocr_status is Completed. The PDF of a
      Pending/Failed document is never opened.
    - The policyholder's name is redacted from the text here, at the boundary,
      because the name itself is no longer returned to any caller (DEC-013).
    """
    claim, policy = _internal_records(claim_id)
    records = [d for d in (claim or {}).get("documents") or [] if d.get("claim_id") == claim_id]
    pdfs = _pdf_paths(claim_id)
    text_dir = document_text_dir()  # evaluation fixtures only (services/data_source.py)
    documents = []
    for record in records:
        content = None
        path = pdfs.get(record["document_id"])
        text_file = text_dir / claim_id / f"{record['document_id']}.txt" if text_dir else None
        if record.get("ocr_status") == OCR_COMPLETED:
            if text_file is not None and text_file.is_file():
                raw = text_file.read_text(encoding="utf-8")
            elif path is not None:
                with pymupdf.open(path) as pdf:
                    raw = "\n".join(page.get_text() for page in pdf)
            else:
                raw = None
            if raw is not None:
                content = redact_holder_names(raw, claim, policy or {})
        documents.append({**_project(record, DOCUMENT_FIELDS),
                          "ocr_text_available": content is not None,
                          "content": content})
    return {"contract_version": CONTRACT_VERSION, "claim_id": claim_id,
            "documents": documents, "count": len(documents)}


# Step 5.9 (contract 2.1): the original PDF for human review in the console.
# Same rules as get_documents: only an inventory document of the claim, and
# only when its OCR is Completed (a Pending/Failed document is never opened).
DOCUMENT_ID = re.compile(r"DOC-\d{5}")
MAX_PDF_BYTES = 4 * 1024 * 1024        # well under the Lambda response limit once base64-encoded


def _read_document_pdf(claim_id: str, document_id: str) -> dict:
    claim, _ = _internal_records(claim_id)
    record = next((d for d in (claim or {}).get("documents") or []
                   if d.get("claim_id") == claim_id and d.get("document_id") == document_id), None)
    if not DOCUMENT_ID.fullmatch(document_id or "") or record is None:
        return {"error": "Document not found"}
    envelope = {"contract_version": CONTRACT_VERSION, "claim_id": claim_id, "document_id": document_id,
                "document_type": record.get("document_type"), "ocr_status": record.get("ocr_status")}
    if record.get("ocr_status") != OCR_COMPLETED:
        return {**envelope, "available": False, "reason": "ocr_not_completed"}
    path = _pdf_paths(claim_id).get(document_id)
    if path is None or not path.is_file() or path.stat().st_size > MAX_PDF_BYTES:
        return {**envelope, "available": False, "reason": "file_unavailable"}
    data = path.read_bytes()
    return {**envelope, "available": True, "media_type": "application/pdf", "size_bytes": len(data),
            "content_base64": base64.b64encode(data).decode("ascii")}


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
def get_documents(claim_id: str, ctx: Context) -> dict:
    """Retrieve the document inventory (with OCR text when Completed) of a claim
    the caller is authorized to read.

    Returns {contract_version, claim_id, documents, count}, or an error
    envelope when denied.
    """
    token, request_id, problem = request_credentials(ctx)
    return run_tool("get_documents", claim_id, token, request_id,
                    lambda: _read_documents(claim_id), credential_error=problem)


@mcp.tool()
def get_document_pdf(claim_id: str, document_id: str, ctx: Context) -> dict:
    """Retrieve the original PDF (base64) of one inventory document of a claim
    the caller is authorized to read; only when its OCR is Completed.

    Returns {contract_version, claim_id, document_id, document_type, ocr_status,
    available, ...} or an error envelope when denied.
    """
    token, request_id, problem = request_credentials(ctx)
    return run_tool("get_document_pdf", claim_id, token, request_id,
                    lambda: _read_document_pdf(claim_id, document_id), credential_error=problem,
                    resource_id=f"{claim_id}/{document_id}"[:120])


if __name__ == "__main__":
    import os

    # In stdio mode stdout IS the MCP protocol channel: audit records must
    # never be written there, whatever the environment says.
    os.environ["CLAIMSENSE_ACCESS_AUDIT_SINK"] = "file"
    mcp.run(transport="stdio")
