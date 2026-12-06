"""SoW D2: the local `docker compose up` stack stays local, secret-free and on the release image.

Offline: parses compose.yaml only (no Docker, no network).
"""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_TEXT = (ROOT / "compose.yaml").read_text(encoding="utf-8")
COMPOSE = yaml.safe_load(COMPOSE_TEXT)
API = COMPOSE["services"]["api"]
ENV = API["environment"]


def test_one_service_built_from_the_release_dockerfile():
    assert list(COMPOSE["services"]) == ["api"]
    assert API["build"]["context"] == "."
    assert not (ROOT / "docker-compose.yml").exists() and not (ROOT / "docker-compose.yaml").exists()
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert 'CMD ["uvicorn", "api.main:app"' in dockerfile          # the image runs the API (four-agent pipeline)


def test_mcp_and_quota_settings_are_local_only():
    assert ENV["CLAIMSENSE_MCP_URL"] == ""                        # local MCP over stdio, never the Lambda
    assert ENV["CLAIMSENSE_QUOTA_PARAMETER"] == ""                # in-memory setting, never SSM
    assert "amazonaws.com" not in COMPOSE_TEXT and "lambda-url" not in COMPOSE_TEXT
    assert not re.search(r"arn:aws:|AWS_(ACCESS|SECRET|SESSION|PROFILE|DEFAULT_REGION)", COMPOSE_TEXT)


def test_only_named_variables_reach_the_container():
    assert "env_file" not in API                                  # no wholesale import of .env
    assert set(ENV) == {"CLAIMSENSE_JWT_SECRET", "OPENAI_API_KEY", "CLAIMSENSE_MCP_URL", "CLAIMSENSE_QUOTA_PARAMETER",
                        "CLAIMSENSE_DAILY_RECOMMENDATION_QUOTA", "CLAIMSENSE_ADMIN_USERS",
                        "CLAIMSENSE_CREDENTIALS_FILE"}
    assert ENV["CLAIMSENSE_JWT_SECRET"].startswith("${CLAIMSENSE_JWT_SECRET:?")   # required, taken from .env at run time
    assert ENV["OPENAI_API_KEY"] == "${OPENAI_API_KEY:-}"
    assert not any("PERSONAL" in str(v) or "_IK" in str(v) for v in ENV.values())


def test_no_secret_literals_and_credentials_mounted_read_only():
    assert not re.search(r"sk-[A-Za-z0-9_-]{16,}|eyJ[A-Za-z0-9_-]{10,}\.|\$argon2|AKIA[A-Z0-9]{16}", COMPOSE_TEXT)
    assert not re.search(r"(\d)\1{5}", COMPOSE_TEXT)            # no repeated-digit demo password
    assert API["volumes"] == ["./secrets:/app/secrets:ro"]
    assert ENV["CLAIMSENSE_CREDENTIALS_FILE"] == "/app/secrets/demo_credentials.json"
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    assert {".env", "secrets"} <= set(dockerignore)               # never built into the image


def test_published_only_on_localhost():
    assert API["ports"] == ["127.0.0.1:8000:8000"]
    assert "/health" in " ".join(API["healthcheck"]["test"])
