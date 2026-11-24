"""Collect read-only evidence for the deployed ClaimSense MCP Lambda (Step 9C).

Never changes AWS: only get/describe/list/filter-log-events calls, using the
target's own profile and region (aws/targets.py). Writes to
aws/evidence/<target>/<timestamp>/ (git-ignored - review before sharing).

    python aws/collect_evidence.py --target personal               # configuration only
    python aws/collect_evidence.py --target personal --ac5-ac6     # + AC-5/AC-6 (prompts
                                                                   #   for alice's and bob's passwords)
    python aws/collect_evidence.py --target personal --ac5-ac6 --with-agents   # real agents

AC-5: alice and bob request CLM-2024-2019 through the local API, which uses
      the target's Lambda MCP endpoint -> expect alice 403, bob 200.
AC-6: CloudWatch Logs must contain one MCP audit record per MCP call in bob's
      request (user id, tool, resource id, result), and none for alice's.

The local API signs tokens with the TARGET's JWT secret and reads the
TARGET's demo credentials file, so evidence for one account never uses
another account's secrets. By default the agents/RAG are replaced by the
deterministic fallback so the run costs nothing; every MCP call, JWT check
and audit record is real. No secret value is written to the evidence and
the account ID is masked.
"""

import getpass
import json
import os
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from aws.deploy_mcp_lambda import (  # noqa: E402
    EVIDENCE_ROOT,
    FUNCTION_NAME,
    INLINE_POLICY_NAME,
    LOG_GROUP,
    ROLE_NAME,
    SSM_PARAMETER,
    AwsCli,
    AwsError,
    DeployError,
    build_parser,
    caller_identity,
    check_identity,
    describe_target,
    web_adapter_layer,
)
from aws.targets import Target, TargetError, load_target, mask_account, mask_arn, target_jwt_secret  # noqa: E402

AC5_CLAIM = "CLM-2024-2019"
MCP_TOOLS = ["get_claim", "get_policy", "get_documents"]
SAFE_ENV_KEYS = {"AWS_LAMBDA_EXEC_WRAPPER", "AWS_LWA_PORT", "CLAIMSENSE_JWT_SECRET_SSM_PARAM",
                 "CLAIMSENSE_ACCESS_AUDIT_SINK", "CLAIMSENSE_MCP_ALLOWED_HOSTS"}


def sanitize_function_config(config: dict) -> dict:
    """Keep evidence-relevant settings; show environment values only for known-safe keys."""
    variables = (config.get("Environment") or {}).get("Variables") or {}
    return {
        "FunctionName": config.get("FunctionName"),
        "Runtime": config.get("Runtime"),
        "Architectures": config.get("Architectures"),
        "Handler": config.get("Handler"),
        "MemorySize": config.get("MemorySize"),
        "Timeout": config.get("Timeout"),
        "Layers": [layer.get("Arn") for layer in config.get("Layers") or []],
        "Environment": {key: (value if key in SAFE_ENV_KEYS else "<redacted>")
                        for key, value in sorted(variables.items())},
        "PlaintextJwtSecretInEnvironment": "CLAIMSENSE_JWT_SECRET" in variables,
        "LastUpdateStatus": config.get("LastUpdateStatus"),
    }


def display(path: Path) -> str:
    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def mask(text: str, account: str) -> str:
    return text.replace(account, mask_account(account)) if account else text


def collect_configuration(aws: AwsCli, target: Target) -> dict:
    """Read-only AWS calls. Each failure is recorded (code only), not raised."""
    def read(*args, parse_json=True):
        try:
            out = aws(*args)
            return json.loads(out) if parse_json and out else out
        except AwsError as error:
            return {"error": error.code}

    function = read("lambda", "get-function-configuration", "--function-name", FUNCTION_NAME, "--output", "json")
    return {
        "target": target.name,
        "profile": target.profile,
        "region": target.region,
        "function": sanitize_function_config(function) if "error" not in function else function,
        "function_url": read("lambda", "get-function-url-config", "--function-name", FUNCTION_NAME,
                             "--query", "{Url:FunctionUrl,AuthType:AuthType}", "--output", "json"),
        "resource_policy_statements": read("lambda", "get-policy", "--function-name", FUNCTION_NAME,
                                           "--query", "Policy", "--output", "text", parse_json=False),
        "reserved_concurrency": read("lambda", "get-function-concurrency", "--function-name", FUNCTION_NAME,
                                     "--output", "json"),
        "web_adapter_layer": read("lambda", "get-layer-version-by-arn", "--arn", web_adapter_layer(target.region),
                                  "--query", "{Arn:LayerVersionArn,CodeSize:Content.CodeSize}", "--output", "json"),
        "log_group": read("logs", "describe-log-groups", "--log-group-name-prefix", LOG_GROUP,
                          "--query", "logGroups[].{Name:logGroupName,RetentionDays:retentionInDays}",
                          "--output", "json"),
        "ssm_parameter_metadata": read("ssm", "describe-parameters", "--parameter-filters",
                                       f"Key=Name,Values={SSM_PARAMETER}",
                                       "--query", "Parameters[].{Name:Name,Type:Type,KeyId:KeyId,"
                                                  "LastModified:LastModifiedDate}", "--output", "json"),
        "iam_role_attached_policies": read("iam", "list-attached-role-policies", "--role-name", ROLE_NAME,
                                           "--query", "AttachedPolicies[].PolicyName", "--output", "json"),
        "iam_role_inline_policy": read("iam", "get-role-policy", "--role-name", ROLE_NAME,
                                       "--policy-name", INLINE_POLICY_NAME,
                                       "--query", "PolicyDocument", "--output", "json"),
    }


def summarize_ac6(events: list[dict], bob_request_id: str, alice_request_id: str) -> dict:
    """AC-6 check over CloudWatch log events (audit JSON lines)."""
    records = []
    for event in events:
        try:
            record = json.loads(event.get("message", ""))
        except ValueError:
            continue
        if record.get("event") == "mcp_call":
            records.append(record)
    bob = [r for r in records if r.get("request_id") == bob_request_id]
    alice = [r for r in records if r.get("request_id") == alice_request_id]
    complete = (
        [r.get("tool") for r in bob] == MCP_TOOLS
        and all(r.get("user_id") == "bob" and r.get("resource_id") == AC5_CLAIM
                and r.get("result") in {"allowed", "denied", "error"} and r.get("contract_version")
                for r in bob)
    )
    return {
        "bob_mcp_records": [{k: r.get(k) for k in ("tool", "user_id", "user_group", "resource_id", "result")}
                            for r in bob],
        "alice_mcp_records": len(alice),
        "ac6_pass": complete and not alice,
    }


def fetch_audit_events(aws: AwsCli, request_id: str, start_ms: int, wait_seconds: int = 120,
                       sleep=time.sleep) -> list[dict]:
    """CloudWatch ingestion takes a few seconds; poll until all MCP records appear."""
    deadline = time.monotonic() + wait_seconds
    while True:
        out = aws("logs", "filter-log-events", "--log-group-name", LOG_GROUP, "--start-time", str(start_ms),
                  "--filter-pattern", f'{{ $.request_id = "{request_id}" }}', "--output", "json")
        events = json.loads(out or "{}").get("events", [])
        if len(events) >= len(MCP_TOOLS) or time.monotonic() > deadline:
            return events
        sleep(5)


@contextmanager
def target_runtime(target: Target, mcp_url: str | None = None):
    """Temporarily point this process's API at the target: its JWT secret,
    demo credentials file and (optionally) MCP URL. Restored afterwards."""
    values = {"CLAIMSENSE_JWT_SECRET": target_jwt_secret(target),
              "CLAIMSENSE_CREDENTIALS_FILE": str(target.credentials_file)}
    if mcp_url:
        values["CLAIMSENSE_MCP_URL"] = mcp_url
    previous = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def run_ac5(tokens: dict, with_agents: bool = False) -> dict:
    """Alice and bob request AC5_CLAIM via the local API (MCP URL from the environment)."""
    from contextlib import ExitStack
    from unittest.mock import MagicMock, patch

    from fastapi.testclient import TestClient

    from api.main import app

    results = {}
    with ExitStack() as stack:
        if not with_agents:
            extracted = MagicMock()
            extracted.incident_date = None
            runner = stack.enter_context(patch("claimsense_agents.run_claim_workflow.Runner.run_sync"))
            runner.return_value.final_output = extracted
            stack.enter_context(patch("claimsense_agents.run_claim_workflow.search_policy"))
        client = stack.enter_context(TestClient(app))
        for user in ("alice", "bob"):
            response = client.post(f"/claims/{AC5_CLAIM}/recommendation",
                                   headers={"Authorization": f"Bearer {tokens[user]}"})
            results[user] = {"status": response.status_code, "request_id": response.headers.get("X-Request-ID"),
                             "recommendation": response.json().get("recommendation")
                             if response.status_code == 200 else None}
    results["ac5_pass"] = results["alice"]["status"] == 403 and results["bob"]["status"] == 200
    results["agents"] = "real" if with_agents else "mocked (deterministic fallback)"
    return results


def login_tokens(prompt=getpass.getpass) -> dict:
    """Log in alice and bob against the target's demo credentials (hidden prompts)."""
    from services.auth import authenticate_user, create_access_token
    tokens = {}
    for user in ("alice", "bob"):
        account = authenticate_user(user, prompt(f"Password for {user}: "))
        if account is None:
            raise DeployError(f"Login failed for {user}.")
        tokens[user] = create_access_token(account)
    return tokens


def main(argv=None, aws: AwsCli | None = None, prompt=getpass.getpass) -> int:
    parser = build_parser("Collect read-only evidence for the MCP Lambda.")
    parser.add_argument("--ac5-ac6", action="store_true", help="Also run and verify AC-5 and AC-6.")
    parser.add_argument("--with-agents", action="store_true", help="Run the real agents (OpenAI cost).")
    args = parser.parse_args(argv)

    try:
        target = load_target(args.target, args.profile, args.region)
    except TargetError as error:
        print(f"Invalid target: {error}", file=sys.stderr)
        return 2

    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env")  # OpenAI settings etc. (never printed)

    aws = aws or AwsCli(target)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    evidence_dir = EVIDENCE_ROOT / target.name / stamp
    evidence_dir.mkdir(parents=True, exist_ok=True)

    try:
        account, arn = caller_identity(aws)
        check_identity(target, account, arn)
    except (AwsError, DeployError) as error:
        (evidence_dir / "identity_error.txt").write_text(f"{getattr(error, 'code', 'DeployError')}: {error}\n")
        print(f"Identity check failed: {error}", file=sys.stderr)
        return 1
    for line in describe_target(target)[:3]:
        print(line)
    print(f"Signed in to:     account {mask_account(account)} as {mask_arn(arn, account)}")

    config = collect_configuration(aws, target)
    config["account"] = mask_account(account)
    config["collected_at"] = stamp
    (evidence_dir / "configuration.json").write_text(mask(json.dumps(config, indent=2), account))
    print(f"Configuration evidence: {display(evidence_dir / 'configuration.json')}")

    if not args.ac5_ac6:
        return 0

    url = (config.get("function_url") or {}).get("Url")
    if not url:
        print("No Function URL found; deploy first.", file=sys.stderr)
        return 1
    try:
        with target_runtime(target, url.rstrip("/") + "/mcp"):
            tokens = login_tokens(prompt)
            start_ms = int(time.time() * 1000) - 60_000
            ac5 = run_ac5(tokens, with_agents=args.with_agents)
            tokens.clear()
    except (TargetError, DeployError, RuntimeError) as error:
        print(f"AC-5 run failed: {error}", file=sys.stderr)
        return 1

    events = fetch_audit_events(aws, ac5["bob"]["request_id"], start_ms)
    events += fetch_audit_events(aws, ac5["alice"]["request_id"], start_ms, wait_seconds=0)
    ac6 = summarize_ac6(events, ac5["bob"]["request_id"], ac5["alice"]["request_id"])

    events_file = evidence_dir / "cloudwatch_mcp_audit.jsonl"
    events_file.write_text("".join(event.get("message", "").rstrip("\n") + "\n" for event in events))
    from scripts import scan_logs
    data = json.loads(scan_logs.DATA_FILE.read_text(encoding="utf-8"))
    findings = scan_logs.scan_file(events_file, scan_logs.load_rules(data))

    result = {"target": target.name, "ac5": ac5, "ac6": ac6,
              "log_scan": {"findings": len(findings), "categories": sorted({f.category for f in findings})}}
    (evidence_dir / "ac5_ac6.json").write_text(json.dumps(result, indent=2))
    print(json.dumps({"AC-5": "PASS" if ac5["ac5_pass"] else "FAIL",
                      "AC-6": "PASS" if ac6["ac6_pass"] else "FAIL",
                      "log_scan_findings": len(findings)}))
    return 0 if ac5["ac5_pass"] and ac6["ac6_pass"] and not findings else 1


if __name__ == "__main__":
    sys.exit(main())
