"""Step 8B-4: sensitive-data log scanner (scripts/scan_logs.py).

Assertions never place a sensitive value in an assert expression or message,
so a failing test cannot print one into CI logs.
"""

import hashlib
import json
import logging
from unittest.mock import MagicMock, patch

import jwt
import pytest

from scripts import scan_logs
from services.auth import hash_password

with open(scan_logs.DATA_FILE, encoding="utf-8") as _file:
    DATA = json.load(_file)
CLAIM = next(c for c in DATA["claims"] if c["claim_id"] == "CLM-2024-2019")
POLICY = next(p for p in DATA["policies"] if p["policy_id"] == CLAIM["policy_id"])
CLAIM_ID = CLAIM["claim_id"]
KNOWN_PASSWORD = "Demo-Password-For-Scan-Test-42"
CLEAN_LINE = json.dumps({"event": "authorization", "user_id": "bob", "resource_id": CLAIM_ID,
                         "result": "allowed", "reason": "Senior adjusters may read every claim."})


def planted_values(jwt_secret):
    """(category, ref, value) for one deliberately inserted value per category."""
    return [
        ("holder_name", CLAIM_ID, CLAIM["holder"]),
        ("holder_name", CLAIM_ID, POLICY["holder_first"].upper()),
        ("holder_name", CLAIM_ID, f"spoke with Mr. {POLICY['holder_last']} today"),
        ("vin", CLAIM_ID, CLAIM["vehicle_vin"]),
        ("claim_content", CLAIM_ID, CLAIM["incident_description"]),
        ("jwt", None, jwt.encode({"sub": "bob"}, "k" * 32, algorithm="HS256")),
        ("jwt", None, jwt.encode({"sub": "bob"}, None, algorithm="none")),
        ("bearer_token", None, "Authorization: Bearer abcdefghijklmnop"),
        ("argon2_hash", None, hash_password("irrelevant")),
        ("openai_key", None, "sk-" + "a1B2" * 6),
        ("jwt_secret", None, jwt_secret),
        ("known_secret", None, KNOWN_PASSWORD),
    ]


@pytest.fixture
def scan_env(tmp_path, monkeypatch):
    secret = "scan-test-jwt-secret-" + "x" * 24
    monkeypatch.setenv("CLAIMSENSE_JWT_SECRET", secret)
    secrets_file = tmp_path / "known_secrets.txt"
    secrets_file.write_text(KNOWN_PASSWORD + "\n", encoding="utf-8")
    return {"tmp": tmp_path, "jwt_secret": secret, "secrets_file": secrets_file}


def write_log(path, lines):
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def scan(path, extra=()):
    return scan_logs.scan_file(path, scan_logs.load_rules(DATA, list(extra)))


# --- Detection ------------------------------------------------------------------

@pytest.mark.parametrize("index", range(12), ids=lambda i: f"case{i}")
def test_each_planted_value_is_detected(scan_env, index):
    category, ref, value = planted_values(scan_env["jwt_secret"])[index]
    log = write_log(scan_env["tmp"] / "planted.jsonl",
                    [CLEAN_LINE, json.dumps({"reason": value}), CLEAN_LINE])

    findings = scan(log, [KNOWN_PASSWORD])

    found = {(f.line_number, f.category, f.ref) for f in findings if f.category == category}
    assert (2, category, ref) in found, f"category {category} not detected on line 2"
    assert all(f.line_number == 2 for f in findings), "clean lines flagged"


def test_name_fragments_inside_other_words_are_not_flagged(scan_env):
    first, last = POLICY["holder_first"], POLICY["holder_last"]
    log = write_log(scan_env["tmp"] / "fragments.log",
                    [f"x{first.lower()}chi and {last.lower()}ville overflow"])
    assert [f.category for f in scan(log)] == []


# --- Clean logs from a real flow pass --------------------------------------------

class _ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def test_logs_from_real_api_flow_are_clean(client, api_env, login):
    request_logger = logging.getLogger("claimsense.request")
    handler = _ListHandler()
    request_logger.addHandler(handler)
    try:
        alice, bob = login("alice"), login("bob")
        client.post("/token", data={"username": "bob", "password": "WrongPassword-123!"})
        client.post("/claims/CLM-2024-2019/recommendation",
                    headers={"Authorization": "Bearer not-a-real-token"})
        extracted = MagicMock()
        extracted.incident_date = None
        with (
            patch("claimsense_agents.run_claim_workflow.Runner.run_sync") as runner,
            patch("claimsense_agents.run_claim_workflow.search_policy"),
        ):
            runner.return_value.final_output = extracted
            assert client.post("/claims/CLM-2024-2019/recommendation", headers=alice).status_code == 403
            assert client.post("/claims/CLM-2024-2019/recommendation", headers=bob).status_code == 200
    finally:
        request_logger.removeHandler(handler)

    tmp = api_env["access_audit_path"].parent
    request_log = write_log(tmp / "request.log", handler.lines)
    logs = [api_env["access_audit_path"], tmp / "claim_audit.jsonl", request_log]
    assert all(p.is_file() and p.stat().st_size for p in logs)

    secrets = list(api_env["passwords"].values())
    findings = [f for path in logs for f in scan(path, secrets)]
    assert [(f.category, f.ref) for f in findings] == []


# --- Output, exit codes, read-only and error safety -----------------------------

def test_main_reports_without_printing_values(scan_env, capsys):
    planted = planted_values(scan_env["jwt_secret"])
    log = write_log(scan_env["tmp"] / "all.jsonl",
                    [json.dumps({"reason": value}) for _, _, value in planted])

    code = scan_logs.main([str(log), "--known-secrets-file", str(scan_env["secrets_file"])])
    output = capsys.readouterr()
    text = (output.out + output.err).lower()

    assert code == 1
    leaked = [category for category, _, value in planted if value.lower() in text]
    assert leaked == [], "sensitive values printed"
    for category in {c for c, _, _ in planted}:
        assert category in text


def test_exit_codes(scan_env, capsys):
    clean = write_log(scan_env["tmp"] / "clean.jsonl", [CLEAN_LINE])
    assert scan_logs.main([str(clean)]) == 0
    assert scan_logs.main([str(scan_env["tmp"] / "missing.log")]) == 2


def test_missing_default_logs_are_skipped(scan_env, monkeypatch, capsys):
    monkeypatch.setattr(scan_logs, "DEFAULT_LOGS", [scan_env["tmp"] / "nope.jsonl"])
    assert scan_logs.main([]) == 0
    assert "Skipped" in capsys.readouterr().err


def test_scanner_is_read_only(scan_env):
    log = write_log(scan_env["tmp"] / "keep.jsonl", [CLEAN_LINE, json.dumps({"reason": CLAIM["holder"]})])
    before = (hashlib.sha256(log.read_bytes()).hexdigest(), log.stat().st_mtime_ns, log.stat().st_size)

    assert scan_logs.main([str(log)]) == 1

    after = (hashlib.sha256(log.read_bytes()).hexdigest(), log.stat().st_mtime_ns, log.stat().st_size)
    assert before == after


def test_errors_never_print_values(scan_env, monkeypatch, capsys):
    secret = scan_env["jwt_secret"]

    def explode(*args, **kwargs):
        raise ValueError(f"boom {secret}")

    monkeypatch.setattr(scan_logs, "scan_file", explode)
    log = write_log(scan_env["tmp"] / "x.jsonl", [CLEAN_LINE])

    assert scan_logs.main([str(log)]) == 2
    output = capsys.readouterr()
    printed = output.out + output.err
    assert "ValueError" in printed
    assert (secret in printed) is False, "exception message printed"
