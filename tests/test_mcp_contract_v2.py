"""Step 5.3E: MCP data minimisation (G-01) and contract-version compatibility (G-03).

- The real tool functions (JWT + RBAC + audit) return contract fields only.
- The client fails closed on any response that is not contract v2.
- End to end through the API and the real stdio MCP server, authorized
  processing still works and unauthorized users still get nothing.
Agents and RAG are mocked; no OpenAI calls.
"""

import asyncio
import json
import re
from unittest.mock import patch

import pymupdf
import pytest

import mcp_server.server as server
from mcp_client import client as mcp_client
from mcp_client.client import MCPContractError, check_contract
from services.access_audit import CONTRACT_VERSION
from test_mcp_server_auth import call, mcp_env  # noqa: F401  (fixture re-export)

CLAIM_ID = "CLM-2024-1800"     # alice's claim; DA-1 eligible
DATA = json.loads(server.DATA_FILE.read_text(encoding="utf-8"))
RAW_CLAIM = next(c for c in DATA["claims"] if c["claim_id"] == CLAIM_ID)
RAW_POLICY = next(p for p in DATA["policies"] if p["policy_id"] == RAW_CLAIM["policy_id"])
CONTRACT_CLAIM_FIELDS = {  # SoW data shapes §1 (19 fields) minus assigned_adjuster (withheld)
    "claim_id", "policy_id", "vehicle_vin", "vehicle_year", "vehicle_make", "vehicle_model", "vehicle_acv_usd",
    "incident_date", "incident_type", "incident_description", "damage_description", "repair_estimate_usd",
    "injuries_reported", "police_report_filed", "prior_claims_12mo", "fraud_risk_score", "claim_status",
    "created_at"}
SENSITIVE_VALUES = [RAW_CLAIM["holder"], RAW_POLICY["holder_first"], RAW_POLICY["holder_last"]]
BODY = "DOCUMENT-BODY-MARKER"


def allowed_user(claim):
    return next(u for u, e in claim["access"].items() if e["allowed"])


def denied_user(claim):
    return next(u for u, e in claim["access"].items() if not e["allowed"])


# --- G-01: the tools return contract fields only ----------------------------------

def test_claim_and_policy_responses_hold_contract_fields_only(mcp_env):  # noqa: F811
    token = mcp_env["token"](allowed_user(RAW_CLAIM))
    claim = call("get_claim", CLAIM_ID, token)
    policy = call("get_policy", CLAIM_ID, token)

    assert set(claim) == CONTRACT_CLAIM_FIELDS
    assert set(policy) == set(server.POLICY_FIELDS)
    for value in (claim, policy):
        text = json.dumps(value)
        for sensitive in SENSITIVE_VALUES:
            assert sensitive not in text
        for user, entry in RAW_CLAIM["access"].items():
            assert entry["reason"] not in text  # access reasons name other users
    # Business facts are intact.
    assert claim["incident_date"] == RAW_CLAIM["incident_date"]
    assert policy["policy_end"] == RAW_POLICY["policy_end"]


def test_document_inventory_has_no_uploader_and_text_is_redacted(mcp_env, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "DOCUMENT_ROOT", tmp_path)
    folder = tmp_path / CLAIM_ID
    folder.mkdir()
    fnol = next(d for d in RAW_CLAIM["documents"] if d["document_type"] == "FNOL_FORM")
    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), f"Insured: {RAW_CLAIM['holder']}. Signed {RAW_POLICY['holder_last']}.")
    pdf.save(folder / f"{fnol['document_id']}_FNOL_FORM.pdf")
    pdf.close()

    envelope = call("get_documents", CLAIM_ID, mcp_env["token"](allowed_user(RAW_CLAIM)))
    assert envelope["contract_version"] == CONTRACT_VERSION
    assert [d["document_id"] for d in envelope["documents"]] == [d["document_id"] for d in RAW_CLAIM["documents"]]
    assert all("uploaded_by" not in d for d in envelope["documents"])
    text = next(d["content"] for d in envelope["documents"] if d["document_id"] == fnol["document_id"])
    assert "[POLICYHOLDER]" in text
    for sensitive in SENSITIVE_VALUES:
        assert sensitive not in json.dumps(envelope)


@pytest.mark.parametrize("tool", ["get_claim", "get_policy", "get_documents"])
def test_unauthorized_users_still_get_no_data(mcp_env, tool):  # noqa: F811
    result = call(tool, CLAIM_ID, mcp_env["token"](denied_user(RAW_CLAIM)))
    assert set(result) == {"error"} and result["error"]["code"] == "FORBIDDEN"
    assert mcp_env["records"]()[-1]["result"] == "denied"


# --- G-03: fail-closed contract check -----------------------------------------------

def v2_response(**doc_overrides):
    doc = {"document_id": "DOC-00001", "claim_id": CLAIM_ID, "document_type": "FNOL_FORM",
           "description": "FNOL", "upload_date": "2024-02-14", "page_count": "2", "ocr_status": "Completed",
           "ocr_text_available": True, "content": BODY}
    doc.update(doc_overrides)
    claim = {k: RAW_CLAIM[k] for k in CONTRACT_CLAIM_FIELDS}
    policy = {k: RAW_POLICY[k] for k in server.POLICY_FIELDS}
    return claim, policy, {"contract_version": CONTRACT_VERSION, "claim_id": CLAIM_ID, "documents": [doc],
                           "count": 1}


def test_compatible_v2_response_is_accepted():
    claim, policy, documents = v2_response()
    data = check_contract(claim, policy, documents)
    assert data["contract_version"] == CONTRACT_VERSION
    assert data["documents"] == documents["documents"]
    pending = v2_response(ocr_status="Pending", ocr_text_available=False, content=None)
    assert check_contract(*pending)["documents"][0]["content"] is None


def mutate(kind):
    claim, policy, documents = v2_response()
    if kind == "v1-list-shape":          # what the deployed (old) server returns
        documents = {"result": [{"document_id": "DOC-00001_FNOL_FORM", "content": BODY}]}
    elif kind == "missing-version":
        documents.pop("contract_version")
    elif kind == "version-1.0":
        documents["contract_version"] = "claimsense-mcp-1.0"
    elif kind == "future-major":
        documents["contract_version"] = "claimsense-mcp-3.0"
    elif kind == "file-name-id":
        documents["documents"][0]["document_id"] = "DOC-00001_FNOL_FORM"
    elif kind == "pending-text-returned":
        documents["documents"][0].update(ocr_status="Pending")
    elif kind == "no-ocr-status":
        documents["documents"][0].pop("ocr_status")
    elif kind == "flag-mismatch":
        documents["documents"][0]["ocr_text_available"] = False
    elif kind == "count-mismatch":
        documents["count"] = 2
    elif kind == "claim-holder":
        claim["holder"] = RAW_CLAIM["holder"]
    elif kind == "claim-access":
        claim["access"] = RAW_CLAIM["access"]
    elif kind == "policy-holder":
        policy["holder_first"] = RAW_POLICY["holder_first"]
    elif kind == "uploader":
        documents["documents"][0]["uploaded_by"] = "alice"
    return claim, policy, documents


INCOMPATIBLE = ["v1-list-shape", "missing-version", "version-1.0", "future-major", "file-name-id",
                "pending-text-returned", "no-ocr-status", "flag-mismatch", "count-mismatch", "claim-holder",
                "claim-access", "policy-holder", "uploader"]


@pytest.mark.parametrize("kind", INCOMPATIBLE)
def test_incompatible_responses_fail_closed_without_echoing_data(kind):
    with pytest.raises(MCPContractError) as raised:
        check_contract(*mutate(kind))
    message = str(raised.value)
    for sensitive in SENSITIVE_VALUES + [BODY]:
        assert sensitive not in message


@pytest.mark.parametrize("kind", ["v1-list-shape", "pending-text-returned"])
def test_workflow_stops_before_rules_or_agents_on_an_incompatible_server(kind, tmp_path, monkeypatch):
    from claimsense_agents import run_claim_workflow as wf
    claim, policy, documents = mutate(kind)

    async def outdated_server(_claim_id):
        return {"claim": claim, "policy": policy, "documents": documents}

    monkeypatch.setattr("services.audit_logger.AUDIT_FILE", tmp_path / "claim_audit.jsonl")
    with (
        patch.object(mcp_client, "_get_claim_data", outdated_server),
        patch.object(wf, "get_claim_data", mcp_client.get_claim_data),
        patch.object(wf.Runner, "run_sync") as runner,
        patch.object(wf, "search_policy") as search,
        patch.object(wf, "evaluate") as rules,
    ):
        with pytest.raises(MCPContractError):
            wf.run_claim_workflow(CLAIM_ID)
    runner.assert_not_called()
    search.assert_not_called()
    rules.assert_not_called()
    assert not (tmp_path / "claim_audit.jsonl").exists()  # no recommendation was produced


def test_api_returns_a_generic_error_for_an_incompatible_server(client, login, audit_records):
    with patch("api.main.run_claim_workflow", side_effect=MCPContractError("Unsupported MCP contract version")):
        response = client.post(f"/claims/{CLAIM_ID}/recommendation", headers=login("alice"))
    assert response.status_code == 500
    assert "contract" not in response.text.lower()
    record = next(r for r in audit_records() if r["event"] == "workflow")
    assert (record["result"], record["reason_code"], record["reason"]) == ("error", "workflow_exception",
                                                                          "MCPContractError")


# --- End to end with the real stdio MCP server --------------------------------------

def test_authorized_processing_still_works_end_to_end(client, login, audit_records):
    with patch("claimsense_agents.run_claim_workflow.Runner.run_sync", side_effect=RuntimeError("model off")), \
         patch("claimsense_agents.run_claim_workflow.search_policy", return_value=[]):
        response = client.post(f"/claims/{CLAIM_ID}/recommendation", headers=login("alice"))
    assert response.status_code == 200, response.text
    result = response.json()

    # The rules ran on the minimised records plus the inventory from get_documents.
    assert result["business_rules"]["eligible_for_approval"] is True
    assert result["business_rules"]["figures"]["net_payable_usd"] == "2700.00"
    assert result["decision"] == "flag_review"  # no validated AI analysis (model off or no text in CI)
    assert result["engine"] == "rules"
    text = json.dumps(result)
    for sensitive in SENSITIVE_VALUES:
        assert sensitive not in text
    assert [r["contract_version"] for r in audit_records() if r["event"] == "mcp_call"] == [CONTRACT_VERSION] * 3


def test_unauthorized_user_still_gets_403_end_to_end(client, login, audit_records):
    with patch("claimsense_agents.run_claim_workflow.Runner.run_sync") as runner:
        response = client.post(f"/claims/{CLAIM_ID}/recommendation", headers=login(denied_user(RAW_CLAIM)))
    assert response.status_code == 403
    runner.assert_not_called()
    assert not [r for r in audit_records() if r["event"] == "mcp_call"]  # stopped before MCP


def test_v2_documents_round_trip_through_the_real_client(mcp_env, monkeypatch):  # noqa: F811
    """The real client talks to the real stdio server and accepts its responses."""
    from services.request_context import request_context
    token = mcp_env["token"](allowed_user(RAW_CLAIM))
    with request_context(None, "req-contract", access_token=token):
        data = asyncio.run(mcp_client.get_claim_data(CLAIM_ID))
    assert data["contract_version"] == CONTRACT_VERSION
    assert all(re.fullmatch(r"DOC-\d{5}", d["document_id"]) for d in data["documents"])
    assert "holder" not in data["claim"] and "holder_first" not in data["policy"]
