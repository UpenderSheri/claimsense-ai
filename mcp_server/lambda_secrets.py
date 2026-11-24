"""Load the JWT signing secret from AWS SSM Parameter Store (Lambda only).

Active only when CLAIMSENSE_JWT_SECRET_SSM_PARAM names a parameter, which is
how the Lambda function is configured. Locally (stdio or HTTP) that variable
is unset and nothing changes: the secret comes from CLAIMSENSE_JWT_SECRET.

Rules (SoW §6: secrets in SSM SecureString, never in code, image or logs):
- get_parameter(Name=..., WithDecryption=True); the parameter must be a
  SecureString and at least MIN_SECRET_BYTES long.
- The value is kept in this process's memory only (os.environ of the running
  process, read by services.auth). It is never printed, logged, or put in an
  error message.
- Fail closed: any problem raises SecretLoadError, so the HTTP app does not
  start and the Lambda serves no requests.
- If CLAIMSENSE_JWT_SECRET is also set while SSM is configured, that is
  rejected: a plaintext secret in the function configuration is not allowed.
"""

import os

from services.auth import JWT_SECRET_ENV, MIN_SECRET_BYTES

SSM_PARAM_ENV = "CLAIMSENSE_JWT_SECRET_SSM_PARAM"


class SecretLoadError(RuntimeError):
    """The JWT secret could not be loaded. Messages never contain the value."""


def _error_code(error: Exception) -> str:
    """AWS error code (e.g. AccessDeniedException) or the exception type."""
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        code = response.get("Error", {}).get("Code")
        if isinstance(code, str) and code:
            return code
    return type(error).__name__


def _default_ssm_client():
    try:
        import boto3  # provided by the AWS Lambda Python runtime
    except ImportError as error:
        raise SecretLoadError("boto3 is not available to read the JWT secret from SSM.") from None
    return boto3.client("ssm")


def load_jwt_secret_if_configured(ssm_client=None) -> bool:
    """Load the secret from SSM when configured. Returns True if loaded.

    ssm_client is injectable for tests; by default a boto3 SSM client is used.
    """
    parameter_name = os.environ.get(SSM_PARAM_ENV, "").strip()
    if not parameter_name:
        return False  # not on Lambda: local behaviour unchanged

    if os.environ.get(JWT_SECRET_ENV):
        raise SecretLoadError(
            f"Both {SSM_PARAM_ENV} and {JWT_SECRET_ENV} are set; refusing a plaintext secret on Lambda."
        )

    client = ssm_client if ssm_client is not None else _default_ssm_client()
    try:
        response = client.get_parameter(Name=parameter_name, WithDecryption=True)
    except Exception as error:  # botocore ClientError, network errors, ...
        raise SecretLoadError(f"Could not read the JWT secret from SSM ({_error_code(error)}).") from None

    parameter = response.get("Parameter") if isinstance(response, dict) else None
    if not isinstance(parameter, dict):
        raise SecretLoadError("Malformed SSM response: no Parameter.")
    if parameter.get("Type") != "SecureString":
        raise SecretLoadError("The JWT secret parameter must be a SecureString.")
    value = parameter.get("Value")
    if not isinstance(value, str) or len(value.encode("utf-8")) < MIN_SECRET_BYTES:
        raise SecretLoadError(f"The JWT secret from SSM is missing or shorter than {MIN_SECRET_BYTES} bytes.")

    os.environ[JWT_SECRET_ENV] = value  # in-memory, this process only
    return True
