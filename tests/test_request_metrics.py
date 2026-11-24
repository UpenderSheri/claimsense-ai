"""Step 8B-3: request metrics (SoW observability: "is it healthy" - error rate, latency).

Each request writes one JSON line to the "claimsense.request" logger:
event, timestamp, request_id, method, path, status, duration_ms.
Workflow audit records carry duration_ms.
"""

import json
import logging
import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from services.access_audit import log_access_event

AC5_URL = "/claims/CLM-2024-2019/recommendation"  # alice denied, bob allowed
REQUEST_LOG_FIELDS = {"event", "timestamp", "request_id", "method", "path", "status", "duration_ms"}
FAKE_RESULT = {"claim_id": "CLM-2024-2019", "recommendation": "NEEDS_REVIEW",
               "decision_source": "DETERMINISTIC_FALLBACK"}


class _ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


@pytest.fixture
def request_log():
    """Capture the JSON lines written to the claimsense.request logger."""
    logger = logging.getLogger("claimsense.request")
    handler = _ListHandler()
    logger.addHandler(handler)
    yield handler
    logger.removeHandler(handler)


def parsed(handler):
    return [json.loads(line) for line in handler.lines]


def only_record(handler, response):
    [record] = [r for r in parsed(handler) if r["request_id"] == response.headers["X-Request-ID"]]
    assert set(record) == REQUEST_LOG_FIELDS
    assert record["event"] == "http_request"
    assert isinstance(record["duration_ms"], float) and record["duration_ms"] >= 0
    return record


# --- Successful, denied and error requests --------------------------------------

def test_successful_requests_logged(client, login, request_log, audit_records):
    health = client.get("/health")
    record = only_record(request_log, health)
    assert (record["method"], record["path"], record["status"]) == ("GET", "/health", 200)

    with patch("api.main.run_claim_workflow", return_value=FAKE_RESULT):
        response = client.post(AC5_URL, headers=login("bob"))

    record = only_record(request_log, response)
    assert (record["method"], record["path"], record["status"]) == ("POST", AC5_URL, 200)

    [workflow] = [r for r in audit_records() if r["event"] == "workflow"]
    assert workflow["result"] == "success"
    assert isinstance(workflow["duration_ms"], float) and workflow["duration_ms"] >= 0


def test_denied_requests_logged(client, login, request_log):
    with patch("api.main.run_claim_workflow") as workflow:
        forbidden = client.post(AC5_URL, headers=login("alice"))
        unauthenticated = client.post(AC5_URL)
    workflow.assert_not_called()

    assert only_record(request_log, forbidden)["status"] == 403
    assert only_record(request_log, unauthenticated)["status"] == 401


def test_handled_workflow_error_logged_with_duration(client, login, request_log, audit_records):
    with patch("api.main.run_claim_workflow", side_effect=RuntimeError("boom")):
        response = client.post(AC5_URL, headers=login("bob"))

    assert response.status_code == 500
    assert only_record(request_log, response)["status"] == 500

    [workflow] = [r for r in audit_records() if r["event"] == "workflow"]
    assert workflow["result"] == "error"
    assert workflow["duration_ms"] >= 0


def test_unhandled_exception_still_logged_as_500(api_env, login, request_log):
    from api.main import app

    unsafe_client = TestClient(app, raise_server_exceptions=False)
    with patch("api.main.check_claim_access", side_effect=RuntimeError("unexpected")):
        response = unsafe_client.post(AC5_URL, headers=login("bob"))

    assert response.status_code == 500
    [record] = [r for r in parsed(request_log) if r["path"] == AC5_URL]
    assert record["status"] == 500


def test_workflow_duration_reflects_real_elapsed_time(client, login, audit_records):
    def slow_workflow(claim_id):
        time.sleep(0.05)
        return FAKE_RESULT

    with patch("api.main.run_claim_workflow", side_effect=slow_workflow):
        client.post(AC5_URL, headers=login("bob"))

    [workflow] = [r for r in audit_records() if r["event"] == "workflow"]
    assert workflow["duration_ms"] >= 50


# --- Error rate and latency can be computed from the log ------------------------

def test_error_rate_and_latency_computable_from_request_log(client, login, request_log):
    bob, alice = login("bob"), login("alice")
    request_log.lines.clear()  # measure only the five requests below

    client.get("/health")                                    # 200
    with patch("api.main.run_claim_workflow", return_value=FAKE_RESULT):
        client.post(AC5_URL, headers=bob)                    # 200
    client.post(AC5_URL)                                     # 401
    client.post(AC5_URL, headers=alice)                      # 403
    with patch("api.main.run_claim_workflow", side_effect=RuntimeError("boom")):
        client.post(AC5_URL, headers=bob)                    # 500

    records = parsed(request_log)
    statuses = sorted(r["status"] for r in records)
    durations = sorted(r["duration_ms"] for r in records)

    assert statuses == [200, 200, 401, 403, 500]
    assert len({r["request_id"] for r in records}) == 5

    server_error_rate = sum(s >= 500 for s in statuses) / len(statuses)
    client_error_rate = sum(400 <= s < 500 for s in statuses) / len(statuses)
    p95_ms = durations[min(len(durations) - 1, round(0.95 * (len(durations) - 1)))]

    assert server_error_rate == pytest.approx(0.2)
    assert client_error_rate == pytest.approx(0.4)
    assert 0 <= p95_ms == max(durations)


# --- No sensitive data in the request log --------------------------------------

def test_request_log_contains_no_secrets_or_query_strings(client, api_env, login, request_log):
    headers = login("bob")
    token = headers["Authorization"].split()[1]
    with patch("api.main.run_claim_workflow", return_value=FAKE_RESULT):
        client.post(f"{AC5_URL}?token=query-secret-value", headers=headers)
    client.post("/token", data={"username": "bob", "password": "WrongPassword-123!"})

    text = "\n".join(request_log.lines)
    assert all(set(r) == REQUEST_LOG_FIELDS for r in parsed(request_log))
    for secret in [token, "query-secret-value", "WrongPassword-123!",
                   api_env["jwt_secret"], *api_env["passwords"].values()]:
        assert secret not in text
    assert "Bearer" not in text and "eyJ" not in text
    for content in FAKE_RESULT.values():
        if content != "CLM-2024-2019":  # claim id appears in the path, by design
            assert content not in text


@pytest.mark.parametrize("bad", [-1, "12", True])
def test_audit_duration_must_be_non_negative_number(tmp_path, monkeypatch, bad):
    monkeypatch.setenv("CLAIMSENSE_ACCESS_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    with pytest.raises(ValueError):
        log_access_event("workflow", action="run_claim_workflow", result="success", duration_ms=bad)
