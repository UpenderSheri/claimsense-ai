"""Step 5.9: the ECS Express service definition deploys exactly the gated release image."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = json.loads((ROOT / "aws" / "ecs" / "express-service.template.json").read_text(encoding="utf-8"))
RELEASE_DIGEST = "sha256:1b310ba5de83504cbaf6b0db354057e14e394f1c472ee10800b2a9c5023ccb25"   # workflow #31, image built from cc9aa7f
PREVIOUS_RELEASE_DIGEST = "sha256:a097adf9deb1893b4ebce6ceaf1342d17faed965665922f9d6ee13d03ba17038"   # workflow #17 (93cf175): the rollback target


def test_image_is_the_gated_release_pinned_by_digest():
    image = SPEC["primaryContainer"]["image"]
    assert PREVIOUS_RELEASE_DIGEST not in image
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


def test_step_11_5_quota_admin_and_task_role():
    """100 per user per day; bob is the administrator; the setting persists in one SSM parameter."""
    env = {e["name"]: e["value"] for e in SPEC["primaryContainer"]["environment"]}
    assert env["CLAIMSENSE_DAILY_RECOMMENDATION_QUOTA"] == "100"
    assert env["CLAIMSENSE_ADMIN_USERS"] == "bob"
    assert env["CLAIMSENSE_QUOTA_PARAMETER"] == "/claimsense/app/daily-recommendation-quota"
    assert SPEC["taskRoleArn"] == "arn:aws:iam::<ACCOUNT_ID>:role/claimadvisor-ecs-task"
    assert SPEC["taskRoleArn"] != SPEC["executionRoleArn"]       # the app never gets the execution role


def test_task_role_may_only_read_and_write_the_quota_parameter():
    iam = ROOT / "aws" / "iam"
    policy = json.loads((iam / "claimadvisor-ecs-task-quota-policy.json").read_text(encoding="utf-8"))
    [statement] = policy["Statement"]
    assert statement["Effect"] == "Allow"
    assert sorted(statement["Action"]) == ["ssm:GetParameter", "ssm:PutParameter"]
    assert statement["Resource"] == ("arn:aws:ssm:us-east-1:<ACCOUNT_ID>:parameter/claimsense/app/"
                                     "daily-recommendation-quota")
    assert "*" not in json.dumps(policy)
    trust = json.loads((iam / "claimadvisor-ecs-task-trust-policy.json").read_text(encoding="utf-8"))
    [rule] = trust["Statement"]
    assert rule["Principal"] == {"Service": "ecs-tasks.amazonaws.com"} and rule["Action"] == "sts:AssumeRole"
    assert rule["Condition"]["StringEquals"] == {"aws:SourceAccount": "<ACCOUNT_ID>"}


def test_deployer_may_pass_only_the_three_claimadvisor_roles_to_ecs():
    policy = json.loads((ROOT / "aws" / "iam" / "claimadvisor-deployer-passrole-policy.json").read_text(encoding="utf-8"))
    passed = {}
    for statement in policy["Statement"]:
        assert statement["Effect"] == "Allow" and statement["Action"] == "iam:PassRole"
        service = statement["Condition"]["StringEquals"]["iam:PassedToService"]
        resources = statement["Resource"] if isinstance(statement["Resource"], list) else [statement["Resource"]]
        for arn in resources:
            passed[arn.rsplit("/", 1)[1]] = service
    assert passed == {"claimadvisor-ecs-task": "ecs-tasks.amazonaws.com",
                      "claimadvisor-ecs-task-execution": "ecs-tasks.amazonaws.com",
                      "claimadvisor-ecs-express-infrastructure": "ecs.amazonaws.com"}
    assert "*" not in json.dumps(policy)
