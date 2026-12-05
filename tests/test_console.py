"""Step 5.9: evaluator console and its read-only endpoints (offline, no OpenAI).

The API endpoints run against the REAL stdio MCP server (JWT forwarded,
verified again, RBAC and one audit record per MCP call). Recommendations are
mocked where they appear (quota tests); no model is called.
"""

import asyncio
import base64
import re
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from mcp_client import client as mcp_client
from mcp_server import server
from mcp_server.access import REQUEST_ID_META_KEY, TOKEN_META_KEY
from services import quota
from services.access_audit import CONTRACT_VERSION
from services.auth import create_access_token, get_user
from services.rbac import accessible_claim_ids, check_claim_access

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "app" / "console"
ALICE_CLAIM, ALICE_DOC, ALICE_PENDING_CLAIM, ALICE_PENDING_DOC = "CLM-2024-1800", "DOC-00001", "CLM-2024-2092", "DOC-00018"
DAVID_CLAIM = "CLM-2024-2019"
OTHER_CLAIM_DOC = "DOC-00017"             # belongs to CLM-2024-2092, not CLM-2024-1800
GENERIC_403 = "Access to this claim is denied."


@pytest.fixture(autouse=True)
def _fresh_quota(monkeypatch):
    quota.reset()
    monkeypatch.delenv(quota.QUOTA_ENV, raising=False)
    monkeypatch.delenv("CLAIMSENSE_DOCUMENT_VIEWERS", raising=False)
    yield
    quota.reset()


def mcp_records(audit_records):
    return [r for r in audit_records() if r["event"] == "mcp_call"]


# --- Profile and claim list ------------------------------------------------------

@pytest.mark.parametrize("user, role", [("alice", "Adjuster"), ("bob", "Senior Adjuster"),
                                        ("carol", "Fraud Investigator (SIU)"), ("david", "Adjuster"),
                                        ("eve", "Total Loss Appraiser")])
def test_me_shows_the_users_own_name_and_role(client, login, user, role):
    response = client.get("/me", headers=login(user))
    assert response.status_code == 200
    body = response.json()
    assert body["user_id"] == user and body["role"] == role and body["name"]
    assert body["can_view_documents"] is True
    # Step 11.5: no administrators configured -> nobody sees usage (the quota is still enforced).
    assert body["is_admin"] is False
    assert "recommendations_today" not in body and "daily_recommendation_limit" not in body
    assert response.headers["Cache-Control"] == "no-store"


@pytest.mark.parametrize("user", ["alice", "bob", "carol", "david", "eve"])
def test_claim_list_is_exactly_the_rbac_decision(client, login, audit_records, user):
    response = client.get("/claims", headers=login(user))
    assert response.status_code == 200
    ids = [c["claim_id"] for c in response.json()["claims"]]
    assert ids == accessible_claim_ids(user) and ids
    for claim_id in ids:
        assert check_claim_access(user, claim_id).allowed
    assert [r["action"] for r in audit_records() if r["event"] == "authorization"] == ["claims:list"]


@pytest.mark.parametrize("path", ["/me", "/claims", f"/claims/{ALICE_CLAIM}", "/policy-clauses",
                                  f"/claims/{ALICE_CLAIM}/documents/{ALICE_DOC}/pdf"])
def test_every_console_endpoint_requires_a_valid_token(client, path):
    assert client.get(path).status_code == 401
    assert client.get(path, headers={"Authorization": "Bearer not-a-jwt"}).status_code == 401


# --- Claim details through MCP ---------------------------------------------------

def test_claim_details_come_from_mcp_without_ocr_text(client, login, audit_records):
    response = client.get(f"/claims/{ALICE_CLAIM}", headers=login("alice"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["claim"]["claim_id"] == ALICE_CLAIM and body["policy"]["policy_id"]
    assert body["contract_version"] == CONTRACT_VERSION == "claimsense-mcp-2.1"
    assert body["documents"] and all("content" not in d for d in body["documents"])
    assert {"holder", "access", "assigned_adjuster"}.isdisjoint(body["claim"])
    assert {"holder_first", "holder_last"}.isdisjoint(body["policy"])
    assert [(r["tool"], r["user_id"], r["result"]) for r in mcp_records(audit_records)] == [
        ("get_claim", "alice", "allowed"), ("get_policy", "alice", "allowed"), ("get_documents", "alice", "allowed")]


def test_claim_details_of_another_users_claim_are_refused_before_mcp(client, login, audit_records):
    response = client.get(f"/claims/{DAVID_CLAIM}", headers=login("alice"))
    assert response.status_code == 403 and response.json() == {"detail": GENERIC_403}
    assert "david" not in response.text
    assert mcp_records(audit_records) == []
    denied = [r for r in audit_records() if r["event"] == "authorization"]
    assert [(r["action"], r["result"]) for r in denied] == [("claims:read", "denied")]


# --- PDF viewing ---------------------------------------------------------------------

def pdf_url(claim_id, doc_id):
    return f"/claims/{claim_id}/documents/{doc_id}/pdf"


def test_authorized_evaluator_gets_the_original_pdf(client, login, audit_records):
    response = client.get(pdf_url(ALICE_CLAIM, ALICE_DOC), headers=login("alice"))
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF-")
    assert response.headers["Content-Disposition"] == f'inline; filename="{ALICE_DOC}.pdf"'
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    [record] = mcp_records(audit_records)
    assert (record["tool"], record["user_id"], record["resource_id"], record["result"]) == (
        "get_document_pdf", "alice", f"{ALICE_CLAIM}/{ALICE_DOC}", "allowed")


def test_pending_unknown_and_foreign_documents_are_never_served(client, login):
    alice = login("alice")
    assert client.get(pdf_url(ALICE_PENDING_CLAIM, ALICE_PENDING_DOC), headers=alice).status_code == 409
    assert client.get(pdf_url(ALICE_CLAIM, "DOC-99999"), headers=alice).status_code == 404
    assert client.get(pdf_url(ALICE_CLAIM, OTHER_CLAIM_DOC), headers=alice).status_code == 404   # inventory only
    assert client.get(pdf_url(ALICE_CLAIM, "..%2Fsecrets"), headers=alice).status_code == 404


def test_pdf_of_an_unauthorized_claim_is_refused_before_mcp(client, login, audit_records):
    response = client.get(pdf_url(DAVID_CLAIM, "DOC-00007"), headers=login("alice"))
    assert response.status_code == 403 and response.json() == {"detail": GENERIC_403}
    assert mcp_records(audit_records) == []


def test_accounts_outside_the_viewer_list_cannot_open_pdfs(client, login, audit_records, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_DOCUMENT_VIEWERS", "bob")
    alice = login("alice")
    response = client.get(pdf_url(ALICE_CLAIM, ALICE_DOC), headers=alice)
    assert response.status_code == 403
    assert response.json() == {"detail": "Document viewing is not enabled for this account."}
    assert client.get("/me", headers=alice).json()["can_view_documents"] is False
    assert client.get(f"/claims/{ALICE_CLAIM}", headers=alice).json()["can_view_documents"] is False
    assert mcp_records(audit_records)[-3:] and all(r["tool"] != "get_document_pdf" for r in mcp_records(audit_records))
    assert any(r["reason_code"] == "document_viewing_not_enabled" for r in audit_records())


# --- MCP tool directly: independent authentication and RBAC ---------------------------

def mcp_ctx(token=None):
    meta = {k: v for k, v in {TOKEN_META_KEY: token, REQUEST_ID_META_KEY: "req-test"}.items() if v}
    return SimpleNamespace(request_context=SimpleNamespace(meta=meta or None))


def test_mcp_pdf_tool_verifies_the_jwt_and_rbac_itself(api_env):
    assert server.get_document_pdf(ALICE_CLAIM, ALICE_DOC, mcp_ctx())["error"]["code"] == "UNAUTHENTICATED"
    assert server.get_document_pdf(ALICE_CLAIM, ALICE_DOC, mcp_ctx("forged.jwt.value"))["error"]["code"] == "UNAUTHENTICATED"
    alice = create_access_token(get_user("alice"))
    assert server.get_document_pdf(DAVID_CLAIM, "DOC-00007", mcp_ctx(alice))["error"]["code"] == "FORBIDDEN"
    ok = server.get_document_pdf(ALICE_CLAIM, ALICE_DOC, mcp_ctx(alice))
    assert ok["available"] is True and ok["contract_version"] == CONTRACT_VERSION
    assert base64.b64decode(ok["content_base64"]).startswith(b"%PDF-")


# --- Client contract checks (fail closed) ---------------------------------------------

@pytest.mark.parametrize("payload, problem", [
    ({"contract_version": "claimsense-mcp-1.0", "claim_id": ALICE_CLAIM, "document_id": ALICE_DOC}, "version"),
    ({"contract_version": CONTRACT_VERSION, "claim_id": "CLM-OTHER", "document_id": ALICE_DOC}, "match"),
    ({"contract_version": CONTRACT_VERSION, "claim_id": ALICE_CLAIM, "document_id": ALICE_DOC, "available": True,
      "size_bytes": 5, "content_base64": base64.b64encode(b"hello").decode()}, "malformed"),
])
def test_client_refuses_mismatched_pdf_responses(payload, problem, monkeypatch):
    @asynccontextmanager
    async def fake_session():
        yield object()

    async def fake_call(session, tool, arguments):
        return payload

    monkeypatch.setattr(mcp_client, "open_session", fake_session)
    monkeypatch.setattr(mcp_client, "call_tool_checked", fake_call)
    with pytest.raises(mcp_client.MCPContractError):
        asyncio.run(mcp_client.get_document_pdf(ALICE_CLAIM, ALICE_DOC))


# --- Quota -----------------------------------------------------------------------------

def test_daily_quota_returns_429_before_the_workflow(client, login, audit_records, monkeypatch):
    monkeypatch.setenv(quota.QUOTA_ENV, "1")
    alice = login("alice")
    with patch("api.main.run_claim_workflow", return_value={"claim_id": ALICE_CLAIM}) as workflow:
        assert client.post(f"/claims/{DAVID_CLAIM}/recommendation", headers=alice).status_code == 403  # not counted
        assert client.post(f"/claims/{ALICE_CLAIM}/recommendation", headers=alice).status_code == 200
        second = client.post(f"/claims/{ALICE_CLAIM}/recommendation", headers=alice)
        assert workflow.call_count == 1
    assert second.status_code == 429
    assert second.json() == {"detail": "Daily recommendation limit reached (1 per day). Try again tomorrow."}
    assert any(r["reason_code"] == "daily_quota_exceeded" and r["user_id"] == "alice" for r in audit_records())
    bob = login("bob")                                                  # per user
    with patch("api.main.run_claim_workflow", return_value={"claim_id": ALICE_CLAIM}):
        assert client.post(f"/claims/{ALICE_CLAIM}/recommendation", headers=bob).status_code == 200


@pytest.mark.parametrize("raw, expected", [(None, 100), ("", 100), ("3", 3), ("-1", 0), ("lots", 0)])
def test_quota_configuration_fails_closed(raw, expected, monkeypatch):
    if raw is None:
        monkeypatch.delenv(quota.QUOTA_ENV, raising=False)
    else:
        monkeypatch.setenv(quota.QUOTA_ENV, raw)
    assert quota.daily_limit() == expected


# --- Static console ----------------------------------------------------------------------

def test_console_is_served_with_a_strict_content_security_policy(client):
    root = client.get("/", follow_redirects=False)
    assert root.status_code in (302, 307) and root.headers["location"] == "/console/"
    page = client.get("/console/")
    assert page.status_code == 200 and "AI Claim Advisor" in page.text
    csp = page.headers["Content-Security-Policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "object-src 'none'" in csp
    assert page.headers["X-Frame-Options"] == "DENY"
    for asset in ("app.js", "styles.css"):
        assert client.get(f"/console/{asset}").status_code == 200


def test_console_files_hold_no_secrets_inline_code_or_html_injection():
    html = (CONSOLE / "index.html").read_text(encoding="utf-8")
    script = (CONSOLE / "app.js").read_text(encoding="utf-8")
    everything = html + script + (CONSOLE / "styles.css").read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)         # no inline script (CSP)
    assert " style=" not in html and " on" + "click=" not in html          # no inline style / handlers
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script and "eval(" not in script
    assert "localStorage" not in script and "sessionStorage" not in script and "document.cookie" not in script
    assert not re.search(r"sk-[A-Za-z0-9_-]{16,}|eyJ[A-Za-z0-9_-]{10,}\.|AKIA[A-Z0-9]{16}", everything)
    assert not re.search(r"(?i)password\s*[:=]\s*['\"][^'\"]+['\"]", everything)


def test_policy_clause_titles_are_available_to_signed_in_users(client, login):
    clauses = client.get("/policy-clauses", headers=login("bob")).json()["clauses"]
    assert len(clauses) == 12 and all(re.fullmatch(r"CLS-[A-Z]+-\d{3}", k) for k in clauses)


def test_console_branding_layout_and_loading_state():
    """AI Claim Advisor branding; the recommendation sits directly under the claim header,
    before the evidence, claim/policy details and documents; honest loading state."""
    html = (CONSOLE / "index.html").read_text(encoding="utf-8")
    script = (CONSOLE / "app.js").read_text(encoding="utf-8")
    assert "<title>AI Claim Advisor · Intelligent Insurance Claims Recommendation System</title>" in html
    assert html.count(">ACA<") == 2 and "Intelligent Insurance Claims Recommendation System" in html
    order = ["admin-panel", "claim-loading", "claim-error", "claim-title", "recommend", "rec-placeholder", "rec-loading", "decision-card", "confirmation",
             "figures", "fraud", "reason", "citations", "concerns", "claim-details", "policy-details", "documents"]
    positions = [html.index(f'id="{element}"') for element in order]
    assert positions == sorted(positions)
    assert "Analyzing claim documents, policy coverage and fraud indicators..." in html
    assert 'id="rec-elapsed"' in html and "%" not in html.split('id="rec-loading"')[1].split("</div>")[0]
    assert "Current status in the claims system (CMS)" in html and "AI-generated draft recommendation" in html
    assert "if (state.busy) return;" in script and "button.disabled = true;" in script


# --- Executed frontend behaviour (Node DOM harness; real app.js + real index.html) ------

import hashlib
import json as _json
import shutil
import subprocess

HARNESS = ROOT / "tests" / "support" / "console_dom_harness.js"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is required to execute the console script")


def run_console(script_path: Path) -> dict:
    result = subprocess.run(["node", str(HARNESS), str(CONSOLE / "index.html"), str(script_path)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return _json.loads(result.stdout)


@needs_node
def test_claim_selection_recommendation_and_pdf_work_in_the_executed_console():
    out = run_console(CONSOLE / "app.js")
    assert out["errors"] == []
    c = out["checks"]
    assert c["signed_in"] and c["user_shown"] == "Alice Tran (alice)"
    # Claim selection renders the claim (the regression reported after 5c8a26b).
    assert c["claim_view_visible"] and c["empty_state_hidden"]
    assert c["claim_title"] == "CLM-2024-1800" and c["cms_status"] == "Open"
    assert c["claim_details_rows"] == 9 and c["policy_rows"] == 8
    assert c["placeholder_visible_before"] and c["decision_hidden_before"]
    # Loading state in the recommendation area; one request only; card afterwards.
    assert c["loading_visible"] and c["button_disabled"] and c["placeholder_hidden_during"]
    assert c["recommendation_requests"] == 1
    assert c["loading_hidden_after"] and c["decision_visible"] and c["button_enabled_after"]
    assert c["decision_text"] == "Approve" and c["net_payable"] == "$2,700.00"
    assert "licensed adjuster" in c["confirmation"]
    # PDF viewer and an honest 403.
    assert c["pdf_modal_visible"] and c["pdf_src"].startswith("blob:") and c["pdf_modal_closed"]
    assert c["forbidden_message"].startswith("Access denied")
    assert out["calls"][:5] == ["POST /token", "GET /me", "GET /claims", "GET /policy-clauses", "GET /claims/CLM-2024-1800"]


@needs_node
def test_claim_loading_indicator_handles_success_stale_failure_and_timeout():
    """Step 11.5: "Loading claim..." appears at once; only the latest selection updates the page."""
    out = run_console(CONSOLE / "app.js")
    assert out["errors"] == []
    c = out["checks"]
    assert c["loading_shown_immediately"]
    html = (CONSOLE / "index.html").read_text(encoding="utf-8")
    loading = html.split('id="claim-loading"')[1].split("</div>")[0]
    assert "<strong>Loading claim...</strong>" in loading and 'role="status"' in html.split('id="claim-loading"')[1][:60]
    assert c["newer_claim_shown"] and c["stale_response_ignored"]
    assert c["failure_message"] == "Claim data is temporarily unavailable. Please try again." and c["failure_loading_hidden"]
    assert c["timeout_loading_visible"] and c["timeout_loading_hidden"]
    assert c["timeout_message"] == "Loading took too long. Please try again."


@needs_node
def test_usage_is_hidden_from_regular_users_and_the_administrator_can_change_the_limit():
    out = run_console(CONSOLE / "app.js")
    assert out["errors"] == []
    c = out["checks"]
    assert c["alice_quota_hidden"] and c["alice_admin_hidden"]
    assert c["bob_admin_button"] and c["bob_quota_line"] == "Recommendations used today: 2 of 100."
    assert c["admin_panel_visible"] and c["admin_usage_rows"] == 5
    assert "Current limit: 100" in c["admin_summary"] and "saved persistently" in c["admin_summary"]
    assert "0 disables new recommendations" in c["admin_summary"]
    assert c["admin_invalid_errors"] == ["Enter a whole number from 0 to 100."] * 5
    assert c["admin_puts_after_invalid"] == 0                     # invalid input never reaches the server
    assert [_json.loads(b) for b in c["admin_put_bodies"]] == [{"daily_limit": 50}]
    assert c["admin_ok"] == "Saved. The limit is now 50 per user per day." and c["admin_error_after_save"]


@needs_node
def test_the_harness_catches_a_script_that_no_longer_matches_the_page(tmp_path):
    """The reported failure: a script looking up an element the page no longer has."""
    broken = (CONSOLE / "app.js").read_text(encoding="utf-8").replace(
        'show($("rec-details"), false);\n  setError($("rec-error"), "");',
        'show($("rec-view"), false);\n  setError($("rec-error"), "");', 1)
    assert 'rec-view' in broken
    path = tmp_path / "app.js"
    path.write_text(broken, encoding="utf-8")
    out = run_console(path)
    assert out["errors"] and not out["checks"]["claim_view_visible"]


def test_every_element_the_script_uses_exists_in_the_page():
    html = (CONSOLE / "index.html").read_text(encoding="utf-8")
    ids = set(re.findall(r'\bid="([^"]+)"', html))
    used = set(re.findall(r'\$\("([a-z0-9-]+)"\)', (CONSOLE / "app.js").read_text(encoding="utf-8")))
    assert used and used <= ids, sorted(used - ids)


def test_asset_urls_carry_the_current_content_hash():
    """A browser can never pair the page with a cached, outdated script or stylesheet."""
    html = (CONSOLE / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "styles.css"):
        digest = hashlib.sha256((CONSOLE / name).read_bytes()).hexdigest()[:12]
        assert f'{name}?v={digest}"' in html, f"update the ?v= hash of {name} in index.html"


def test_console_is_always_revalidated_and_api_responses_are_never_stored(client, login):
    """Console HTML and assets: no-cache (revalidate; ETag keeps it cheap). Sensitive API: no-store."""
    page = client.get("/console/")
    asset_urls = re.findall(r'(?:src|href)="((?:app\.js|styles\.css)\?v=[0-9a-f]+)"', page.text)
    assert len(asset_urls) == 2
    for response in [page, *(client.get(f"/console/{url}") for url in asset_urls)]:
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-cache"
        assert response.headers["ETag"]
        # Existing security headers are preserved.
        assert "script-src 'self'" in response.headers["Content-Security-Policy"]
        assert response.headers["X-Frame-Options"] == "DENY"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Referrer-Policy"] == "no-referrer"
    revalidated = client.get("/console/", headers={"If-None-Match": page.headers["ETag"]})
    assert revalidated.status_code == 304
    alice = login("alice")
    for path in ("/me", "/claims", f"/claims/{ALICE_CLAIM}", f"/claims/{ALICE_CLAIM}/documents/{ALICE_DOC}/pdf"):
        assert client.get(path, headers=alice).headers["Cache-Control"] == "no-store", path


def test_application_enforces_the_default_quota_before_any_model_call(client, login, audit_records):
    """The default (Step 11.5: 100 per user per UTC day) still applies outside evaluations."""
    assert quota.QUOTA_ENV not in __import__("os").environ
    alice = login("alice")
    with patch("api.main.run_claim_workflow", return_value={"claim_id": ALICE_CLAIM}) as workflow:
        statuses = [client.post(f"/claims/{ALICE_CLAIM}/recommendation", headers=alice).status_code
                    for _ in range(quota.DEFAULT_DAILY_QUOTA + 1)]
    assert quota.DEFAULT_DAILY_QUOTA == 100
    assert statuses == [200] * 100 + [429]
    assert workflow.call_count == 100                               # the 101st never reached MCP, RAG or agents
    assert sum(r["reason_code"] == "daily_quota_exceeded" for r in audit_records()) == 1
