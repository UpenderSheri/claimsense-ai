"""Step 9C-2: JWT secret loader for Lambda (SSM SecureString). Mocks only - no AWS.

Assertions never put the secret value in an assert expression or message.
"""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from mcp_server.lambda_secrets import SSM_PARAM_ENV, SecretLoadError, load_jwt_secret_if_configured
from services.auth import JWT_SECRET_ENV

ROOT = Path(__file__).resolve().parents[1]
PARAM = "/claimsense/mcp/jwt-secret"
SECRET = "ssm-loaded-secret-" + "k" * 40


class FakeSSM:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response, error, []

    def get_parameter(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


class FakeClientError(Exception):
    """Shaped like botocore.exceptions.ClientError."""

    def __init__(self, code, message):
        super().__init__(message)
        self.response = {"Error": {"Code": code, "Message": message}}


def secure_string(value=SECRET, type_="SecureString"):
    return {"Parameter": {"Name": PARAM, "Type": type_, "Value": value, "Version": 1}}


@pytest.fixture
def lambda_env(monkeypatch):
    monkeypatch.delenv(JWT_SECRET_ENV, raising=False)
    monkeypatch.setenv(SSM_PARAM_ENV, PARAM)
    yield monkeypatch
    os.environ.pop(JWT_SECRET_ENV, None)


def secret_was_exposed(capsys, caplog, *texts):
    out = capsys.readouterr()
    combined = out.out + out.err + caplog.text + " ".join(texts)
    return SECRET in combined


def test_not_configured_is_a_no_op(monkeypatch):
    monkeypatch.delenv(SSM_PARAM_ENV, raising=False)
    monkeypatch.setenv(JWT_SECRET_ENV, "local-secret-" + "x" * 32)
    fake = FakeSSM(secure_string())

    assert load_jwt_secret_if_configured(fake) is False
    assert fake.calls == []
    assert os.environ[JWT_SECRET_ENV] == "local-secret-" + "x" * 32  # local behaviour unchanged


def test_successful_retrieval_sets_secret_in_memory_only(lambda_env, capsys, caplog):
    fake = FakeSSM(secure_string())
    caplog.set_level(logging.DEBUG)

    assert load_jwt_secret_if_configured(fake) is True

    assert fake.calls == [{"Name": PARAM, "WithDecryption": True}]
    assert (os.environ.get(JWT_SECRET_ENV) == SECRET) is True
    assert secret_was_exposed(capsys, caplog) is False  # nothing printed or logged


@pytest.mark.parametrize("code", ["ParameterNotFound", "AccessDeniedException",
                                  "KMSAccessDeniedException", "ThrottlingException"])
def test_aws_errors_fail_closed(lambda_env, capsys, caplog, code):
    fake = FakeSSM(error=FakeClientError(code, f"details mentioning {SECRET}"))

    with pytest.raises(SecretLoadError) as error:
        load_jwt_secret_if_configured(fake)

    assert code in str(error.value)
    assert JWT_SECRET_ENV not in os.environ
    assert error.value.__cause__ is None and error.value.__suppress_context__ is True
    assert secret_was_exposed(capsys, caplog, str(error.value)) is False


def test_unexpected_errors_report_only_the_type(lambda_env, capsys, caplog):
    fake = FakeSSM(error=ConnectionError(f"endpoint unreachable {SECRET}"))
    with pytest.raises(SecretLoadError) as error:
        load_jwt_secret_if_configured(fake)
    assert "ConnectionError" in str(error.value)
    assert secret_was_exposed(capsys, caplog, str(error.value)) is False


@pytest.mark.parametrize("response", [
    None,
    {},
    {"Parameter": None},
    {"Parameter": {"Type": "SecureString"}},                # no Value
    secure_string(value=12345),                              # not a string
    secure_string(value=""),                                 # empty
    secure_string(value="too-short"),                        # < 32 bytes
    secure_string(type_="String"),                           # not encrypted
    secure_string(type_="StringList"),
], ids=["none", "empty", "null-parameter", "no-value", "non-string", "empty-value",
        "too-short", "plain-string", "string-list"])
def test_malformed_responses_fail_closed(lambda_env, capsys, caplog, response):
    with pytest.raises(SecretLoadError) as error:
        load_jwt_secret_if_configured(FakeSSM(response))
    assert JWT_SECRET_ENV not in os.environ
    assert secret_was_exposed(capsys, caplog, str(error.value)) is False


def test_plaintext_secret_alongside_ssm_is_rejected(lambda_env):
    lambda_env.setenv(JWT_SECRET_ENV, "plaintext-secret-" + "p" * 32)
    fake = FakeSSM(secure_string())
    with pytest.raises(SecretLoadError):
        load_jwt_secret_if_configured(fake)
    assert fake.calls == []


def test_missing_boto3_fails_closed(lambda_env):
    lambda_env.setitem(sys.modules, "boto3", None)  # import boto3 -> ImportError
    with pytest.raises(SecretLoadError) as error:
        load_jwt_secret_if_configured()
    assert "boto3" in str(error.value)


def _import_http_app(extra_env, prelude=""):
    env = {k: v for k, v in os.environ.items() if k not in (JWT_SECRET_ENV, SSM_PARAM_ENV)}
    env.update(extra_env)
    code = f"{prelude}import mcp_server.http_app"
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)


def test_http_app_refuses_to_start_when_ssm_load_fails():
    result = _import_http_app({SSM_PARAM_ENV: PARAM}, prelude="import sys; sys.modules['boto3'] = None; ")
    assert result.returncode != 0
    assert "SecretLoadError" in result.stderr


def test_http_app_starts_locally_without_ssm():
    result = _import_http_app({JWT_SECRET_ENV: "local-secret-" + "x" * 32})
    assert result.returncode == 0, result.stderr[-300:]


def test_stdio_server_does_not_use_ssm_loader():
    source = (ROOT / "mcp_server" / "server.py").read_text()
    assert "lambda_secrets" not in source
