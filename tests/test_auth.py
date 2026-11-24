"""Milestone 4: authentication (SoW Boundary 1 - missing, expired, forged tokens)."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import jwt
import pytest

from services.auth import ACCESS_TOKEN_EXPIRE_MINUTES, JWT_ISSUER

CLAIM_URL = "/claims/CLM-2024-1800/recommendation"


def make_token(secret, algorithm="HS256", drop=(), **overrides):
    now = datetime.now(timezone.utc)
    payload = {
        "sub": "alice",
        "iss": JWT_ISSUER,
        "iat": now,
        "exp": now + timedelta(minutes=30),
    }
    payload.update(overrides)
    for claim in drop:
        payload.pop(claim)
    return jwt.encode(payload, secret, algorithm=algorithm)


# --- Login -----------------------------------------------------------------

def test_login_returns_signed_30_minute_bearer_token(client, api_env, audit_records):
    response = client.post(
        "/token",
        data={"username": "alice", "password": api_env["passwords"]["alice"]},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == ACCESS_TOKEN_EXPIRE_MINUTES * 60

    claims = jwt.decode(
        body["access_token"], api_env["jwt_secret"], algorithms=["HS256"], issuer=JWT_ISSUER
    )
    assert claims["sub"] == "alice"
    assert claims["exp"] - claims["iat"] == ACCESS_TOKEN_EXPIRE_MINUTES * 60

    [record] = audit_records()
    assert (record["event"], record["user_id"], record["result"]) == ("login", "alice", "allowed")


@pytest.mark.parametrize("username", ["alice", "mallory"])
def test_bad_login_returns_401_and_audits_without_password(client, audit_records, username):
    wrong_password = "WrongPassword-123!"
    response = client.post("/token", data={"username": username, "password": wrong_password})

    assert response.status_code == 401
    assert response.json()["detail"] == "Incorrect username or password"

    [record] = audit_records()
    assert record["event"] == "login"
    assert record["result"] == "denied"
    assert record["user_id"] is None
    assert record["attempted_user_id"] == username
    assert wrong_password not in str(record)


# --- Bearer token validation -----------------------------------------------

def test_missing_token_returns_401(client, audit_records):
    with patch("api.main.run_claim_workflow") as workflow:
        response = client.post(CLAIM_URL)

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    workflow.assert_not_called()

    [record] = audit_records()
    assert record["event"] == "token_validation"
    assert record["user_id"] is None
    assert record["reason_code"] == "missing_token"
    assert record["resource_id"] == "CLM-2024-1800"


BAD_TOKENS = {
    "token_expired": lambda s: make_token(
        s,
        iat=datetime.now(timezone.utc) - timedelta(hours=2),
        exp=datetime.now(timezone.utc) - timedelta(hours=1),
    ),
    "invalid_signature": lambda s: make_token("a-different-secret-that-is-32-bytes-long!"),
    "invalid_algorithm": lambda s: make_token(None, algorithm="none"),
    "invalid_issuer": lambda s: make_token(s, iss="someone-else"),
    "missing_claim": lambda s: make_token(s, drop=("exp",)),
    "unknown_user": lambda s: make_token(s, sub="mallory"),
    "invalid_token": lambda s: "not-a-jwt",
}


@pytest.mark.parametrize("reason_code", list(BAD_TOKENS))
def test_invalid_tokens_return_401_before_workflow(client, api_env, audit_records, reason_code):
    token = BAD_TOKENS[reason_code](api_env["jwt_secret"])

    with patch("api.main.run_claim_workflow") as workflow:
        response = client.post(CLAIM_URL, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["detail"] == "Could not validate credentials"
    workflow.assert_not_called()

    [record] = audit_records()
    assert record["event"] == "token_validation"
    assert record["result"] == "denied"
    assert record["user_id"] is None
    assert record["reason_code"] == reason_code
    assert token not in str(record)
