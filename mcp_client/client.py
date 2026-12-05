
import json
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import get_default_environment, stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from services.request_log import elapsed_ms, log_mcp_timing
from services.request_context import (
    REQUEST_ID_META_KEY,
    TOKEN_META_KEY,
    current_access_token,
    current_request_id,
)


ROOT = Path(__file__).resolve().parents[1]

# The MCP SDK starts the server with only HOME/PATH/SHELL/USER. The server
# needs the JWT secret to verify tokens and the audit file location to write
# its audit records. Nothing else from the environment is passed.
# Step 5.4B: the evaluation data override (services/data_source.py) is passed
# too; the server itself refuses it unless evaluation mode is on.
SERVER_ENV_KEYS = ("CLAIMSENSE_JWT_SECRET", "CLAIMSENSE_ACCESS_AUDIT_FILE",
                   "CLAIMSENSE_EVAL_MODE", "CLAIMSENSE_DATA_FILE", "CLAIMSENSE_DOCUMENT_TEXT_DIR")


def server_environment() -> dict:
    env = get_default_environment()
    env.update({key: os.environ[key] for key in SERVER_ENV_KEYS if os.environ.get(key)})
    return env


# Transport selection: stdio subprocess by default; MCP Streamable HTTP when
# CLAIMSENSE_MCP_URL is set (e.g. http://127.0.0.1:8080/mcp or a Lambda URL).
MCP_URL_ENV = "CLAIMSENSE_MCP_URL"
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


def mcp_url() -> str | None:
    """The MCP HTTP endpoint, or None for stdio. Plain http is only allowed
    for localhost, so a JWT is never sent unencrypted over a network."""
    url = os.environ.get(MCP_URL_ENV)
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in _LOCAL_HOSTS):
        return url
    raise ValueError(f"{MCP_URL_ENV} must use https (plain http only for localhost).")


def extract_result(result):
    """Convert an MCP tool response into Python data."""
    if result.is_error:
        raise RuntimeError("MCP tool call failed")

    data = result.structured_content
    if data is None:
        data = json.loads(result.content[0].text)

    return data


class MCPToolError(Exception):
    """The MCP server refused or failed a call. Carries only the contract code."""

    def __init__(self, code: str, request_id: str | None = None):
        super().__init__(code)
        self.code = code
        self.request_id = request_id


def raise_if_error_envelope(data) -> None:
    """Fail closed on a contract error envelope ({"error": {"code": ...}}).

    List results arrive wrapped as {"result": ...}, so the envelope may be nested.
    """
    payload = data.get("result", data) if isinstance(data, dict) else data
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        error = payload["error"]
        raise MCPToolError(str(error.get("code", "UNKNOWN")), error.get("request_id"))


def request_meta(include_token: bool = True) -> dict | None:
    """MCP request metadata: the caller's own JWT (stdio only) and the request ID.

    Comes from services.request_context (set by the API or the CLI). There is
    no fallback or service token: without a user JWT the server refuses.
    Over HTTP the JWT travels in the Authorization header instead.
    """
    meta = {
        TOKEN_META_KEY: current_access_token.get() if include_token else None,
        REQUEST_ID_META_KEY: current_request_id.get(),
    }
    meta = {key: value for key, value in meta.items() if value}
    return meta or None


async def call_tool_checked(session, tool_name: str, arguments: dict):
    """Call an MCP tool with the caller's JWT and raise MCPToolError if refused.

    The MCP server authenticates, authorizes and audits every call (one audit
    record per call, written by the server), so the client does not audit.
    """
    meta = request_meta(include_token=mcp_url() is None)
    data = extract_result(await session.call_tool(tool_name, arguments, meta=meta))
    raise_if_error_envelope(data)
    return data


def _find_mcp_tool_error(error: BaseException) -> MCPToolError | None:
    """Return the MCPToolError inside an exception (group), if any."""
    if isinstance(error, MCPToolError):
        return error
    if isinstance(error, BaseExceptionGroup):
        for inner in error.exceptions:
            found = _find_mcp_tool_error(inner)
            if found is not None:
                return found
    return None


async def get_claim_data(claim_id: str):
    """Retrieve a claim, its policy, and documents via MCP.

    Raises MCPToolError (unwrapped from the transport's task group) when the
    MCP server refuses a call, and MCPContractError when the server does not
    speak the supported contract version (fail closed, Step 5.3E).
    """
    try:
        raw = await _get_claim_data(claim_id)
    except BaseExceptionGroup as group:
        mcp_error = _find_mcp_tool_error(group)
        if mcp_error is not None:
            raise mcp_error from None
        raise
    return check_contract(raw["claim"], raw["policy"], raw["documents"])


# --- Contract compatibility (SoW contract §6; Step 5.3E, gap G-03) -----------
# This client requires contract major version 2. An outdated server (e.g. a
# Lambda deployed before the change) would silently hand pending OCR text,
# file-name document ids and personal data to the workflow, so any mismatch
# stops the request instead.

SUPPORTED_CONTRACT_MAJOR = "claimsense-mcp-2."
OCR_STATUSES = frozenset({"Completed", "Pending", "Failed"})
DOCUMENT_ID_PATTERN = re.compile(r"^DOC-\d{5}$")
# Fields a v2 server never returns (DEC-013 and contract §1 minimum data).
WITHHELD_CLAIM_FIELDS = frozenset({"holder", "access", "assigned_adjuster", "documents"})
WITHHELD_POLICY_FIELDS = frozenset({"holder_first", "holder_last"})
WITHHELD_DOCUMENT_FIELDS = frozenset({"uploaded_by"})


class MCPContractError(RuntimeError):
    """The MCP server's responses do not match the supported contract version.
    The message names the problem only; it never contains response data."""


def check_contract(claim, policy, documents) -> dict:
    """Validate the three tool responses against contract v2; return the
    workflow's input {claim, policy, documents, contract_version}."""
    if not isinstance(documents, dict) or "contract_version" not in documents:
        raise MCPContractError("MCP server did not report a contract version (outdated server?)")
    version = documents.get("contract_version")
    if not isinstance(version, str) or not version.startswith(SUPPORTED_CONTRACT_MAJOR):
        raise MCPContractError(f"Unsupported MCP contract version {version!r}; "
                               f"this client requires {SUPPORTED_CONTRACT_MAJOR}x")
    if not isinstance(claim, dict) or not isinstance(policy, dict):
        raise MCPContractError("Claim or policy response is not an object")
    if WITHHELD_CLAIM_FIELDS & set(claim) or WITHHELD_POLICY_FIELDS & set(policy):
        raise MCPContractError("MCP server returned fields the contract withholds")
    items = documents.get("documents")
    if not isinstance(items, list) or documents.get("count") != len(items):
        raise MCPContractError("Document response is malformed")
    for doc in items:
        if not isinstance(doc, dict) or not DOCUMENT_ID_PATTERN.fullmatch(str(doc.get("document_id"))):
            raise MCPContractError("Document id does not follow the contract (DOC-ddddd)")
        if doc.get("ocr_status") not in OCR_STATUSES:
            raise MCPContractError("Document has no valid ocr_status")
        if WITHHELD_DOCUMENT_FIELDS & set(doc):
            raise MCPContractError("MCP server returned fields the contract withholds")
        has_text = doc.get("content") is not None
        if has_text and doc["ocr_status"] != "Completed":
            raise MCPContractError("MCP server returned OCR text for a document that is not Completed")
        if doc.get("ocr_text_available") is not has_text:
            raise MCPContractError("ocr_text_available does not match the returned text")
    return {"claim": claim, "policy": policy, "documents": items, "contract_version": version}


@asynccontextmanager
async def open_session():
    """Open an initialized MCP client session on the configured transport."""
    url = mcp_url()
    if url:
        token = current_access_token.get()
        headers = {"Authorization": f"Bearer {token}"} if token else None
        async with create_mcp_http_client(headers=headers) as http_client:
            async with streamable_http_client(url, http_client=http_client) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session
        return

    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(ROOT / "mcp_server" / "server.py")],
        cwd=str(ROOT),
        env=server_environment(),
    )
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


class _Timing:
    """Step 11.5: measures one MCP read (session open, each tool call, total) and logs it."""

    def __init__(self, operation: str):
        self.operation = operation
        self.start = time.perf_counter()
        self.session_open_ms = None
        self.tools_ms = {}

    def opened(self):
        self.session_open_ms = elapsed_ms(self.start)

    async def call(self, session, tool_name: str, arguments: dict):
        start = time.perf_counter()
        try:
            return await call_tool_checked(session, tool_name, arguments)
        finally:
            self.tools_ms[tool_name] = elapsed_ms(start)

    def log(self, outcome: str):
        try:
            log_mcp_timing(request_id=current_request_id.get(), operation=self.operation,
                           transport="http" if os.environ.get(MCP_URL_ENV) else "stdio", outcome=outcome,
                           session_open_ms=self.session_open_ms, tools_ms=self.tools_ms,
                           total_ms=elapsed_ms(self.start))
        except Exception:
            pass                                          # metrics never break a request


async def _get_claim_data(claim_id: str):
    timing = _Timing("get_claim_data")
    outcome = "error"
    try:
        async with open_session() as session:
            timing.opened()
            # Retrieve the claim
            claim = await timing.call(session, "get_claim", {"claim_id": claim_id})
            # Retrieve the associated policy (authorized through the claim, DEC-013)
            policy = await timing.call(session, "get_policy", {"claim_id": claim_id})
            # Retrieve supporting documents
            documents = await timing.call(session, "get_documents", {"claim_id": claim_id})
        outcome = "ok"
        return {
            "claim": claim,
            "policy": policy,
            "documents": documents,
        }
    finally:
        timing.log(outcome)


# --- Step 5.9 (contract 2.1): original PDF for the console -------------------

async def get_document_pdf(claim_id: str, document_id: str) -> dict:
    """Retrieve one document's PDF via MCP (the server authorizes and audits).

    Returns the server's envelope with `content` (bytes) instead of base64.
    Raises MCPToolError when refused and MCPContractError when the server does
    not speak contract 2.x or the payload is malformed (fail closed).
    """
    async def _call():
        timing = _Timing("get_document_pdf")
        outcome = "error"
        try:
            async with open_session() as session:
                timing.opened()
                result = await timing.call(session, "get_document_pdf",
                                           {"claim_id": claim_id, "document_id": document_id})
            outcome = "ok"
            return result
        finally:
            timing.log(outcome)
    try:
        data = await _call()
    except BaseExceptionGroup as group:
        mcp_error = _find_mcp_tool_error(group)
        if mcp_error is not None:
            raise mcp_error from None
        raise
    if isinstance(data, dict) and isinstance(data.get("error"), str):
        return {"error": data["error"]}
    version = data.get("contract_version") if isinstance(data, dict) else None
    if not isinstance(version, str) or not version.startswith(SUPPORTED_CONTRACT_MAJOR):
        raise MCPContractError(f"Unsupported MCP contract version {version!r}")
    if data.get("claim_id") != claim_id or data.get("document_id") != document_id:
        raise MCPContractError("PDF response does not match the requested document")
    if data.get("available") is True:
        import base64
        content = base64.b64decode(data.get("content_base64") or "", validate=True)
        if not content.startswith(b"%PDF-") or len(content) != data.get("size_bytes"):
            raise MCPContractError("PDF response is malformed")
        data = {**{k: v for k, v in data.items() if k != "content_base64"}, "content": content}
    return data
