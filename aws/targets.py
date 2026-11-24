"""Deployment targets: which AWS account/profile/region a deploy goes to.

A *target* is a short name such as "personal" or "ik". Everything
account-specific lives here or in local, git-ignored files - never in the
application code, the Lambda ZIP, or the deploy logic:

    profile             AWS CLI profile        default: claimsense-<target>
    region              AWS region             default: us-east-1
    expected_account_id 12-digit account ID    optional; deploy refuses any other account
    credentials_file    demo password hashes   default: secrets/demo_credentials.<target>.json
    JWT secret          env/.env variable      CLAIMSENSE_JWT_SECRET_<TARGET> (one per target)

Optional overrides go in aws/target_settings/<target>.json (git-ignored; see
aws/target_settings/example.json). Account IDs, role ARNs, Function URLs and SSM
parameter ARNs are always discovered from AWS at run time.

Isolation rules:
- AWS calls use ONLY the target's profile and region: credential variables
  from the shell (AWS_ACCESS_KEY_ID, AWS_PROFILE, ...) are removed from the
  CLI's environment so they can never redirect a deploy to another account.
- Each target has its own JWT secret; a deploy refuses if it equals another
  target's secret. Secrets are never copied between targets.
"""

import configparser
import hmac
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TARGETS_DIR = PROJECT_ROOT / "aws" / "target_settings"
DEFAULT_REGION = "us-east-1"
SECRET_PREFIX = "CLAIMSENSE_JWT_SECRET_"
MIN_SECRET_BYTES = 32

_TARGET_NAME = re.compile(r"[a-z][a-z0-9-]{1,30}")
_REGION = re.compile(r"[a-z]{2}(-gov)?-[a-z]+-\d")
_ACCOUNT_ID = re.compile(r"\d{12}")
_ALLOWED_KEYS = {"profile", "region", "expected_account_id", "credentials_file"}

# Shell variables that could silently select other credentials/accounts.
AWS_IDENTITY_VARIABLES = (
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_SECURITY_TOKEN",
    "AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION",
    "AWS_ROLE_ARN", "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_ROLE_SESSION_NAME",
)


class TargetError(ValueError):
    """Invalid or unsafe target configuration. Messages never contain secret values."""


@dataclass(frozen=True)
class Target:
    name: str
    profile: str
    region: str
    expected_account_id: str | None
    credentials_file: Path

    @property
    def secret_variable(self) -> str:
        return SECRET_PREFIX + self.name.upper().replace("-", "_")


def load_target(name: str, profile: str | None = None, region: str | None = None,
                targets_dir: Path | None = None) -> Target:
    if not name or not _TARGET_NAME.fullmatch(name):
        raise TargetError("Target names are 2-31 characters: lowercase letters, digits and '-', "
                          "starting with a letter (e.g. personal, ik).")
    data = {}
    config_file = (targets_dir or TARGETS_DIR) / f"{name}.json"
    if config_file.is_file():
        data = json.loads(config_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or set(data) - _ALLOWED_KEYS:
            raise TargetError(f"{config_file.name}: allowed keys are {sorted(_ALLOWED_KEYS)}.")

    resolved_region = region or data.get("region") or DEFAULT_REGION
    if not _REGION.fullmatch(resolved_region):
        raise TargetError(f"Invalid AWS region: {resolved_region}")

    expected = data.get("expected_account_id")
    if expected is not None and not (isinstance(expected, str) and _ACCOUNT_ID.fullmatch(expected)):
        raise TargetError("expected_account_id must be a 12-digit string.")

    credentials = Path(data.get("credentials_file") or f"secrets/demo_credentials.{name}.json")
    return Target(
        name=name,
        profile=profile or data.get("profile") or f"claimsense-{name}",
        region=resolved_region,
        expected_account_id=expected,
        credentials_file=credentials if credentials.is_absolute() else PROJECT_ROOT / credentials,
    )


def isolated_aws_environment(environ=None) -> dict:
    """Environment for the AWS CLI with all shell-level identity overrides removed."""
    env = dict(os.environ if environ is None else environ)
    for key in AWS_IDENTITY_VARIABLES:
        env.pop(key, None)
    env["AWS_PAGER"] = ""
    return env


def profile_is_configured(profile: str, environ=None) -> bool:
    """True if the profile exists in the local AWS config/credentials files.
    Reads section names only - never values. Makes no AWS call."""
    environ = os.environ if environ is None else environ
    config_path = Path(environ.get("AWS_CONFIG_FILE", Path.home() / ".aws" / "config"))
    credentials_path = Path(environ.get("AWS_SHARED_CREDENTIALS_FILE", Path.home() / ".aws" / "credentials"))
    sections = set()
    for path in (config_path, credentials_path):
        if path.is_file():
            parser = configparser.RawConfigParser()
            parser.read(path)
            sections.update(parser.sections())
    return profile in sections or f"profile {profile}" in sections


def _secret_variables(env_file: Path) -> dict:
    """All CLAIMSENSE_JWT_SECRET_<TARGET> values from .env and the environment (env wins)."""
    values = {}
    if env_file.is_file():
        from dotenv import dotenv_values
        values.update({k: v for k, v in dotenv_values(env_file).items() if k.startswith(SECRET_PREFIX) and v})
    values.update({k: v for k, v in os.environ.items() if k.startswith(SECRET_PREFIX) and v})
    return values


def target_jwt_secret(target: Target, env_file: Path | None = None) -> str:
    """The target's own JWT secret. Refuses missing, short, or reused secrets.
    Error messages name variables only, never values."""
    env_file = env_file or PROJECT_ROOT / ".env"
    secrets = _secret_variables(env_file)
    value = secrets.get(target.secret_variable)
    if not value or len(value.encode("utf-8")) < MIN_SECRET_BYTES:
        raise TargetError(f"{target.secret_variable} is not set (environment or .env) or is shorter than "
                          f"{MIN_SECRET_BYTES} bytes. Each target needs its own secret; see aws/DEPLOYMENT.md.")
    reused = sorted(name for name, other in secrets.items()
                    if name != target.secret_variable and hmac.compare_digest(other.encode(), value.encode()))
    if reused:
        raise TargetError(f"{target.secret_variable} has the same value as {', '.join(reused)}. "
                          "Each AWS account must have its own JWT secret.")
    return value


def mask_account(account: str | None) -> str:
    return "********" + account[-4:] if account and len(account) >= 4 else "****"


def mask_arn(arn: str, account: str) -> str:
    return arn.replace(account, mask_account(account)) if account else arn
