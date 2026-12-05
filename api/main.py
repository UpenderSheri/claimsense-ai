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
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, HTTPException, Request, status  # noqa: E402
from pydantic import BaseModel, ConfigDict, Field  # noqa: E402
from fastapi.responses import RedirectResponse, Response  # noqa: E402
from fastapi.security import OAuth2PasswordRequestForm  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from claimsense_agents import agent_executor, disable_sdk_tracing  # noqa: E402
from claimsense_agents.run_claim_workflow import run_claim_workflow  # noqa: E402
from mcp_client.client import MCPContractError, MCPToolError, get_claim_data, get_document_pdf  # noqa: E402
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
from services import quota, quota_settings  # noqa: E402
from services.admin import is_admin  # noqa: E402
from services.rbac import (  # noqa: E402
    PERMISSION_REQUEST_RECOMMENDATION,
    accessible_claim_ids,
    check_claim_access,
    known_user_ids,
    user_profile,
)
from services.request_context import request_context  # noqa: E402
from services.request_log import elapsed_ms, log_http_request  # noqa: E402

ACCESS_DENIED_DETAIL = "Access to this claim is denied."
WORKFLOW_FAILED_DETAIL = "Claim workflow failed."
MCP_DENIALS = {"UNAUTHENTICATED", "FORBIDDEN"}

# Step 5.9: console and read-only endpoints.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONSOLE_DIR = PROJECT_ROOT / "app" / "console"
CORPUS_FILE = PROJECT_ROOT / "data" / "instructor" / "claimsense_data.json"
DOCUMENT_VIEWERS_ENV = "CLAIMSENSE_DOCUMENT_VIEWERS"
DOCUMENTS_DENIED_DETAIL = "Document viewing is not enabled for this account."
DOCUMENT_NOT_FOUND_DETAIL = "Document not found."
DOCUMENT_NOT_READY_DETAIL = "This document is not available yet (OCR not completed)."
CLAIM_READ_FAILED_DETAIL = "Claim details are unavailable."
QUOTA_DETAIL = "Daily recommendation limit reached ({limit} per day). Try again tomorrow."
RECOMMENDATIONS_DISABLED_DETAIL = "New recommendations are currently disabled by an administrator."
QUOTA_UNAVAILABLE_DETAIL = ("New recommendations are temporarily unavailable (the limit setting cannot be read). "
                            "Claim details can still be viewed.")
ADMIN_DENIED_DETAIL = "Administrator access required."
SETTINGS_UNAVAILABLE_DETAIL = "The setting could not be saved. The previous value is still in force."
CONSOLE_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; "
               "frame-src blob:; object-src 'none'; connect-src 'self'; base-uri 'none'; "
               "form-action 'self'; frame-ancestors 'none'")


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
        # Step 5.9: baseline security headers; the console gets a strict CSP.
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        path = request.url.path
        if path.startswith("/console"):
            response.headers["Content-Security-Policy"] = CONSOLE_CSP
            response.headers["X-Frame-Options"] = "DENY"
            # Always revalidate the page and its assets (cheap with ETags), so a
            # browser never pairs a new page with an outdated cached script.
            response.headers["Cache-Control"] = "no-cache"
        elif path.startswith(("/claims", "/me", "/token", "/policy-clauses", "/admin")):
            response.headers.setdefault("Cache-Control", "no-store")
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

    # Step 5.9: daily cost brake, after authorization and before any MCP,
    # RAG or agent call (services/quota.py; in-memory, one task).
    # Step 11.5: the limit is the administrator setting (SSM); if it cannot be
    # read, new recommendations are blocked (503) - sign-in and claim reads are not affected.
    allowed, used, limit, setting = quota.try_consume(user.user_id)
    if not allowed:
        unavailable = setting == quota_settings.UNAVAILABLE
        reason_code = ("quota_setting_unavailable" if unavailable
                       else "recommendations_disabled" if limit == 0 else "daily_quota_exceeded")
        log_access_event(
            "authorization",
            action="claims:recommend:quota",
            user_id=user.user_id,
            user_group=decision.group,
            resource_id=claim_id,
            result="denied",
            reason_code=reason_code,
            reason=f"{used} of {limit} used today; setting {setting}",
            request_id=request_id,
        )
        if unavailable:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=QUOTA_UNAVAILABLE_DETAIL)
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                            detail=RECOMMENDATIONS_DISABLED_DETAIL if limit == 0 else QUOTA_DETAIL.format(limit=limit))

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


# --- Step 5.9: console support (read-only; same authentication, RBAC, audit) -----

def document_viewers() -> set[str]:
    """Accounts allowed to open original PDFs: CLAIMSENSE_DOCUMENT_VIEWERS
    (comma-separated), or by default the instructor's evaluator accounts.
    Any other account (e.g. a future guest) is refused."""
    raw = os.environ.get(DOCUMENT_VIEWERS_ENV)
    if raw is None:
        return set(known_user_ids())
    return {name.strip() for name in raw.split(",") if name.strip()}


def _authorize_claim(user: AuthenticatedUser, claim_id: str, action: str, request_id: str):
    decision = check_claim_access(user.user_id, claim_id, PERMISSION_REQUEST_RECOMMENDATION)
    log_access_event(
        "authorization", action=action, user_id=user.user_id, user_group=decision.group,
        resource_id=claim_id, result="allowed" if decision.allowed else "denied",
        reason_code=decision.reason_code, reason=decision.reason, request_id=request_id,
    )
    if not decision.allowed:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED_DETAIL)
    return decision


def _call_mcp(user: AuthenticatedUser, request: Request, claim_id: str, action: str, coroutine_factory):
    """Run one MCP read with the caller's own JWT; map refusals like the workflow."""
    try:
        with request_context(user.user_id, request.state.request_id, user.group,
                             access_token=request.state.access_token):
            return asyncio.run(coroutine_factory())
    except MCPToolError as error:
        log_access_event("workflow", action=action, user_id=user.user_id, user_group=user.group,
                         resource_id=claim_id, result="denied" if error.code in MCP_DENIALS else "error",
                         reason_code=f"mcp_{error.code.lower()}", reason="MCPToolError",
                         request_id=request.state.request_id)
        if error.code == "UNAUTHENTICATED":
            raise credentials_exception()
        if error.code == "FORBIDDEN":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED_DETAIL)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=CLAIM_READ_FAILED_DETAIL)
    except Exception as error:
        log_access_event("workflow", action=action, user_id=user.user_id, user_group=user.group,
                         resource_id=claim_id, result="error",
                         reason_code="contract_error" if isinstance(error, MCPContractError) else "mcp_unavailable",
                         reason=type(error).__name__, request_id=request.state.request_id)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=CLAIM_READ_FAILED_DETAIL)


@app.get("/me")
def me(user: AuthenticatedUser = Depends(authenticated_user)):
    """The signed-in user's own profile (from the instructor data, never the token)."""
    profile = user_profile(user.user_id) or {"user_id": user.user_id, "name": None,
                                             "group": user.group, "role": user.group}
    body = {**profile, "can_view_documents": user.user_id in document_viewers(),
            "is_admin": is_admin(user.user_id)}
    if body["is_admin"]:
        # Step 11.5: usage is shown to administrators only; everyone's quota is
        # still enforced on the server (claim_recommendation).
        used, limit = quota.usage(user.user_id)
        body.update(recommendations_today=used, daily_recommendation_limit=limit)
    return body


@app.get("/claims")
def list_claims(request: Request, user: AuthenticatedUser = Depends(authenticated_user)):
    """Claim ids this user may work on (the same RBAC as every claim request)."""
    claim_ids = accessible_claim_ids(user.user_id)
    log_access_event("authorization", action="claims:list", user_id=user.user_id, user_group=user.group,
                     result="allowed", reason_code="listed", reason=f"{len(claim_ids)} claims",
                     request_id=request.state.request_id)
    return {"claims": [{"claim_id": claim_id} for claim_id in claim_ids], "count": len(claim_ids)}


@app.get("/claims/{claim_id}")
def claim_details(claim_id: str, request: Request, user: AuthenticatedUser = Depends(authenticated_user)):
    """Claim, policy and document inventory through MCP (no OCR text returned)."""
    _authorize_claim(user, claim_id, "claims:read", request.state.request_id)
    data = _call_mcp(user, request, claim_id, "claims:read", lambda: get_claim_data(claim_id))
    documents = [{k: v for k, v in doc.items() if k != "content"} for doc in data["documents"]]
    return {"claim": data["claim"], "policy": data["policy"], "documents": documents,
            "contract_version": data["contract_version"],
            "can_view_documents": user.user_id in document_viewers()}


@app.get("/claims/{claim_id}/documents/{document_id}/pdf")
def document_pdf(claim_id: str, document_id: str, request: Request,
                 user: AuthenticatedUser = Depends(authenticated_user)):
    """The original PDF of an authorized claim's document (evaluator accounts only)."""
    request_id = request.state.request_id
    if user.user_id not in document_viewers():
        log_access_event("authorization", action="documents:view", user_id=user.user_id,
                         user_group=user.group, resource_id=f"{claim_id}/{document_id}"[:120],
                         result="denied", reason_code="document_viewing_not_enabled",
                         request_id=request_id)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=DOCUMENTS_DENIED_DETAIL)
    _authorize_claim(user, claim_id, "documents:view", request_id)
    data = _call_mcp(user, request, claim_id, "documents:view",
                     lambda: get_document_pdf(claim_id, document_id))
    if "error" in data:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=DOCUMENT_NOT_FOUND_DETAIL)
    if data.get("available") is not True:
        if data.get("reason") == "ocr_not_completed":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=DOCUMENT_NOT_READY_DETAIL)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=DOCUMENT_NOT_FOUND_DETAIL)
    return Response(content=data["content"], media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{document_id}.pdf"',
        "Cache-Control": "no-store",
    })


@app.get("/policy-clauses")
def policy_clauses(user: AuthenticatedUser = Depends(authenticated_user)):
    """Clause ids and titles of the policy manual (to label citations on the card)."""
    corpus = json.loads(CORPUS_FILE.read_text(encoding="utf-8")).get("corpus", [])
    return {"clauses": {c["id"]: c.get("title") for c in corpus if c.get("id")}}


# --- Step 11.5: administrator settings (separate from the claims RBAC) -------------

class QuotaUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    daily_limit: int = Field(ge=0, le=quota.MAX_DAILY_QUOTA)


def _require_admin(user: AuthenticatedUser, request: Request, action: str) -> None:
    """Administrator check on the server for every admin request; refusals are audited."""
    if is_admin(user.user_id):
        return
    log_access_event("authorization", action=action, user_id=user.user_id, user_group=user.group,
                     result="denied", reason_code="not_administrator", request_id=request.state.request_id)
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ADMIN_DENIED_DETAIL)


def _quota_view() -> dict:
    users = known_user_ids()
    counts = quota.usage_today(users)
    usage = []
    for user_id in users:
        profile = user_profile(user_id) or {}
        usage.append({"user_id": user_id, "name": profile.get("name"), "role": profile.get("role"),
                      "used_today": counts[user_id]})
    limit, setting = quota.current_limit()
    return {
        "daily_limit": limit,
        "setting_status": setting,              # ok | stale | memory | deployment | unavailable
        "source": "deployment" if setting == "deployment" else "administrator",
        "deployment_limit": quota.deployment_limit(),
        "storage": quota_settings.storage(),
        "max_limit": quota.MAX_DAILY_QUOTA,
        "scope": "per user, per UTC day",
        "usage": usage,
    }


@app.get("/admin/quota")
def admin_quota(request: Request, user: AuthenticatedUser = Depends(authenticated_user)):
    """The limit in force and today's usage per evaluator account (administrators only)."""
    _require_admin(user, request, "admin:quota:read")
    return _quota_view()


@app.put("/admin/quota")
def admin_update_quota(update: QuotaUpdate, request: Request,
                       user: AuthenticatedUser = Depends(authenticated_user)):
    """Change the daily limit (administrators only). Every attempt is audited with the old and new value."""
    _require_admin(user, request, "admin:quota:update")
    old_value = quota.daily_limit()
    try:
        quota_settings.set_limit(update.daily_limit)
    except quota_settings.SettingsUnavailable:
        log_access_event("configuration", action="admin:quota:update", user_id=user.user_id,
                         user_group=user.group, resource_id="daily_recommendation_quota", result="error",
                         reason_code="settings_store_unavailable", old_value=old_value,
                         new_value=update.daily_limit, request_id=request.state.request_id)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=SETTINGS_UNAVAILABLE_DETAIL)
    log_access_event("configuration", action="admin:quota:update", user_id=user.user_id,
                     user_group=user.group, resource_id="daily_recommendation_quota", result="success",
                     reason_code="quota_changed", old_value=old_value, new_value=update.daily_limit,
                     request_id=request.state.request_id)
    return _quota_view()


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse(url="/console/")


if CONSOLE_DIR.is_dir():
    app.mount("/console", StaticFiles(directory=CONSOLE_DIR, html=True), name="console")

