"""Deploy the ClaimSense MCP server to AWS Lambda (Milestone 4, Step 9C).

DEFAULT IS A DRY RUN: without --apply this prints the plan and runs local
checks only - it never calls AWS. See aws/DEPLOYMENT.md for the walkthrough.

    python aws/deploy_mcp_lambda.py --target personal            # plan only
    python aws/deploy_mcp_lambda.py --target personal --apply    # deploy

The *target* (aws/targets.py) selects the AWS CLI profile, region and the
target's own JWT secret; the same ZIP and code deploy to any account.

What --apply does, in order, each step safe to re-run (create if missing,
otherwise keep/update):
  0. Local checks, then an identity check: which account/principal the
     target's profile is signed in to. Root credentials and an unexpected
     account are refused. You must type the account's last 4 digits.
  1. Pre-flight: Lambda ZIP verified, size incl. the adapter layer.
  2. SSM SecureString with the target's JWT secret (an existing parameter is
     never overwritten and must match, compared without printing).
  3. IAM execution role (Lambda logs + read that one SSM parameter).
  4. CloudWatch log group with 90-day retention.
  5. Lambda function (python3.12, x86_64, ZIP + Lambda Web Adapter layer).
  6. Reserved concurrency of 2 (mandatory cost/abuse cap, verified by reading
     it back). If AWS refuses it, the deploy STOPS before the public URL.
  7. Function URL (AuthType NONE - every MCP tool requires a user JWT) and
     the two public-invoke permissions.
  8. Restrict the MCP Host allowlist to the Function URL's host.

Secrets: the JWT secret is never put on a command line, printed or logged;
it reaches SSM through a 0600 temp file that is deleted immediately.
Every step and any AWS error is written to
aws/evidence/<target>/<timestamp>/deploy.log (git-ignored).
"""

import argparse
import hmac
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from aws.targets import (  # noqa: E402
    Target,
    TargetError,
    isolated_aws_environment,
    load_target,
    mask_account,
    mask_arn,
    profile_is_configured,
    target_jwt_secret,
)
from scripts.build_mcp_lambda import (  # noqa: E402
    DEFAULT_OUTPUT,
    MAX_UNZIPPED_INCL_LAYERS,
    ZIP_NAME,
    BuildError,
    verify_zip,
)

# --- Settings (no secrets, no account-specific values) --------------------------------
FUNCTION_NAME = "claimsense-mcp"
ROLE_NAME = "claimsense-mcp-lambda"
INLINE_POLICY_NAME = "claimsense-mcp-read-jwt-secret"
SSM_PARAMETER = "/claimsense/mcp/jwt-secret"
LOG_GROUP = f"/aws/lambda/{FUNCTION_NAME}"
LOG_RETENTION_DAYS = 90
RUNTIME = "python3.12"
ARCHITECTURE = "x86_64"
HANDLER = "run.sh"
MEMORY_MB = 512
TIMEOUT_SECONDS = 30
# Cost/abuse cap for the public Function URL (Milestone 4: 2). Step 5.9: raised to 5
# after the live load test showed a third concurrent MCP session being throttled;
# account quota 1000 (998 unreserved) verified 2026-12-04.
RESERVED_CONCURRENCY = 5
# Lambda Web Adapter layer (published by AWS in account 753240598075 in each region;
# version from github.com/aws/aws-lambda-web-adapter README, verified 2026-11).
WEB_ADAPTER_LAYER_VERSION = 30
BASIC_EXECUTION_POLICY = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
URL_PERMISSION_SIDS = ("FunctionURLAllowPublicAccess", "FunctionURLAllowInvokeAction")
ZIP_PATH = DEFAULT_OUTPUT / ZIP_NAME
EVIDENCE_ROOT = PROJECT_ROOT / "aws" / "evidence"


def web_adapter_layer(region: str) -> str:
    return f"arn:aws:lambda:{region}:753240598075:layer:LambdaAdapterLayerX86:{WEB_ADAPTER_LAYER_VERSION}"


class DeployError(RuntimeError):
    pass


class AwsError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


_ERROR_CODE = re.compile(r"An error occurred \(([^)]+)\)")


class AwsCli:
    """The `aws` CLI, pinned to one target's profile and region.

    Shell credential variables are removed from the CLI's environment so only
    the target profile decides which account is used. Never passes secrets.
    """

    def __init__(self, target: Target):
        self.target = target

    def __call__(self, *args: str) -> str:
        command = ["aws", *args, "--profile", self.target.profile, "--region", self.target.region,
                   "--no-cli-pager"]
        try:
            proc = subprocess.run(command, capture_output=True, text=True,
                                  env=isolated_aws_environment(), timeout=600)
        except FileNotFoundError:
            raise DeployError("The AWS CLI (`aws`) is not installed or not on PATH.") from None
        if proc.returncode != 0:
            stderr = proc.stderr.strip()
            match = _ERROR_CODE.search(stderr)
            code = match.group(1) if match else "AwsCliError"
            message = stderr.splitlines()[-1][:500] if stderr else code
            raise AwsError(code, message)
        return proc.stdout.strip()


# --- Local checks (no AWS) -----------------------------------------------------------

def check_zip() -> dict:
    if not ZIP_PATH.is_file():
        raise DeployError(f"{display(ZIP_PATH)} not found. Build it first: python scripts/build_mcp_lambda.py")
    try:
        return verify_zip(ZIP_PATH)
    except BuildError as error:
        raise DeployError(str(error)) from None


def display(path: Path) -> str:
    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def unzipped_size_with_layer(app_unzipped: int, layer_zipped: int) -> int:
    """Conservative estimate: assume the layer unzips to 5x its ZIP size."""
    return app_unzipped + 5 * layer_zipped


def lambda_environment(allowed_host: str) -> str:
    """Function environment (no secret values - only the SSM parameter NAME)."""
    return json.dumps({"Variables": {
        "AWS_LAMBDA_EXEC_WRAPPER": "/opt/bootstrap",
        "AWS_LWA_PORT": "8080",
        "CLAIMSENSE_JWT_SECRET_SSM_PARAM": SSM_PARAMETER,
        "CLAIMSENSE_ACCESS_AUDIT_SINK": "stdout",
        "CLAIMSENSE_MCP_ALLOWED_HOSTS": allowed_host,
    }})


def describe_target(target: Target) -> list[str]:
    pinned = mask_account(target.expected_account_id) if target.expected_account_id else "not pinned"
    return [
        f"Target:           {target.name}",
        f"AWS CLI profile:  {target.profile}",
        f"Region:           {target.region}",
        f"Expected account: {pinned}",
        f"JWT secret from:  {target.secret_variable} (value never shown)",
        f"Demo credentials: {display(target.credentials_file)}",
    ]


def plan(target: Target) -> list[str]:
    return [
        "0. Identity check: aws sts get-caller-identity with this profile; refuse root and any "
        "unexpected account; you type the account's last 4 digits",
        f"1. Pre-flight: verify ZIP; check size incl. layer ({web_adapter_layer(target.region)})",
        f"2. SSM SecureString {SSM_PARAMETER}: create from {target.secret_variable} via a 0600 temp file "
        "(never on the command line); if it exists, keep it and require it to match",
        f"3. IAM role {ROLE_NAME}: trust lambda.amazonaws.com; attach AWSLambdaBasicExecutionRole; "
        f"inline policy {INLINE_POLICY_NAME}: ssm:GetParameter on {SSM_PARAMETER} only",
        f"4. Log group {LOG_GROUP}: create if missing; retention {LOG_RETENTION_DAYS} days",
        f"5. Lambda {FUNCTION_NAME}: {RUNTIME}/{ARCHITECTURE}, handler {HANDLER}, {MEMORY_MB} MB, "
        f"{TIMEOUT_SECONDS} s, layer LambdaAdapterLayerX86:{WEB_ADAPTER_LAYER_VERSION}, ZIP {display(ZIP_PATH)}; "
        "create, or update code + configuration",
        f"6. Reserved concurrency {RESERVED_CONCURRENCY}, read back and verified; if AWS refuses it, STOP "
        "before the public Function URL (no bypass)",
        "7. Function URL, AuthType NONE (application JWT required by every tool); permissions "
        "lambda:InvokeFunctionUrl (--function-url-auth-type NONE) and lambda:InvokeFunction "
        "(--invoked-via-function-url)",
        "8. Set CLAIMSENSE_MCP_ALLOWED_HOSTS to the Function URL host",
    ]


def local_problems(target: Target) -> list[str]:
    problems = []
    for check in (lambda: target_jwt_secret(target), check_zip):
        try:
            check()
        except (TargetError, DeployError) as error:
            problems.append(str(error))
    if not profile_is_configured(target.profile):
        problems.append(f"AWS CLI profile '{target.profile}' is not configured on this machine "
                        "(see aws/DEPLOYMENT.md, 'Sign in').")
    return problems


# --- Identity -------------------------------------------------------------------------

def caller_identity(aws: AwsCli) -> tuple[str, str]:
    identity = json.loads(aws("sts", "get-caller-identity", "--output", "json"))
    return identity["Account"], identity["Arn"]


def check_identity(target: Target, account: str, arn: str) -> None:
    if arn.endswith(":root"):
        raise DeployError("The profile uses the account's root user. Refusing: sign in with "
                          "IAM Identity Center or an IAM user/role instead. Nothing was changed.")
    if target.expected_account_id and account != target.expected_account_id:
        raise DeployError(f"Profile '{target.profile}' is signed in to account {mask_account(account)}, "
                          f"but target '{target.name}' expects {mask_account(target.expected_account_id)}. "
                          "Nothing was changed.")


# --- Deployment steps (each idempotent) ----------------------------------------------

def ensure_ssm_parameter(aws: AwsCli, secret: str, target: Target) -> str:
    try:
        parameter_type = aws("ssm", "get-parameter", "--name", SSM_PARAMETER,
                             "--query", "Parameter.Type", "--output", "text")
    except AwsError as error:
        if error.code != "ParameterNotFound":
            raise
        private_dir = tempfile.mkdtemp(prefix="claimsense-ssm-")
        input_file = Path(private_dir) / "put-parameter.json"
        try:
            fd = os.open(input_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w") as handle:
                json.dump({"Name": SSM_PARAMETER, "Value": secret, "Type": "SecureString",
                           "Tier": "Standard", "Overwrite": False,
                           "Description": "ClaimSense MCP JWT signing secret (HS256)"}, handle)
            aws("ssm", "put-parameter", "--cli-input-json", f"file://{input_file}")
        finally:
            input_file.unlink(missing_ok=True)
            os.rmdir(private_dir)
        return "created (SecureString)"

    if parameter_type != "SecureString":
        raise DeployError(f"{SSM_PARAMETER} exists but is {parameter_type}, not SecureString. Not changing it.")
    stored = aws("ssm", "get-parameter", "--name", SSM_PARAMETER, "--with-decryption",
                 "--query", "Parameter.Value", "--output", "text")
    if not hmac.compare_digest(stored.encode(), secret.encode()):
        raise DeployError(f"{SSM_PARAMETER} exists in this account but differs from {target.secret_variable}. "
                          "Not overwriting it. See aws/DEPLOYMENT.md (secret rotation).")
    return "exists (matches the target's secret)"


def ensure_role(aws: AwsCli, account: str, region: str) -> tuple[str, str]:
    trust = json.dumps({"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]})
    read_secret = json.dumps({"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Action": "ssm:GetParameter",
        "Resource": f"arn:aws:ssm:{region}:{account}:parameter{SSM_PARAMETER}"}]})
    try:
        role_arn = aws("iam", "get-role", "--role-name", ROLE_NAME, "--query", "Role.Arn", "--output", "text")
        status = "exists"
    except AwsError as error:
        if error.code != "NoSuchEntity":
            raise
        role_arn = aws("iam", "create-role", "--role-name", ROLE_NAME,
                       "--assume-role-policy-document", trust,
                       "--description", "ClaimSense MCP Lambda execution role",
                       "--query", "Role.Arn", "--output", "text")
        status = "created"
    aws("iam", "attach-role-policy", "--role-name", ROLE_NAME, "--policy-arn", BASIC_EXECUTION_POLICY)
    aws("iam", "put-role-policy", "--role-name", ROLE_NAME, "--policy-name", INLINE_POLICY_NAME,
        "--policy-document", read_secret)
    return role_arn, status


def ensure_log_group(aws: AwsCli) -> str:
    existing = aws("logs", "describe-log-groups", "--log-group-name-prefix", LOG_GROUP,
                   "--query", f"logGroups[?logGroupName=='{LOG_GROUP}'].logGroupName", "--output", "text")
    status = "exists"
    if existing.strip() != LOG_GROUP:
        aws("logs", "create-log-group", "--log-group-name", LOG_GROUP)
        status = "created"
    aws("logs", "put-retention-policy", "--log-group-name", LOG_GROUP,
        "--retention-in-days", str(LOG_RETENTION_DAYS))
    return f"{status}; retention {LOG_RETENTION_DAYS} days"


def _function_config_args(role_arn: str, allowed_host: str, region: str) -> list[str]:
    return ["--runtime", RUNTIME, "--handler", HANDLER, "--role", role_arn,
            "--timeout", str(TIMEOUT_SECONDS), "--memory-size", str(MEMORY_MB),
            "--layers", web_adapter_layer(region), "--environment", lambda_environment(allowed_host)]


def ensure_function(aws: AwsCli, role_arn: str, allowed_host: str, region: str, sleep=time.sleep) -> str:
    try:
        aws("lambda", "get-function", "--function-name", FUNCTION_NAME,
            "--query", "Configuration.FunctionArn", "--output", "text")
    except AwsError as error:
        if error.code != "ResourceNotFoundException":
            raise
        for attempt in range(6):  # a new IAM role takes a few seconds to become usable
            try:
                aws("lambda", "create-function", "--function-name", FUNCTION_NAME,
                    "--architectures", ARCHITECTURE, "--zip-file", f"fileb://{ZIP_PATH}",
                    *_function_config_args(role_arn, allowed_host, region))
                break
            except AwsError as create_error:
                if create_error.code == "InvalidParameterValueException" and "assume" in create_error.message \
                        and attempt < 5:
                    sleep(10)
                    continue
                raise
        aws("lambda", "wait", "function-active-v2", "--function-name", FUNCTION_NAME)
        return "created"

    aws("lambda", "update-function-code", "--function-name", FUNCTION_NAME,
        "--zip-file", f"fileb://{ZIP_PATH}", "--architectures", ARCHITECTURE)
    aws("lambda", "wait", "function-updated-v2", "--function-name", FUNCTION_NAME)
    aws("lambda", "update-function-configuration", "--function-name", FUNCTION_NAME,
        *_function_config_args(role_arn, allowed_host, region))
    aws("lambda", "wait", "function-updated-v2", "--function-name", FUNCTION_NAME)
    return "updated (code + configuration)"


def ensure_reserved_concurrency(aws: AwsCli) -> str:
    """Set the cost/abuse cap of RESERVED_CONCURRENCY and read it back.

    Mandatory: if AWS refuses it (or reports a different value) the deploy
    STOPS here - before the public Function URL is created. There is no bypass.
    """
    try:
        aws("lambda", "put-function-concurrency", "--function-name", FUNCTION_NAME,
            "--reserved-concurrent-executions", str(RESERVED_CONCURRENCY))
    except AwsError as error:
        if error.code == "InvalidParameterValueException" and "UnreservedConcurrentExecution" in error.message:
            raise DeployError(
                f"Reserved concurrency {RESERVED_CONCURRENCY} was refused: the account concurrency quota is too "
                "low (common on new accounts). Stopped BEFORE creating the public Function URL. "
                f"AWS said: {error.message}"
            ) from None
        raise  # any other refusal also stops the deploy before the URL

    current = json.loads(aws("lambda", "get-function-concurrency", "--function-name", FUNCTION_NAME,
                             "--output", "json") or "{}").get("ReservedConcurrentExecutions")
    if current != RESERVED_CONCURRENCY:
        raise DeployError(f"Reserved concurrency reads back as {current}, expected {RESERVED_CONCURRENCY}. "
                          "Stopped BEFORE creating the public Function URL.")
    return f"set to {RESERVED_CONCURRENCY} (verified)"


def ensure_function_url(aws: AwsCli) -> tuple[str, str]:
    try:
        url, auth_type = aws("lambda", "get-function-url-config", "--function-name", FUNCTION_NAME,
                             "--query", "[FunctionUrl,AuthType]", "--output", "text").split()
        if auth_type != "NONE":
            raise DeployError(f"Existing Function URL uses AuthType {auth_type}; expected NONE. Not changing it.")
        status = "exists"
    except AwsError as error:
        if error.code != "ResourceNotFoundException":
            raise
        url = aws("lambda", "create-function-url-config", "--function-name", FUNCTION_NAME,
                  "--auth-type", "NONE", "--query", "FunctionUrl", "--output", "text")
        status = "created"

    try:
        policy = json.loads(aws("lambda", "get-policy", "--function-name", FUNCTION_NAME,
                                "--query", "Policy", "--output", "text"))
        existing_sids = {statement.get("Sid") for statement in policy.get("Statement", [])}
    except AwsError as error:
        if error.code != "ResourceNotFoundException":
            raise
        existing_sids = set()

    added = []
    if URL_PERMISSION_SIDS[0] not in existing_sids:
        aws("lambda", "add-permission", "--function-name", FUNCTION_NAME,
            "--statement-id", URL_PERMISSION_SIDS[0], "--action", "lambda:InvokeFunctionUrl",
            "--principal", "*", "--function-url-auth-type", "NONE")
        added.append("InvokeFunctionUrl")
    if URL_PERMISSION_SIDS[1] not in existing_sids:
        aws("lambda", "add-permission", "--function-name", FUNCTION_NAME,
            "--statement-id", URL_PERMISSION_SIDS[1], "--action", "lambda:InvokeFunction",
            "--principal", "*", "--invoked-via-function-url")
        added.append("InvokeFunction")
    permissions = f"added {', '.join(added)}" if added else "permissions already present"
    return url, f"{status}; {permissions}"


def set_allowed_host(aws: AwsCli, host: str) -> str:
    aws("lambda", "update-function-configuration", "--function-name", FUNCTION_NAME,
        "--environment", lambda_environment(host))
    aws("lambda", "wait", "function-updated-v2", "--function-name", FUNCTION_NAME)
    return f"allowed host = {host}"


def deploy_steps(aws: AwsCli, target: Target, account: str, secret: str, zip_report: dict,
                 log, sleep=time.sleep) -> str:
    layer = web_adapter_layer(target.region)
    layer_size = int(aws("lambda", "get-layer-version-by-arn", "--arn", layer,
                         "--query", "Content.CodeSize", "--output", "text"))
    estimate = unzipped_size_with_layer(zip_report["uncompressed_bytes"], layer_size)
    log(f"1. Pre-flight: ZIP {zip_report['compressed_bytes'] / 2**20:.1f} MB zipped, "
        f"{zip_report['uncompressed_bytes'] / 2**20:.1f} MB unzipped; adapter layer "
        f"{layer_size / 2**20:.1f} MB zipped; estimated total {estimate / 2**20:.1f} MB of 250 MB")
    if estimate > MAX_UNZIPPED_INCL_LAYERS:
        raise DeployError("Estimated unzipped size including the adapter layer exceeds 250 MB.")

    log(f"2. SSM {SSM_PARAMETER}: {ensure_ssm_parameter(aws, secret, target)}")
    role_arn, role_status = ensure_role(aws, account, target.region)
    log(f"3. IAM role {ROLE_NAME}: {role_status}; policies ensured")
    log(f"4. Log group {LOG_GROUP}: {ensure_log_group(aws)}")

    try:  # keep the current host allowlist on updates, if the URL already exists
        current_url = aws("lambda", "get-function-url-config", "--function-name", FUNCTION_NAME,
                          "--query", "FunctionUrl", "--output", "text")
        allowed_host = urlparse(current_url).hostname
    except AwsError:
        allowed_host = "localhost"
    log(f"5. Lambda {FUNCTION_NAME}: {ensure_function(aws, role_arn, allowed_host, target.region, sleep)}")
    log(f"6. Reserved concurrency: {ensure_reserved_concurrency(aws)}")  # stops here if refused
    url, url_status = ensure_function_url(aws)
    log(f"7. Function URL: {url_status}")
    host = urlparse(url).hostname
    if host != allowed_host:
        log(f"8. MCP Host allowlist: {set_allowed_host(aws, host)}")
    else:
        log(f"8. MCP Host allowlist: already {host}")
    return url


# --- Main ---------------------------------------------------------------------------

def build_parser(description: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--target", required=True, help="Deployment target, e.g. personal or ik.")
    parser.add_argument("--profile", help="Override the target's AWS CLI profile.")
    parser.add_argument("--region", help="Override the target's AWS region.")
    return parser


def main(argv=None, aws: AwsCli | None = None, confirm=input, sleep=time.sleep) -> int:
    parser = build_parser("Deploy the ClaimSense MCP Lambda (plan by default).")
    parser.add_argument("--apply", action="store_true", help="Make changes in AWS (otherwise plan only).")
    parser.add_argument("--confirm-account", metavar="LAST4",
                        help="Non-interactive confirmation: the target account ID's last 4 digits.")
    args = parser.parse_args(argv)

    try:
        target = load_target(args.target, args.profile, args.region)
    except TargetError as error:
        print(f"Invalid target: {error}", file=sys.stderr)
        return 2

    if not args.apply:
        print("PLAN ONLY - no AWS calls are made. Re-run with --apply to deploy.\n")
        print("\n".join(describe_target(target)) + "\n")
        print("\n".join(plan(target)))
        problems = local_problems(target)
        print("\nLocal checks:", "OK" if not problems else "")
        for problem in problems:
            print(f"  - {problem}")
        return 0 if not problems else 1

    # Local checks first: nothing in AWS is touched if these fail.
    try:
        secret = target_jwt_secret(target)
        zip_report = check_zip()
    except (TargetError, DeployError) as error:
        print(f"Local check failed: {error}", file=sys.stderr)
        return 1

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    evidence_dir = EVIDENCE_ROOT / target.name / stamp
    evidence_dir.mkdir(parents=True, exist_ok=True)
    log_file = evidence_dir / "deploy.log"

    def log(message: str) -> None:
        print(message)
        with open(log_file, "a", encoding="utf-8") as handle:
            handle.write(f"{datetime.now(timezone.utc).isoformat()} {message}\n")

    aws = aws or AwsCli(target)
    try:
        account, arn = caller_identity(aws)
        log("0. Identity check")
        for line in describe_target(target)[:3]:
            log(f"   {line}")
        log(f"   Signed in to:     account {mask_account(account)} as {mask_arn(arn, account)}")
        check_identity(target, account, arn)
        typed = args.confirm_account if args.confirm_account is not None else confirm(
            f"Deploy to account {mask_account(account)} in {target.region}? "
            "Type the account ID's last 4 digits to continue: ")
        if typed.strip() != account[-4:]:
            log("Cancelled: confirmation did not match the signed-in account. Nothing was changed.")
            return 1
        log(f"   Confirmed. Deployment started (function {FUNCTION_NAME})")
        url = deploy_steps(aws, target, account, secret, zip_report, log, sleep)
    except (DeployError, AwsError) as error:
        code = getattr(error, "code", "DeployError")
        log(f"STOPPED: {code}: {getattr(error, 'message', str(error))}")
        log("Nothing after this step was attempted. This log is deployment evidence (SoW section 7).")
        print(f"\nEvidence: {display(log_file)}", file=sys.stderr)
        return 1

    log(f"Deployment complete. MCP endpoint: {url.rstrip('/')}/mcp")
    log(f"Next: python aws/collect_evidence.py --target {target.name}   (see aws/DEPLOYMENT.md)")
    print(f"\nEvidence: {display(log_file)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
