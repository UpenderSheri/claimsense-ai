"""Step 5.9: the ECS Express service definition deploys exactly the gated release image."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = json.loads((ROOT / "aws" / "ecs" / "express-service.template.json").read_text(encoding="utf-8"))
RELEASE_DIGEST = "sha256:a097adf9deb1893b4ebce6ceaf1342d17faed965665922f9d6ee13d03ba17038"   # workflow #17


def test_image_is_the_gated_release_pinned_by_digest():
    image = SPEC["primaryContainer"]["image"]
    assert image.endswith(f"/claimsense/agents@{RELEASE_DIGEST}") and ":" not in image.split("@")[0].split("/")[-1]


def test_size_one_task_health_and_logs():
    assert (SPEC["cpu"], SPEC["memory"], SPEC["cpuArchitecture"]) == ("512", "1024", "X86_64")
    assert SPEC["scalingTarget"] == {"minTaskCount": 1, "maxTaskCount": 1}   # in-memory quota needs one task
    assert SPEC["healthCheckPath"] == "/health" and SPEC["primaryContainer"]["containerPort"] == 8000
    assert SPEC["primaryContainer"]["awsLogsConfiguration"]["logGroup"] == "/claimsense/app"


def test_secrets_come_only_from_ssm_and_nothing_secret_is_literal():
    container = SPEC["primaryContainer"]
    secrets = {s["name"]: s["valueFrom"] for s in container["secrets"]}
    assert set(secrets) == {"OPENAI_API_KEY", "CLAIMSENSE_JWT_SECRET", "CLAIMSENSE_CREDENTIALS_JSON"}
    assert all(re.fullmatch(r"arn:aws:ssm:us-east-1:<ACCOUNT_ID>:parameter/claimsense/[a-z/-]+", v) for v in secrets.values())
    env = {e["name"]: e["value"] for e in container["environment"]}
    assert not {"OPENAI_API_KEY", "CLAIMSENSE_JWT_SECRET", "CLAIMSENSE_EVAL_MODE", "CLAIMSENSE_DATA_FILE"} & set(env)
    assert env["CLAIMSENSE_MCP_URL"].startswith("https://") and env["CLAIMSENSE_ACCESS_AUDIT_SINK"] == "stdout"
    text = json.dumps(SPEC)
    assert not re.search(r"(?<![0-9])[0-9]{12}(?![0-9])|sk-[A-Za-z0-9_-]{16,}|\$argon2", text)


def test_startup_command_removes_the_credentials_from_the_environment():
    command = SPEC["primaryContainer"]["command"]
    assert command[:2] == ["sh", "-c"]
    script = command[2]
    assert script.startswith("umask 077 && ") and "unset CLAIMSENSE_CREDENTIALS_JSON && exec " in script
    assert "api.main:app" in script and "--port 8000" in script
