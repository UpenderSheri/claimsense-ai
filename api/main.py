"""ClaimSense AI API (Milestone 4).

Run from the project root:
    uvicorn api.main:app --reload

Order of checks on the protected endpoint (fail closed, all audited):
  1. JWT authentication          -> 401 if missing/invalid/expired
  2. Role + per-claim RBAC        -> 403 "Access to this claim is denied."
  3. Only then: Milestone 3 workflow (MCP, RAG, agents), unchanged.

MCP stays internal: it is reached only through run_claim_workflow().
"""

import asyncio
import time
import uuid
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, HTTPException, Request, status  # noqa: E402
from fastapi.security import OAuth2PasswordRequestForm  # noqa: E402

from claimsense_agents import agent_executor, disable_sdk_tracing  # noqa: E402
from claimsense_agents.run_claim_workflow import run_claim_workflow  # noqa: E402
from mcp_client.client import MCPToolError  # noqa: E402
from services.access_audit import log_access_event  # noqa: E402
from services.auth import (  # noqa: E402
    ACCESS_TOKEN_EXPIRE_MINUTES,
    AuthenticatedUser,
    authenticate_user,
    create_access_token,
    credentials_exception,
    get_current_user,
    get_jwt_secret,
    oauth2_scheme,
)
from services.rbac import PERMISSION_REQUEST_RECOMMENDATION, check_claim_access  # noqa: E402
from services.request_context import request_context  # noqa: E402
from services.request_log import elapsed_ms, log_http_request  # noqa: E402

ACCESS_DENIED_DETAIL = "Access to this claim is denied."
WORKFLOW_FAILED_DETAIL = "Claim workflow failed."
MCP_DENIALS = {"UNAUTHENTICATED", "FORBIDDEN"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_jwt_secret()  # Fail fast at startup if CLAIMSENSE_JWT_SECRET is missing/weak.
    disable_sdk_tracing()  # Step 5.7B.2: no SDK trace export to OpenAI (ADR-021).
    yield
    # Step 5.7B.1: close the agent HTTP client on its own loop, close the
    # loop and stop the agent thread (blocking work, so off the server loop).
    await asyncio.to_thread(agent_executor.shutdown)


app = FastAPI(title="ClaimSense AI API", lifespan=lifespan)


@app.middleware("http")
async def request_id_and_metrics(request: Request, call_next):
    """Give every request an ID that links its audit records, and log one
    metrics line (status, duration) per request - including unhandled errors."""
    request.state.request_id = uuid.uuid4().hex
    start = time.perf_counter()
    status_code = 500  # used if call_next raises
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = request.state.request_id
        return response
    finally:
        log_http_request(
            request_id=request.state.request_id,
            method=request.method,
            path=request.url.path,  # no query string
            status=status_code,
            duration_ms=elapsed_ms(start),
        )


def authenticated_user(
    request: Request,
    token: str | None = Depends(oauth2_scheme),
) -> AuthenticatedUser:
    """Validate the bearer token (services.auth) and audit failures.

    The verified token is kept on request.state (never logged) so it can be
    forwarded to the MCP server, which verifies it again independently.
    """
    try:
        user = get_current_user(request, token)
        request.state.access_token = token
        return user
    except HTTPException:
        log_access_event(
            "token_validation",
            action=f"{request.method} {request.url.path}",
            resource_id=request.path_params.get("claim_id"),
            result="denied",
            reason_code=getattr(request.state, "auth_failure_reason", "invalid_token"),
            request_id=request.state.request_id,
        )
        raise


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/token")
def login(request: Request, form: OAuth2PasswordRequestForm = Depends()):
    """OAuth2 password flow: exchange username/password for a JWT."""
    user = authenticate_user(form.username, form.password)

    if user is None:
        log_access_event(
            "login",
            action="POST /token",
            attempted_user_id=form.username,
            result="denied",
            reason_code="invalid_credentials",
            request_id=request.state.request_id,
        )
        raise credentials_exception("Incorrect username or password")

    log_access_event(
        "login",
        action="POST /token",
        user_id=user.user_id,
        user_group=user.group,
        result="allowed",
        request_id=request.state.request_id,
    )
    return {
        "access_token": create_access_token(user),
        "token_type": "bearer",
        "expires_in": ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    }


# Sync (def) on purpose: FastAPI runs it in a worker thread, where the
# Milestone 3 workflow can call asyncio.run() (MCP). Agent calls are handed
# to the dedicated agent thread (claimsense_agents/agent_executor.py).
@app.post("/claims/{claim_id}/recommendation")
def claim_recommendation(
    claim_id: str,
    request: Request,
    user: AuthenticatedUser = Depends(authenticated_user),
):
    request_id = request.state.request_id

    # Authorization: deterministic, before any MCP, RAG or agent call.
    decision = check_claim_access(user.user_id, claim_id, PERMISSION_REQUEST_RECOMMENDATION)
    log_access_event(
        "authorization",
        action=PERMISSION_REQUEST_RECOMMENDATION,
        user_id=user.user_id,
        user_group=decision.group,
        resource_id=claim_id,
        result="allowed" if decision.allowed else "denied",
        reason_code=decision.reason_code,
        reason=decision.reason,  # detailed reason stays in the audit log only
        request_id=request_id,
    )
    if not decision.allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED_DETAIL)

    # Run the unchanged Milestone 3 workflow with the request context set in
    # this worker thread (propagates into asyncio.run -> MCP client, which
    # forwards the caller's own JWT to the MCP server).
    workflow_start = time.perf_counter()
    try:
        with request_context(user.user_id, request_id, user.group,
                             access_token=request.state.access_token):
            result = run_claim_workflow(claim_id)
    except MCPToolError as error:
        # The MCP server refused independently (defense in depth).
        log_access_event(
            "workflow",
            action="run_claim_workflow",
            user_id=user.user_id,
            user_group=user.group,
            resource_id=claim_id,
            result="denied" if error.code in MCP_DENIALS else "error",
            reason_code=f"mcp_{error.code.lower()}",
            reason="MCPToolError",
            request_id=request_id,
            duration_ms=elapsed_ms(workflow_start),
        )
        if error.code == "UNAUTHENTICATED":
            raise credentials_exception()
        if error.code == "FORBIDDEN":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED_DETAIL)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=WORKFLOW_FAILED_DETAIL,
        )
    except Exception as error:
        log_access_event(
            "workflow",
            action="run_claim_workflow",
            user_id=user.user_id,
            user_group=user.group,
            resource_id=claim_id,
            result="error",
            reason_code="workflow_exception",
            reason=type(error).__name__,
            request_id=request_id,
            duration_ms=elapsed_ms(workflow_start),
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=WORKFLOW_FAILED_DETAIL,
        )

    log_access_event(
        "workflow",
        action="run_claim_workflow",
        user_id=user.user_id,
        user_group=user.group,
        resource_id=claim_id,
        result="success",
        reason_code=result.get("recommendation"),
        reason=result.get("decision_source"),
        request_id=request_id,
        duration_ms=elapsed_ms(workflow_start),
        decision=result.get("decision"),
        specialist_route=result.get("specialist_route"),
        engine=result.get("engine"),
        gate_fired=result.get("gate_fired"),
    )
    return result
