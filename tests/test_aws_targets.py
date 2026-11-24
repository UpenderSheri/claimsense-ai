"""AWS account portability: deployment targets, profiles and per-target secrets.

Offline only. Assertions compare labels/booleans, never secret values.
"""

import json
from pathlib import Path

import pytest

from aws import targets
from aws.targets import (
    TargetError,
    isolated_aws_environment,
    load_target,
    mask_account,
    mask_arn,
    profile_is_configured,
    target_jwt_secret,
)

SECRET_A = "target-secret-personal-" + "a" * 32
SECRET_B = "target-secret-ik-" + "b" * 32


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """No real .env, target files or CLAIMSENSE_JWT_SECRET_* values leak into these tests."""
    monkeypatch.setattr(targets, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(targets, "TARGETS_DIR", tmp_path / "target_settings")
    (tmp_path / "target_settings").mkdir()
    for key in list(__import__("os").environ):
        if key.startswith(targets.SECRET_PREFIX):
            monkeypatch.delenv(key)
    return tmp_path


def test_defaults_follow_naming_convention(isolated):
    target = load_target("personal")
    assert (target.profile, target.region, target.expected_account_id) == ("claimsense-personal", "us-east-1", None)
    assert target.secret_variable == "CLAIMSENSE_JWT_SECRET_PERSONAL"
    assert target.credentials_file == isolated / "secrets" / "demo_credentials.personal.json"
    assert load_target("ik-lab").secret_variable == "CLAIMSENSE_JWT_SECRET_IK_LAB"


def test_settings_file_and_overrides(isolated):
    (isolated / "target_settings" / "ik.json").write_text(json.dumps(
        {"profile": "nuvepro-lab", "region": "us-west-2", "expected_account_id": "210987654321"}))
    target = load_target("ik")
    assert (target.profile, target.region, target.expected_account_id) == ("nuvepro-lab", "us-west-2",
                                                                           "210987654321")
    overridden = load_target("ik", profile="other-profile", region="eu-west-1")
    assert (overridden.profile, overridden.region) == ("other-profile", "eu-west-1")


@pytest.mark.parametrize("content, message", [
    ({"profile": "x", "secret": "nope"}, "allowed keys"),
    ({"expected_account_id": "1234"}, "12-digit"),
    ({"expected_account_id": 123456789012}, "12-digit"),
    ({"region": "moon-base-1x"}, "Invalid AWS region"),
])
def test_invalid_settings_are_rejected(isolated, content, message):
    (isolated / "target_settings" / "bad.json").write_text(json.dumps(content))
    with pytest.raises(TargetError, match=message):
        load_target("bad")


@pytest.mark.parametrize("name", ["", "Personal", "1ik", "a", "ik lab", "../etc", "x" * 40])
def test_invalid_target_names(isolated, name):
    with pytest.raises(TargetError):
        load_target(name)


def test_example_settings_file_is_valid():
    example = Path(targets.__file__).parent / "target_settings" / "example.json"
    data = json.loads(example.read_text())
    assert set(data) <= {"profile", "region", "expected_account_id", "credentials_file"}
    assert data["expected_account_id"] is None  # no real account ID committed


def test_isolated_environment_strips_shell_credentials():
    env = isolated_aws_environment({
        "AWS_ACCESS_KEY_ID": "k", "AWS_SECRET_ACCESS_KEY": "s", "AWS_SESSION_TOKEN": "t",
        "AWS_PROFILE": "other", "AWS_DEFAULT_PROFILE": "other", "AWS_REGION": "eu-west-1",
        "AWS_DEFAULT_REGION": "eu-west-1", "AWS_CONFIG_FILE": "/c", "PATH": "/bin"})
    assert sorted(k for k in env if k.startswith("AWS_")) == ["AWS_CONFIG_FILE", "AWS_PAGER"]
    assert env["PATH"] == "/bin"


def test_profile_detection_reads_section_names_only(tmp_path):
    config = tmp_path / "config"
    credentials = tmp_path / "credentials"
    config.write_text("[profile claimsense-personal]\nsso_session = x\n[default]\nregion = us-east-1\n")
    credentials.write_text("[claimsense-ik]\naws_access_key_id = SHOULD-NOT-MATTER\n")
    env = {"AWS_CONFIG_FILE": str(config), "AWS_SHARED_CREDENTIALS_FILE": str(credentials)}

    assert profile_is_configured("claimsense-personal", env) is True
    assert profile_is_configured("claimsense-ik", env) is True
    assert profile_is_configured("claimsense-other", env) is False
    assert profile_is_configured("x", {"AWS_CONFIG_FILE": str(tmp_path / "missing")}) is False


def test_target_secret_comes_only_from_its_own_variable(isolated, monkeypatch):
    target = load_target("personal")
    with pytest.raises(TargetError, match="CLAIMSENSE_JWT_SECRET_PERSONAL is not set"):
        target_jwt_secret(target)

    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET", SECRET_A)  # the generic local secret is NOT used
    with pytest.raises(TargetError):
        target_jwt_secret(target)

    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET_PERSONAL", "short")
    with pytest.raises(TargetError, match="shorter than"):
        target_jwt_secret(target)

    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET_PERSONAL", SECRET_A)
    assert (target_jwt_secret(target) == SECRET_A) is True


def test_env_file_is_read_without_modification(isolated):
    env_file = isolated / ".env"
    env_file.write_text(f"CLAIMSENSE_JWT_SECRET_PERSONAL={SECRET_A}\nOTHER=1\n")
    before = env_file.read_bytes()
    assert (target_jwt_secret(load_target("personal")) == SECRET_A) is True
    assert env_file.read_bytes() == before


def test_reused_secret_across_targets_is_refused_by_name_only(isolated, monkeypatch):
    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET_PERSONAL", SECRET_A)
    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET_IK", SECRET_A)
    with pytest.raises(TargetError) as error:
        target_jwt_secret(load_target("ik"))
    assert "CLAIMSENSE_JWT_SECRET_PERSONAL" in str(error.value)
    assert (SECRET_A in str(error.value)) is False

    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET_IK", SECRET_B)
    assert (target_jwt_secret(load_target("ik")) == SECRET_B) is True


def test_masking():
    assert mask_account("123456789012") == "********9012"
    assert mask_arn("arn:aws:sts::123456789012:assumed-role/R/dev", "123456789012") == \
        "arn:aws:sts::********9012:assumed-role/R/dev"
