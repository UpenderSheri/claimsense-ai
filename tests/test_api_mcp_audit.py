"""Milestone 4: JWT forwarding and MCP auditing (SoW AC-6), end to end.

FastAPI -> request_context -> run_claim_workflow (unchanged) -> asyncio.run
-> MCP client -> request metadata -> real stdio MCP server, which verifies the
caller's own JWT, enforces claim RBAC, and writes the single audit record for
each call. Agents and RAG are mocked: no OpenAI calls.

CLM-2024-2019 is a Liability Only policy: since Step 5.3B the business rules
deny it deterministically (DEC-009 gate 2) and no agent or RAG call is made,
whether or not documents are available locally.
"""

import dataclasses
import logging
from unittest.mock import MagicMock, patch

from services.access_audit import CONTRACT_VERSION

AC5_URL = "/claims/CLM-2024-2019/recommendation"
EXPECTED_TOOLS = ["get_claim", "get_policy", "get_documents"]


def mocked_agents_and_rag():
    extracted = MagicMock()
    extracted.incident_date = None
    runner = patch("claimsense_agents.run_claim_workflow.Runner.run_sync")
    search = patch("claimsense_agents.run_claim_workflow.search_policy")
    return runner, search, extracted


def token_of(headers):
    return headers["Authorization"].split()[1]


def test_ac6_forwarded_jwt_every_mcp_call_logged_once_by_server(client, login, audit_records):
    bob = login("bob")
    runner_patch, search_patch, extracted = mocked_agents_and_rag()

    with runner_patch as runner, search_patch as search:
        runner.return_value.final_output = extracted
        response = client.post(AC5_URL, headers=bob)

    assert response.status_code == 200, response.text
    assert response.json()["recommendation"] == "COVERAGE_ISSUE"
    assert response.json()["decision"] == "deny"
    assert response.json()["decision_source"] == "DETERMINISTIC_FALLBACK"
    runner.assert_not_called()
    search.assert_not_called()

    request_id = response.headers["X-Request-ID"]
    mcp_records = [r for r in audit_records() if r["event"] == "mcp_call"]

    # Exactly one record per MCP call (written by the server, none by the client).
    assert [r["tool"] for r in mcp_records] == EXPECTED_TOOLS
    for record in mcp_records:
        # user_id comes from the JWT the API forwarded and the MCP server verified.
        assert record["user_id"] == "bob"
        assert record["user_group"] == "senior-adjuster"
        assert record["action"] == record["tool"]
        assert record["resource_id"] == "CLM-2024-2019"
        assert record["request_id"] == request_id  # forwarded in MCP request metadata
        assert record["result"] == "allowed"
        assert record["contract_version"] == CONTRACT_VERSION


def test_ac5_alice_denied_makes_no_mcp_calls(client, login, audit_records):
    runner_patch, search_patch, _ = mocked_agents_and_rag()

    with runner_patch as runner, search_patch as search, patch(
        "claimsense_agents.run_claim_workflow.get_claim_data"
    ) as get_claim_data:
        response = client.post(AC5_URL, headers=login("alice"))

    assert response.status_code == 403
    get_claim_data.assert_not_called()
    runner.assert_not_called()
    search.assert_not_called()
    assert [r for r in audit_records() if r["event"] == "mcp_call"] == []


def test_mcp_forbidden_maps_to_generic_403_when_api_check_is_bypassed(client, login, audit_records):
    """Defense in depth: even if the API's RBAC wrongly allows alice, the MCP
    server verifies her forwarded JWT and denies; no agent ever runs."""
    alice = login("alice")
    runner_patch, search_patch, _ = mocked_agents_and_rag()

    from api.main import check_claim_access as real_check

    def wrongly_allow(user_id, claim_id, permission):
        return dataclasses.replace(real_check(user_id, claim_id, permission), allowed=True)

    with runner_patch as runner, search_patch as search, patch(
        "api.main.check_claim_access", side_effect=wrongly_allow
    ):
        response = client.post(AC5_URL, headers=alice)

    assert response.status_code == 403
    assert response.json() == {"detail": "Access to this claim is denied."}
    runner.assert_not_called()
    search.assert_not_called()

    mcp_records = [r for r in audit_records() if r["event"] == "mcp_call"]
    assert [(r["tool"], r["user_id"], r["result"], r["reason_code"]) for r in mcp_records] == [
        ("get_claim", "alice", "denied", "denied_by_claim_rule")  # client stops at the first refusal
    ]
    [workflow] = [r for r in audit_records() if r["event"] == "workflow"]
    assert (workflow["result"], workflow["reason_code"]) == ("denied", "mcp_forbidden")


def test_mcp_unauthenticated_maps_to_generic_401(client, login, audit_records, monkeypatch):
    """If the MCP server cannot verify the forwarded JWT (here: it holds a
    different signing secret), the API returns 401 and no agent runs."""
    import mcp_client.client as mcp_client_module

    real_env = mcp_client_module.server_environment

    def mismatched_secret_env():
        env = real_env()
        env["CLAIMSENSE_JWT_SECRET"] = "a-different-secret-the-api-did-not-sign-with"
        return env

    monkeypatch.setattr(mcp_client_module, "server_environment", mismatched_secret_env)
    runner_patch, search_patch, _ = mocked_agents_and_rag()

    with runner_patch as runner, search_patch as search:
        response = client.post(AC5_URL, headers=login("bob"))

    assert response.status_code == 401
    assert response.json() == {"detail": "Could not validate credentials"}
    runner.assert_not_called()
    search.assert_not_called()

    [mcp_record] = [r for r in audit_records() if r["event"] == "mcp_call"]
    assert (mcp_record["result"], mcp_record["user_id"], mcp_record["reason_code"]) == (
        "denied", None, "invalid_signature")
    [workflow] = [r for r in audit_records() if r["event"] == "workflow"]
    assert (workflow["result"], workflow["reason_code"]) == ("denied", "mcp_unauthenticated")


def test_forwarded_jwt_never_appears_in_logs_responses_or_errors(client, api_env, login, audit_records):
    """Covers the allowed path, the API denial, and an MCP-side denial."""
    bob, alice = login("bob"), login("alice")
    request_lines = []

    class Capture(logging.Handler):
        def emit(self, record):
            request_lines.append(record.getMessage())

    request_logger = logging.getLogger("claimsense.request")
    handler = Capture()
    request_logger.addHandler(handler)
    runner_patch, search_patch, extracted = mocked_agents_and_rag()

    from api.main import check_claim_access as real_check

    try:
        with runner_patch as runner, search_patch:
            runner.return_value.final_output = extracted
            responses = [client.post(AC5_URL, headers=bob), client.post(AC5_URL, headers=alice)]
            with patch("api.main.check_claim_access", side_effect=lambda u, c, p: dataclasses.replace(
                    real_check(u, c, p), allowed=True)):
                responses.append(client.post(AC5_URL, headers=alice))
    finally:
        request_logger.removeHandler(handler)

    assert [r.status_code for r in responses] == [200, 403, 403]
    prompts = " ".join(str(call.args) for call in runner.call_args_list)
    places = {
        "audit_log": api_env["access_audit_path"].read_text(),
        "request_log": "\n".join(request_lines),
        "responses": " ".join(r.text + str(dict(r.headers)) for r in responses),
        "agent_prompts": prompts,
    }
    leaks = [(place, who) for place, text in places.items()
             for who, headers in (("bob", bob), ("alice", alice)) if token_of(headers) in text]
    assert leaks == [], "JWT found"
    assert all("eyJ" not in text for text in places.values())
