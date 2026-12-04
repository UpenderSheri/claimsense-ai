"""Steps 9C-3/9C-4: deploy and evidence scripts, tested offline against a fake `aws` CLI.

No AWS contact: tests/support/fake_aws.py stands in for the AWS CLI on PATH,
with one fake account per profile. Covers plan mode (no AWS calls), target
selection, identity confirmation, account isolation, idempotent re-runs,
refusals, secret hygiene, IAM policy coverage and the AC-5/AC-6 flow.
Assertions compare labels/booleans only, never secret values.
"""

import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from aws import collect_evidence as evidence
from aws import deploy_mcp_lambda as deploy
from aws import targets
from scripts import build_mcp_lambda as build

ROOT = Path(__file__).resolve().parents[1]
FAKE_AWS = ROOT / "tests" / "support" / "fake_aws.py"
PERSONAL_SECRET = "personal-target-jwt-secret-" + "p" * 40
IK_SECRET = "ik-target-jwt-secret-" + "i" * 40
PERSONAL_ACCOUNT = "123456789012"
IK_ACCOUNT = "210987654321"
PERSONAL_PROFILE, IK_PROFILE = "claimsense-personal", "claimsense-ik"


@pytest.fixture
def fake_aws(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "aws"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_AWS}" "$@"\n')
    script.chmod(0o755)
    state_base, log_file, env_log = tmp_path / "aws_state", tmp_path / "aws_argv.log", tmp_path / "aws_env.log"
    aws_config = tmp_path / "aws_config"
    aws_config.write_text(f"[profile {PERSONAL_PROFILE}]\nregion = us-east-1\n[profile {IK_PROFILE}]\n")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_AWS_STATE", str(state_base))
    monkeypatch.setenv("FAKE_AWS_LOG", str(log_file))
    monkeypatch.setenv("FAKE_AWS_ENV_LOG", str(env_log))
    monkeypatch.setenv("FAKE_AWS_ACCOUNTS", json.dumps({PERSONAL_PROFILE: PERSONAL_ACCOUNT, IK_PROFILE: IK_ACCOUNT}))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(aws_config))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no_credentials"))

    class Fake:
        def _path(self, profile):
            return Path(f"{state_base}.{profile}")

        def state(self, profile=PERSONAL_PROFILE):
            path = self._path(profile)
            return json.loads(path.read_text()) if path.exists() else {}

        def set_state(self, value, profile=PERSONAL_PROFILE):
            self._path(profile).write_text(json.dumps(value))

        def calls(self):
            return [json.loads(line) for line in log_file.read_text().splitlines()] if log_file.exists() else []

        def operations(self):
            return [" ".join(call[:2]) for call in self.calls()]

        def env_names(self):
            return [json.loads(line) for line in env_log.read_text().splitlines()] if env_log.exists() else []

    return Fake()


@pytest.fixture
def deploy_env(tmp_path, monkeypatch, fake_aws):
    """A fake project root with a tiny verified ZIP and per-target secrets."""
    root = tmp_path / "project"
    zip_path = root / "build" / "mcp_lambda" / "claimsense-mcp-lambda.zip"
    app, data, run_sh = tmp_path / "http_app.py", tmp_path / "data.json", tmp_path / "run.sh"
    app.write_text("")
    data.write_text("{}")
    run_sh.write_text("#!/bin/sh\n")
    (tmp_path / "pkg").mkdir()
    build.write_zip(zip_path, tmp_path / "pkg",
                    [(app, "mcp_server/http_app.py"), (data, "data/instructor/claimsense_data.json")], run_sh)
    (root / "target_settings").mkdir(parents=True)

    for module in (deploy, evidence):
        monkeypatch.setattr(module, "PROJECT_ROOT", root)
        monkeypatch.setattr(module, "EVIDENCE_ROOT", root / "aws" / "evidence")
    monkeypatch.setattr(deploy, "ZIP_PATH", zip_path)
    monkeypatch.setattr(targets, "PROJECT_ROOT", root)
    monkeypatch.setattr(targets, "TARGETS_DIR", root / "target_settings")
    for key in list(os.environ):
        if key.startswith(targets.SECRET_PREFIX):
            monkeypatch.delenv(key)
    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET_PERSONAL", PERSONAL_SECRET)
    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET_IK", IK_SECRET)
    return {"root": root}


def run_deploy(capsys, *args, confirm=lambda prompt: PERSONAL_ACCOUNT[-4:]):
    code = deploy.main(list(args), confirm=confirm, sleep=lambda seconds: None)
    out = capsys.readouterr()
    return code, out.out + out.err


def deploy_logs(root, target="personal"):
    return "\n".join(p.read_text() for p in sorted((root / "aws" / "evidence" / target).glob("*/deploy.log")))


def exposed(*texts):
    combined = "\n".join(texts)
    values = {"personal_secret": PERSONAL_SECRET, "ik_secret": IK_SECRET,
              "personal_account": PERSONAL_ACCOUNT, "ik_account": IK_ACCOUNT}
    return [label for label, value in values.items() if value in combined]


# --- Plan mode and local checks ----------------------------------------------------------

def test_plan_mode_makes_no_aws_calls_and_describes_target(deploy_env, fake_aws, capsys):
    code, output = run_deploy(capsys, "--target", "personal")
    assert code == 0, output
    assert "PLAN ONLY" in output
    for expected in ("Target:           personal", f"AWS CLI profile:  {PERSONAL_PROFILE}",
                     "Region:           us-east-1", "CLAIMSENSE_JWT_SECRET_PERSONAL (value never shown)",
                     "layer:LambdaAdapterLayerX86:30"):
        assert expected in output
    assert fake_aws.calls() == []
    assert exposed(output) == []


def test_target_is_required(deploy_env, capsys):
    with pytest.raises(SystemExit):
        deploy.main([])


def test_invalid_target_name_is_rejected(deploy_env, fake_aws, capsys):
    code, output = run_deploy(capsys, "--target", "Personal Account")
    assert code == 2 and fake_aws.calls() == []


def test_plan_reports_missing_secret_and_unconfigured_profile(deploy_env, fake_aws, capsys, monkeypatch):
    monkeypatch.delenv("CLAIMSENSE_JWT_SECRET_PERSONAL")
    code, output = run_deploy(capsys, "--target", "personal", "--profile", "claimsense-unknown")
    assert code == 1
    assert "CLAIMSENSE_JWT_SECRET_PERSONAL is not set" in output
    assert "profile 'claimsense-unknown' is not configured" in output
    assert fake_aws.calls() == []
    assert not (deploy_env["root"] / ".env").exists()


def test_same_secret_for_two_targets_is_refused_before_any_aws_call(deploy_env, fake_aws, capsys, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET_IK", PERSONAL_SECRET)
    code, output = run_deploy(capsys, "--target", "personal", "--apply")
    assert code == 1 and "CLAIMSENSE_JWT_SECRET_IK" in output
    assert fake_aws.calls() == []
    assert exposed(output) == []


# --- Identity check and confirmation --------------------------------------------------

def test_wrong_confirmation_cancels_after_identity_check_only(deploy_env, fake_aws, capsys):
    code, output = run_deploy(capsys, "--target", "personal", "--apply", confirm=lambda prompt: "0000")
    assert code == 1 and "Cancelled" in output
    assert fake_aws.operations() == ["sts get-caller-identity"]
    assert "account ********9012" in output and exposed(output) == []


def test_non_interactive_confirmation(deploy_env, fake_aws, capsys):
    def never_prompt(prompt):
        raise AssertionError("prompted")
    code, output = run_deploy(capsys, "--target", "personal", "--apply", "--confirm-account", "9012",
                              confirm=never_prompt)
    assert code == 0, output


def test_root_credentials_are_refused(deploy_env, fake_aws, capsys):
    fake_aws.set_state({"caller_arn": f"arn:aws:iam::{PERSONAL_ACCOUNT}:root"})
    code, output = run_deploy(capsys, "--target", "personal", "--apply",
                              confirm=lambda prompt: pytest.fail("must not ask"))
    assert code == 1 and "root user" in output
    assert fake_aws.operations() == ["sts get-caller-identity"]


def test_unexpected_account_is_refused(deploy_env, fake_aws, capsys):
    (deploy_env["root"] / "target_settings" / "personal.json").write_text(
        json.dumps({"expected_account_id": "999999999999"}))
    code, output = run_deploy(capsys, "--target", "personal", "--apply",
                              confirm=lambda prompt: pytest.fail("must not ask"))
    assert code == 1 and "expects ********9999" in output
    assert fake_aws.operations() == ["sts get-caller-identity"]


def test_shell_credentials_cannot_redirect_the_deploy(deploy_env, fake_aws, capsys, monkeypatch):
    for key, value in {"AWS_ACCESS_KEY_ID": "AKIAOTHERACCOUNT", "AWS_SECRET_ACCESS_KEY": "x",
                       "AWS_SESSION_TOKEN": "y", "AWS_PROFILE": "someone-else",
                       "AWS_DEFAULT_REGION": "eu-west-1", "AWS_REGION": "eu-west-1"}.items():
        monkeypatch.setenv(key, value)

    assert run_deploy(capsys, "--target", "personal", "--apply")[0] == 0

    for names in fake_aws.env_names():
        assert not {"AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE",
                    "AWS_REGION", "AWS_DEFAULT_REGION"} & set(names)
    for call in fake_aws.calls():
        assert call[call.index("--profile") + 1] == PERSONAL_PROFILE
        assert call[call.index("--region") + 1] == "us-east-1"


# --- Deployment -------------------------------------------------------------------------

def test_first_deployment_creates_everything_securely(deploy_env, fake_aws, capsys):
    code, output = run_deploy(capsys, "--target", "personal", "--apply")
    assert code == 0, output
    state = fake_aws.state()

    assert state["ssm"]["/claimsense/mcp/jwt-secret"]["type"] == "SecureString"
    assert (state["ssm"]["/claimsense/mcp/jwt-secret"]["value"] == PERSONAL_SECRET) is True
    assert state["put_parameter_file_modes"] == ["0o600"]
    put_call = next(c for c in fake_aws.calls() if c[:2] == ["ssm", "put-parameter"])
    assert not Path(put_call[put_call.index("--cli-input-json") + 1].removeprefix("file://")).exists()

    assert state["attached"]["claimsense-mcp-lambda"] == [deploy.BASIC_EXECUTION_POLICY]
    inline = state["inline"]["claimsense-mcp-lambda/claimsense-mcp-read-jwt-secret"]["Statement"][0]
    assert inline["Action"] == "ssm:GetParameter"
    assert inline["Resource"] == f"arn:aws:ssm:us-east-1:{PERSONAL_ACCOUNT}:parameter/claimsense/mcp/jwt-secret"
    assert state["log_groups"]["/aws/lambda/claimsense-mcp"] == 90

    function = state["functions"]["claimsense-mcp"]
    assert (function["--runtime"], function["--handler"], function["--architectures"]) == (
        "python3.12", "run.sh", "x86_64")
    assert function["--layers"] == deploy.web_adapter_layer("us-east-1")
    env = function["environment"]
    assert env["AWS_LAMBDA_EXEC_WRAPPER"] == "/opt/bootstrap"
    assert env["CLAIMSENSE_JWT_SECRET_SSM_PARAM"] == "/claimsense/mcp/jwt-secret"
    assert env["CLAIMSENSE_ACCESS_AUDIT_SINK"] == "stdout"
    assert env["CLAIMSENSE_MCP_ALLOWED_HOSTS"] == "9012abcxyz.lambda-url.us-east-1.on.aws"
    assert "CLAIMSENSE_JWT_SECRET" not in env

    assert state["concurrency"]["claimsense-mcp"] == 5
    assert state["policies"]["claimsense-mcp"] == list(deploy.URL_PERMISSION_SIDS)
    url_permission = next(c for c in fake_aws.calls() if "lambda:InvokeFunctionUrl" in c)
    invoke_permission = next(c for c in fake_aws.calls() if "lambda:InvokeFunction" in c)
    assert "--function-url-auth-type" in url_permission and "--invoked-via-function-url" in invoke_permission

    assert (PERSONAL_SECRET in json.dumps(fake_aws.calls())) is False  # never on a command line
    assert exposed(output, deploy_logs(deploy_env["root"])) == []     # account masked, secret absent


def test_rerun_is_idempotent(deploy_env, fake_aws, capsys):
    assert run_deploy(capsys, "--target", "personal", "--apply")[0] == 0
    first_count = len(fake_aws.calls())

    code, output = run_deploy(capsys, "--target", "personal", "--apply")
    assert code == 0, output
    second = [" ".join(c[:2]) for c in fake_aws.calls()[first_count:]]
    for creating in ("ssm put-parameter", "iam create-role", "logs create-log-group", "lambda create-function",
                     "lambda create-function-url-config", "lambda add-permission"):
        assert creating not in second
    assert "lambda update-function-code" in second
    assert "8. MCP Host allowlist: already" in output


def test_region_is_configurable(deploy_env, fake_aws, capsys):
    code, output = run_deploy(capsys, "--target", "personal", "--region", "eu-west-1", "--apply")
    assert code == 0, output
    state = fake_aws.state()
    assert state["functions"]["claimsense-mcp"]["--layers"] == deploy.web_adapter_layer("eu-west-1")
    assert ":eu-west-1:" in state["inline"]["claimsense-mcp-lambda/claimsense-mcp-read-jwt-secret"][
        "Statement"][0]["Resource"]
    assert state["urls"]["claimsense-mcp"].endswith(".eu-west-1.on.aws/")
    assert all(c[c.index("--region") + 1] == "eu-west-1" for c in fake_aws.calls())


def test_two_accounts_stay_isolated(deploy_env, fake_aws, capsys):
    """Deploying the same ZIP to 'personal' then 'ik' uses separate accounts,
    separate secrets and separate evidence - nothing is copied across."""
    assert run_deploy(capsys, "--target", "personal", "--apply")[0] == 0
    personal_after_first = fake_aws.state(PERSONAL_PROFILE)

    code, output = run_deploy(capsys, "--target", "ik", "--apply", confirm=lambda prompt: IK_ACCOUNT[-4:])
    assert code == 0, output

    assert fake_aws.state(PERSONAL_PROFILE) == personal_after_first  # untouched by the ik deploy
    ik = fake_aws.state(IK_PROFILE)
    personal_value = personal_after_first["ssm"]["/claimsense/mcp/jwt-secret"]["value"]
    ik_value = ik["ssm"]["/claimsense/mcp/jwt-secret"]["value"]
    assert (personal_value == PERSONAL_SECRET, ik_value == IK_SECRET, personal_value == ik_value) == (
        True, True, False)
    assert ik["inline"]["claimsense-mcp-lambda/claimsense-mcp-read-jwt-secret"]["Statement"][0][
        "Resource"].split(":")[4] == IK_ACCOUNT
    assert ik["urls"]["claimsense-mcp"].startswith("https://4321")
    assert {c[c.index("--profile") + 1] for c in fake_aws.calls()} == {PERSONAL_PROFILE, IK_PROFILE}

    evidence_root = deploy_env["root"] / "aws" / "evidence"
    assert sorted(p.name for p in evidence_root.iterdir()) == ["ik", "personal"]
    assert exposed(deploy_logs(deploy_env["root"], "ik"), output) == []


def test_new_role_propagation_delay_is_retried(deploy_env, fake_aws, capsys):
    fake_aws.set_state({"fail_once": {"lambda create-function": [
        "InvalidParameterValueException", "The role defined for the function cannot be assumed by Lambda."]}})
    code, output = run_deploy(capsys, "--target", "personal", "--apply")
    assert code == 0, output
    assert fake_aws.operations().count("lambda create-function") == 2


# --- Existing secret, refusals and limits -------------------------------------------------

def test_existing_different_secret_is_never_overwritten(deploy_env, fake_aws, capsys):
    other = "a-different-existing-secret-" + "q" * 30
    fake_aws.set_state({"ssm": {"/claimsense/mcp/jwt-secret": {"type": "SecureString", "value": other}}})

    code, output = run_deploy(capsys, "--target", "personal", "--apply")

    assert code == 1 and "differs from CLAIMSENSE_JWT_SECRET_PERSONAL" in output
    assert (fake_aws.state()["ssm"]["/claimsense/mcp/jwt-secret"]["value"] == other) is True
    assert "ssm put-parameter" not in fake_aws.operations()
    assert not any(op.startswith(("iam ", "lambda create")) for op in fake_aws.operations())
    assert exposed(output) == [] and (other in output) is False


def test_existing_matching_secret_is_kept(deploy_env, fake_aws, capsys):
    fake_aws.set_state({"ssm": {"/claimsense/mcp/jwt-secret": {"type": "SecureString", "value": PERSONAL_SECRET}}})
    code, output = run_deploy(capsys, "--target", "personal", "--apply")
    assert code == 0 and "matches the target's secret" in output
    assert "ssm put-parameter" not in fake_aws.operations()


def test_plaintext_string_parameter_is_refused(deploy_env, fake_aws, capsys):
    fake_aws.set_state({"ssm": {"/claimsense/mcp/jwt-secret": {"type": "String", "value": PERSONAL_SECRET}}})
    code, output = run_deploy(capsys, "--target", "personal", "--apply")
    assert code == 1 and "not SecureString" in output


def test_access_denied_stops_and_is_recorded_as_evidence(deploy_env, fake_aws, capsys):
    denial = ("User: arn:aws:sts::123456789012:assumed-role/Lab/dev is not authorized to perform: "
              "lambda:CreateFunction")
    fake_aws.set_state({"fail": {"lambda create-function": ["AccessDeniedException", denial]}})

    code, output = run_deploy(capsys, "--target", "personal", "--apply")
    log = deploy_logs(deploy_env["root"])

    assert code == 1
    assert "STOPPED: AccessDeniedException" in log and "lambda:CreateFunction" in log
    assert "lambda create-function-url-config" not in fake_aws.operations()
    assert (PERSONAL_SECRET in output + log) is False


def _assert_stopped_before_public_url(fake_aws, deploy_env):
    operations = fake_aws.operations()
    assert "lambda create-function-url-config" not in operations
    assert "lambda add-permission" not in operations
    assert "claimsense-mcp" not in fake_aws.state().get("urls", {})
    assert "STOPPED" in deploy_logs(deploy_env["root"])


def test_concurrency_quota_refusal_stops_before_public_url(deploy_env, fake_aws, capsys):
    fake_aws.set_state({"fail": {"lambda put-function-concurrency": [
        "InvalidParameterValueException",
        "Specified ReservedConcurrentExecutions for function decreases account's "
        "UnreservedConcurrentExecution below its minimum value of [10]."]}})
    code, output = run_deploy(capsys, "--target", "personal", "--apply")
    assert code == 1
    assert "Stopped BEFORE creating the public Function URL" in output
    assert "minimum value of [10]" in deploy_logs(deploy_env["root"])  # exact AWS reason recorded
    _assert_stopped_before_public_url(fake_aws, deploy_env)


def test_any_other_concurrency_refusal_also_stops_before_public_url(deploy_env, fake_aws, capsys):
    fake_aws.set_state({"fail": {"lambda put-function-concurrency": [
        "AccessDeniedException", "not authorized to perform: lambda:PutFunctionConcurrency"]}})
    code, output = run_deploy(capsys, "--target", "personal", "--apply")
    assert code == 1 and "AccessDeniedException" in output
    _assert_stopped_before_public_url(fake_aws, deploy_env)


def test_concurrency_readback_mismatch_stops_before_public_url(deploy_env, fake_aws, capsys):
    fake_aws.set_state({"concurrency_readback": None})
    code, output = run_deploy(capsys, "--target", "personal", "--apply")
    assert code == 1 and f"reads back as None, expected {deploy.RESERVED_CONCURRENCY}" in output
    _assert_stopped_before_public_url(fake_aws, deploy_env)


def test_there_is_no_concurrency_bypass_option(deploy_env, capsys):
    with pytest.raises(SystemExit):
        deploy.main(["--target", "personal", "--apply", "--allow-without-concurrency-cap"])
    assert "allow_without" not in Path(deploy.__file__).read_text()


def test_concurrency_is_verified_before_the_url_is_created(deploy_env, fake_aws, capsys):
    assert run_deploy(capsys, "--target", "personal", "--apply")[0] == 0
    operations = fake_aws.operations()
    assert operations.index("lambda put-function-concurrency") < operations.index("lambda get-function-concurrency") \
        < operations.index("lambda create-function-url-config")
    assert fake_aws.state()["concurrency"]["claimsense-mcp"] == 5


def test_missing_aws_cli_is_reported(deploy_env, capsys, monkeypatch, tmp_path):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    code, output = run_deploy(capsys, "--target", "personal", "--apply")
    assert code == 1 and "AWS CLI" in output


def test_size_estimate_includes_adapter_layer():
    assert deploy.unzipped_size_with_layer(87 * 2**20, 5 * 2**20) == 112 * 2**20


def test_real_build_fits_with_layer_headroom():
    zip_path = build.DEFAULT_OUTPUT / build.ZIP_NAME
    if not zip_path.exists():
        pytest.skip("no local build")
    report = build.verify_zip(zip_path)
    assert deploy.unzipped_size_with_layer(report["uncompressed_bytes"], 20 * 2**20) <= \
        build.MAX_UNZIPPED_INCL_LAYERS


# --- Deployer IAM policy -------------------------------------------------------------------

POLICY_FILE = ROOT / "aws" / "iam" / "claimsense-deployer-policy.json"
ACTION_OVERRIDES = {"sts get-caller-identity": None, "lambda wait": "lambda:GetFunction",
                    "lambda get-layer-version-by-arn": "lambda:GetLayerVersion"}


def _iam_action(operation):
    if operation in ACTION_OVERRIDES:
        return ACTION_OVERRIDES[operation]
    service, op = operation.split()
    return f"{service}:{''.join(part.capitalize() for part in op.split('-'))}"


def test_deployer_policy_covers_every_call_and_has_no_account_ids(deploy_env, fake_aws, capsys):
    assert run_deploy(capsys, "--target", "personal", "--apply")[0] == 0
    assert evidence.main(["--target", "personal"]) == 0

    policy = json.loads(POLICY_FILE.read_text())
    allowed = {action for statement in policy["Statement"]
               for action in ([statement["Action"]] if isinstance(statement["Action"], str) else statement["Action"])}
    needed = {_iam_action(op) for op in fake_aws.operations()} - {None}
    needed |= {"iam:PassRole"}  # required by CreateFunction / UpdateFunctionConfiguration with --role
    assert needed - allowed == set()

    account_ids = set(re.findall(r"\b\d{12}\b", POLICY_FILE.read_text()))
    assert account_ids == {"753240598075"}  # only AWS's public Web Adapter layer publisher


# --- Evidence ------------------------------------------------------------------------------

def test_sanitize_function_config_redacts_unknown_values():
    config = {"FunctionName": "f", "Environment": {"Variables": {
        "CLAIMSENSE_JWT_SECRET_SSM_PARAM": "/p", "OTHER_SETTING": "value-x", "CLAIMSENSE_JWT_SECRET": "s"}}}
    result = evidence.sanitize_function_config(config)
    assert result["Environment"]["CLAIMSENSE_JWT_SECRET_SSM_PARAM"] == "/p"
    assert result["Environment"]["OTHER_SETTING"] == "<redacted>"
    assert result["Environment"]["CLAIMSENSE_JWT_SECRET"] == "<redacted>"
    assert result["PlaintextJwtSecretInEnvironment"] is True


def _record(request_id, tool, user="bob", result="allowed"):
    return {"message": json.dumps({"event": "mcp_call", "request_id": request_id, "tool": tool, "user_id": user,
                                   "resource_id": "CLM-2024-2019", "result": result,
                                   "contract_version": "claimsense-mcp-1.0"})}


def test_summarize_ac6():
    complete = [_record("b", tool) for tool in evidence.MCP_TOOLS]
    assert evidence.summarize_ac6(complete, "b", "a")["ac6_pass"] is True
    assert evidence.summarize_ac6(complete[:2], "b", "a")["ac6_pass"] is False
    assert evidence.summarize_ac6(complete + [_record("a", "get_claim", "alice", "denied")], "b", "a")[
        "ac6_pass"] is False


def test_configuration_evidence_is_read_only_masked_and_per_target(deploy_env, fake_aws, capsys):
    assert run_deploy(capsys, "--target", "personal", "--apply")[0] == 0
    before = len(fake_aws.calls())

    assert evidence.main(["--target", "personal"]) == 0

    evidence_ops = fake_aws.operations()[before:]
    assert all(op.split()[1].startswith(("get-", "list-", "describe-")) for op in evidence_ops), evidence_ops
    [config_file] = (deploy_env["root"] / "aws" / "evidence" / "personal").glob("*/configuration.json")
    text = config_file.read_text()
    config = json.loads(text)
    assert (config["target"], config["profile"], config["region"]) == ("personal", PERSONAL_PROFILE, "us-east-1")
    assert config["function"]["PlaintextJwtSecretInEnvironment"] is False
    assert config["log_group"] == [{"Name": "/aws/lambda/claimsense-mcp", "RetentionDays": 90}]
    assert exposed(text) == []


def test_evidence_refuses_unexpected_account(deploy_env, fake_aws, capsys):
    (deploy_env["root"] / "target_settings" / "personal.json").write_text(
        json.dumps({"expected_account_id": "999999999999"}))
    assert evidence.main(["--target", "personal"]) == 1
    assert fake_aws.operations() == ["sts get-caller-identity"]


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_ac5_ac6_evidence_uses_only_the_targets_secret_and_credentials(
        deploy_env, fake_aws, api_env, monkeypatch, tmp_path):
    """The deployed Lambda is replaced by the same HTTP app on localhost signed
    with the TARGET's secret; the fake CloudWatch returns its stdout audit lines."""
    target_secret = api_env["jwt_secret"]
    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET_PERSONAL", target_secret)
    (deploy_env["root"] / "target_settings" / "personal.json").write_text(
        json.dumps({"credentials_file": os.environ["CLAIMSENSE_CREDENTIALS_FILE"]}))
    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET", "a-different-local-dev-secret-" + "d" * 30)
    monkeypatch.setenv("CLAIMSENSE_CREDENTIALS_FILE", str(tmp_path / "wrong_credentials.json"))

    port = _free_port()
    server_out = tmp_path / "mcp_stdout.log"
    env = {k: v for k, v in os.environ.items() if k not in ("CLAIMSENSE_ACCESS_AUDIT_FILE", "CLAIMSENSE_MCP_URL")}
    env.update({"CLAIMSENSE_JWT_SECRET": target_secret, "CLAIMSENSE_ACCESS_AUDIT_SINK": "stdout",
                "CLAIMSENSE_MCP_ALLOWED_HOSTS": f"127.0.0.1:{port}"})
    with open(server_out, "w") as out:
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "mcp_server.http_app:app",
                                   "--host", "127.0.0.1", "--port", str(port)],
                                  cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                assert server.poll() is None and time.monotonic() < deadline, "server did not start"
                time.sleep(0.1)

        monkeypatch.setenv("FAKE_AWS_LOG_EVENTS", str(server_out))
        fake_aws.set_state({"urls": {"claimsense-mcp": f"http://127.0.0.1:{port}/"},
                            "functions": {"claimsense-mcp": {}}})

        def prompt(text):
            return next(pw for user, pw in api_env["passwords"].items() if f"for {user}:" in text)

        code = evidence.main(["--target", "personal", "--ac5-ac6"], prompt=prompt)
    finally:
        server.terminate()
        server.wait(timeout=10)

    [result_file] = (deploy_env["root"] / "aws" / "evidence" / "personal").glob("*/ac5_ac6.json")
    result = json.loads(result_file.read_text())
    assert code == 0
    assert (result["ac5"]["alice"]["status"], result["ac5"]["bob"]["status"]) == (403, 200)
    assert result["ac6"]["ac6_pass"] is True
    assert result["log_scan"]["findings"] == 0
    # The process environment is restored afterwards.
    assert "CLAIMSENSE_MCP_URL" not in os.environ
    assert os.environ["CLAIMSENSE_CREDENTIALS_FILE"] == str(tmp_path / "wrong_credentials.json")
    assert (os.environ["CLAIMSENSE_JWT_SECRET"] == target_secret) is False
    evidence_text = "\n".join(p.read_text() for p in result_file.parent.iterdir())
    assert [u for u, pw in api_env["passwords"].items() if pw in evidence_text] == []
    assert "eyJ" not in evidence_text and (target_secret in evidence_text) is False



def test_reserved_concurrency_is_five_and_still_a_hard_cap(deploy_env, fake_aws, capsys):
    """Step 5.9: the cap rose from 2 to 5 (a third concurrent MCP session was throttled
    in the live load test). It stays a fixed, verified cap - never unbounded."""
    assert deploy.RESERVED_CONCURRENCY == 5
    code, output = run_deploy(capsys, "--target", "personal")          # plan only
    assert code == 0 and "Reserved concurrency 5" in output
    code, _ = run_deploy(capsys, "--target", "personal", "--apply")
    assert code == 0
    assert fake_aws.state()["concurrency"]["claimsense-mcp"] == 5
    assert "6. Reserved concurrency: set to 5 (verified)" in deploy_logs(deploy_env["root"])
