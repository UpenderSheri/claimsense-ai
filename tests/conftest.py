"""Shared fixtures for Milestone 4 API tests.

Every test that uses `api_env` gets its own temporary JWT secret, demo
credentials, and audit files. Nothing is read from secrets/ or .env,
nothing is written to logs/, and there are no interactive prompts.
"""

import json
import os
import secrets

import pytest

# Step 5.7B.2: the test suite can never reach real OpenAI, whatever the shell
# or .env holds. Set before any test module imports the application, whose
# load_dotenv() never overrides variables that are already set.
os.environ["OPENAI_API_KEY"] = "test-key-not-real"
os.environ["OPENAI_BASE_URL"] = "http://127.0.0.1:9"
from fastapi.testclient import TestClient

from services.auth import hash_password

TEST_USERS = ["alice", "bob", "carol", "david", "eve"]


@pytest.fixture(autouse=True)
def _decision_log_out_of_logs(tmp_path, monkeypatch):
    """Step 5.7B.2: no test writes to the real logs/claim_audit.jsonl."""
    monkeypatch.setattr("services.audit_logger.AUDIT_FILE", tmp_path / "decision_log.jsonl")


@pytest.fixture(autouse=True)
def _fresh_recommendation_quota(monkeypatch):
    """Step 5.9: the daily quota is per process; every test starts at zero with the default limit."""
    from services import admin, quota, quota_settings
    quota.reset()
    monkeypatch.delenv(quota.QUOTA_ENV, raising=False)
    monkeypatch.delenv(quota_settings.PARAMETER_ENV, raising=False)   # Step 11.5: no SSM in tests
    monkeypatch.delenv(admin.ADMIN_USERS_ENV, raising=False)
    yield
    quota.reset()


@pytest.fixture
def api_env(tmp_path, monkeypatch):
    jwt_secret = secrets.token_urlsafe(48)
    passwords = {user: secrets.token_urlsafe(16) for user in TEST_USERS}

    credentials_path = tmp_path / "demo_credentials.json"
    credentials_path.write_text(
        json.dumps({user: hash_password(pw) for user, pw in passwords.items()}),
        encoding="utf-8",
    )
    access_audit_path = tmp_path / "access_audit.jsonl"

    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET", jwt_secret)
    monkeypatch.setenv("CLAIMSENSE_CREDENTIALS_FILE", str(credentials_path))
    monkeypatch.setenv("CLAIMSENSE_ACCESS_AUDIT_FILE", str(access_audit_path))

    # Safety net: any OpenAI call that was not mocked fails fast and locally.
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:9")

    # Keep the Milestone 3 decision log out of the real logs/ folder.
    monkeypatch.setattr(
        "services.audit_logger.AUDIT_FILE", tmp_path / "claim_audit.jsonl"
    )

    return {
        "jwt_secret": jwt_secret,
        "passwords": passwords,
        "access_audit_path": access_audit_path,
    }


@pytest.fixture
def client(api_env):
    from api.main import app

    with TestClient(app) as test_client:  # runs the startup secret check
        yield test_client


@pytest.fixture
def login(client, api_env):
    """Return a function: login(user) -> Authorization headers."""

    def _login(user):
        response = client.post(
            "/token",
            data={"username": user, "password": api_env["passwords"][user]},
        )
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    return _login


@pytest.fixture
def audit_records(api_env):
    """Return a function that reads the temporary access audit log."""

    def _read():
        path = api_env["access_audit_path"]
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    return _read
