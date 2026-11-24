"""Step 9A-2: CLI and smoke-test paths require a real user's JWT.

- scripts/get_token.py: hidden password prompt -> JWT on stdout only.
- python -m claimsense_agents.run_claim_workflow: no token -> refuses;
  forged/unauthorized token -> MCP server refuses before any agent runs.
- python -m mcp_client.test_client (Docker CMD): authenticated MCP tools.

Subprocess runs never reach the agents (they stop at the MCP refusal or never
call agents), and OpenAI is pointed at a dead local address regardless.
Assertions compare labels/booleans, so failures never print a token.
"""

import getpass
import inspect
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import jwt
import pytest

from claimsense_agents.run_claim_workflow import cli_main
from scripts import get_token
from services.auth import JWT_ISSUER, create_access_token, get_user

PROJECT_ROOT = Path(__file__).resolve().parents[1]
AC5_CLAIM = "CLM-2024-2019"


def mint(user):
    return create_access_token(get_user(user))


def run_module(module, args, api_env, token=None, timeout=120):
    env = {k: v for k, v in os.environ.items() if k != "CLAIMSENSE_ACCESS_TOKEN"}
    env.update({
        "CLAIMSENSE_JWT_SECRET": api_env["jwt_secret"],
        "CLAIMSENSE_ACCESS_AUDIT_FILE": str(api_env["access_audit_path"]),
        "OPENAI_API_KEY": "test-key-not-real",
        "OPENAI_BASE_URL": "http://127.0.0.1:9",
    })
    if token:
        env["CLAIMSENSE_ACCESS_TOKEN"] = token
    return subprocess.run([sys.executable, "-m", module, *args], cwd=PROJECT_ROOT, env=env,
                          capture_output=True, text=True, timeout=timeout)


def mcp_records(audit_records):
    return [r for r in audit_records() if r["event"] == "mcp_call"]


# --- scripts/get_token.py --------------------------------------------------------

def test_get_token_uses_hidden_prompt_by_default():
    assert inspect.signature(get_token.main).parameters["password_prompt"].default is getpass.getpass


def test_get_token_prints_only_a_valid_token(api_env, audit_records, capsys):
    code = get_token.main(["alice"], password_prompt=lambda prompt: api_env["passwords"]["alice"])
    out = capsys.readouterr()

    assert code == 0
    token = out.out.strip()
    assert "\n" not in token
    claims = jwt.decode(token, api_env["jwt_secret"], algorithms=["HS256"], issuer=JWT_ISSUER)
    assert claims["sub"] == "alice"
    [record] = audit_records()
    assert (record["event"], record["action"], record["user_id"], record["result"]) == (
        "login", "cli:get_token", "alice", "allowed")
    assert (token in json.dumps(record)) is False


@pytest.mark.parametrize("username", ["alice", "mallory"])
def test_get_token_wrong_password_fails_without_printing_it(api_env, audit_records, capsys, username):
    wrong = "Wrong-Password-For-Cli-77"
    code = get_token.main([username], password_prompt=lambda prompt: wrong)
    out = capsys.readouterr()

    assert code == 1
    assert out.out == ""
    assert "Login failed." in out.err
    assert (wrong in out.err + json.dumps(audit_records())) is False
    [record] = audit_records()
    assert (record["result"], record["attempted_user_id"], record["user_id"]) == ("denied", username, None)


def test_get_token_configuration_error(api_env, monkeypatch, capsys):
    monkeypatch.delenv("CLAIMSENSE_JWT_SECRET")
    code = get_token.main(["alice"], password_prompt=lambda prompt: api_env["passwords"]["alice"])
    assert code == 2
    assert capsys.readouterr().out == ""


# --- CLI: python -m claimsense_agents.run_claim_workflow --------------------------

def test_cli_without_token_refuses_before_any_work(api_env, audit_records):
    result = run_module("claimsense_agents.run_claim_workflow", [AC5_CLAIM], api_env)

    assert result.returncode == 2
    assert "get_token.py" in result.stderr
    assert "Traceback" not in result.stderr
    assert mcp_records(audit_records) == []  # MCP never called


def test_cli_forged_token_is_rejected_by_mcp(api_env, audit_records):
    forged = jwt.encode({"sub": "bob", "iss": JWT_ISSUER, "iat": 1, "exp": 4102444800},
                        "attacker-secret-that-is-long-enough-32b", algorithm="HS256")
    result = run_module("claimsense_agents.run_claim_workflow", [AC5_CLAIM], api_env, forged)

    assert result.returncode == 1
    assert "Authentication failed" in result.stderr
    assert "Traceback" not in result.stderr
    assert (forged in result.stdout + result.stderr) is False
    [record] = mcp_records(audit_records)
    assert (record["result"], record["user_id"], record["reason_code"]) == ("denied", None, "invalid_signature")


def test_cli_unauthorized_user_is_denied_by_mcp(api_env, audit_records):
    alice = mint("alice")
    result = run_module("claimsense_agents.run_claim_workflow", [AC5_CLAIM], api_env, alice)

    assert result.returncode == 1
    assert "Access denied" in result.stderr
    assert (alice in result.stdout + result.stderr) is False
    [record] = mcp_records(audit_records)
    assert (record["user_id"], record["result"]) == ("alice", "denied")


def test_cli_authorized_user_runs_workflow_with_forwarded_jwt(api_env, audit_records, monkeypatch, capsys):
    """In-process so agents/RAG can be mocked; MCP is the real subprocess."""
    bob = mint("bob")
    monkeypatch.setenv("CLAIMSENSE_ACCESS_TOKEN", bob)
    extracted = MagicMock()
    extracted.incident_date = None

    with (
        patch("claimsense_agents.run_claim_workflow.Runner.run_sync") as runner,
        patch("claimsense_agents.run_claim_workflow.search_policy"),
    ):
        runner.return_value.final_output = extracted
        code = cli_main([AC5_CLAIM])

    out = capsys.readouterr()
    assert code == 0
    assert "CENTRAL COORDINATOR RESULT" in out.out
    records = mcp_records(audit_records)
    assert [r["tool"] for r in records] == ["get_claim", "get_policy", "get_documents"]  # once each
    assert all((r["user_id"], r["result"]) == ("bob", "allowed") for r in records)
    assert len({r["request_id"] for r in records}) == 1
    prompts = " ".join(str(call.args) for call in runner.call_args_list)
    assert (bob in out.out + out.err + prompts + json.dumps(records)) is False


# --- Docker smoke path: python -m mcp_client.test_client ---------------------------

def test_smoke_client_with_real_user_token(api_env, audit_records):
    bob = mint("bob")
    result = run_module("mcp_client.test_client", [], api_env, bob)

    assert result.returncode == 0, result.stderr[-500:]
    assert "Claim ID: CLM-2024-1800" in result.stdout
    assert "Policy ID:" in result.stdout
    assert "Documents retrieved:" in result.stdout
    assert (bob in result.stdout + result.stderr) is False
    assert [(r["tool"], r["result"]) for r in mcp_records(audit_records)] == [
        ("get_claim", "allowed"), ("get_policy", "allowed"), ("get_documents", "allowed")]


def test_smoke_client_refuses_without_token_and_reports_denial(api_env, audit_records):
    assert run_module("mcp_client.test_client", [], api_env).returncode == 2

    denied = run_module("mcp_client.test_client", [AC5_CLAIM], api_env, mint("alice"))
    assert denied.returncode == 1
    assert "FORBIDDEN" in denied.stderr
