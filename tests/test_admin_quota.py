"""Step 11.5: administrator quota settings, hidden usage, persistent storage and MCP timing.

Offline: the SSM client is a fake (no AWS call, no boto3 needed), the MCP
server is the real stdio server, and no model is called.
"""

import asyncio
import json
from unittest.mock import patch

import pytest

from mcp_client import client as mcp_client
from services import quota, quota_settings
from services.request_context import request_context

ALICE_CLAIM, DAVID_CLAIM = "CLM-2024-1800", "CLM-2024-2019"
PARAMETER = "/claimsense/app/daily-recommendation-quota"


@pytest.fixture
def admins(monkeypatch):
    def set_admins(value: str):
        monkeypatch.setenv("CLAIMSENSE_ADMIN_USERS", value)
    return set_admins


def config_records(audit_records):
    return [r for r in audit_records() if r["event"] == "configuration"]


# --- Administrator authorization (server side, separate from claims RBAC) -------------

@pytest.mark.parametrize("method, body", [("GET", None), ("PUT", {"daily_limit": 5})])
def test_non_administrators_are_refused_and_audited(client, login, audit_records, admins, method, body):
    admins("bob")
    response = client.request(method, "/admin/quota", headers=login("alice"), json=body)
    assert response.status_code == 403 and response.json() == {"detail": "Administrator access required."}
    assert response.headers["Cache-Control"] == "no-store"
    denied = [r for r in audit_records() if r["reason_code"] == "not_administrator"]
    assert [(r["user_id"], r["result"]) for r in denied] == [("alice", "denied")]
    assert quota.daily_limit() == 100 and config_records(audit_records) == []


def test_without_an_allowlist_nobody_is_an_administrator(client, login):
    for user in ("alice", "bob", "carol", "david", "eve"):
        assert client.get("/admin/quota", headers=login(user)).status_code == 403
        assert client.get("/me", headers=login(user)).json()["is_admin"] is False


def test_admin_endpoints_require_a_valid_token(client):
    assert client.get("/admin/quota").status_code == 401
    assert client.put("/admin/quota", json={"daily_limit": 5}, headers={"Authorization": "Bearer x"}).status_code == 401


def test_administrator_permission_grants_no_claim_access(client, login, admins):
    admins("alice")                                     # alice is an adjuster with 6 claims
    alice = login("alice")
    assert client.get("/admin/quota", headers=alice).status_code == 200
    assert client.get(f"/claims/{DAVID_CLAIM}", headers=alice).status_code == 403
    assert len(client.get("/claims", headers=alice).json()["claims"]) == 6


# --- Viewing and changing the limit ------------------------------------------------------

def test_administrator_sees_the_limit_and_everyones_usage(client, login, admins):
    admins("bob")
    with patch("api.main.run_claim_workflow", return_value={"claim_id": ALICE_CLAIM}):
        assert client.post(f"/claims/{ALICE_CLAIM}/recommendation", headers=login("alice")).status_code == 200
    view = client.get("/admin/quota", headers=login("bob")).json()
    assert (view["daily_limit"], view["setting_status"], view["source"], view["storage"], view["max_limit"]) == (
        100, "deployment", "deployment", "memory", 100)
    assert view["scope"] == "per user, per UTC day"
    usage = {u["user_id"]: u["used_today"] for u in view["usage"]}
    assert usage == {"alice": 1, "bob": 0, "carol": 0, "david": 0, "eve": 0}
    me = client.get("/me", headers=login("bob")).json()
    assert me["is_admin"] is True and (me["recommendations_today"], me["daily_recommendation_limit"]) == (0, 100)


def test_change_is_applied_enforced_and_audited_with_old_and_new_value(client, login, audit_records, admins):
    admins("bob")
    response = client.put("/admin/quota", headers=login("bob"), json={"daily_limit": 1})
    assert response.status_code == 200, response.text
    assert (response.json()["daily_limit"], response.json()["source"]) == (1, "administrator")
    [record] = config_records(audit_records)
    assert (record["action"], record["user_id"], record["result"], record["old_value"], record["new_value"]) == (
        "admin:quota:update", "bob", "success", "100", "1")
    assert record["timestamp"] and record["resource_id"] == "daily_recommendation_quota"
    alice = login("alice")                              # enforced on the server for a regular user
    with patch("api.main.run_claim_workflow", return_value={"claim_id": ALICE_CLAIM}) as workflow:
        statuses = [client.post(f"/claims/{ALICE_CLAIM}/recommendation", headers=alice).status_code for _ in range(2)]
    assert statuses == [200, 429] and workflow.call_count == 1
    assert "recommendations_today" not in client.get("/me", headers=alice).json()


@pytest.mark.parametrize("body", [{"daily_limit": -1}, {"daily_limit": 101}, {"daily_limit": 1000}, {"daily_limit": "50"},
                                  {"daily_limit": 2.5}, {"daily_limit": True}, {"daily_limit": None}, {},
                                  {"daily_limit": 5, "extra": 1}, [5]])
def test_invalid_limits_are_rejected_and_change_nothing(client, login, audit_records, admins, body):
    admins("bob")
    response = client.put("/admin/quota", headers=login("bob"), json=body)
    assert response.status_code == 422
    assert quota.daily_limit() == 100 and config_records(audit_records) == []


def test_zero_is_allowed_and_stops_all_recommendations(client, login, admins):
    admins("bob")
    assert client.put("/admin/quota", headers=login("bob"), json={"daily_limit": 0}).status_code == 200
    with patch("api.main.run_claim_workflow") as workflow:
        response = client.post(f"/claims/{ALICE_CLAIM}/recommendation", headers=login("alice"))
    assert response.status_code == 429
    assert response.json() == {"detail": "New recommendations are currently disabled by an administrator."}
    workflow.assert_not_called()


def test_the_admin_range_is_0_to_100(client, login, admins):
    admins("bob")
    bob = login("bob")
    assert client.put("/admin/quota", headers=bob, json={"daily_limit": 100}).status_code == 200
    assert client.put("/admin/quota", headers=bob, json={"daily_limit": 101}).status_code == 422
    assert quota_settings.MAX_DAILY_QUOTA == 100 and quota.DEFAULT_DAILY_QUOTA == 100


# --- Persistent storage in SSM (fake client) --------------------------------------------

class FakeSSM:
    """Stands in for the SSM parameter; its value survives a simulated restart."""

    class exceptions:
        class ParameterNotFound(Exception):
            pass

    def __init__(self, value=None, fail_get=False, fail_put=False):
        self.value, self.fail_get, self.fail_put = value, fail_get, fail_put
        self.gets, self.puts = 0, []

    def get_parameter(self, Name):
        self.gets += 1
        assert Name == PARAMETER
        if self.fail_get:
            raise ConnectionError("simulated outage")
        if self.value is None:
            raise self.exceptions.ParameterNotFound()
        return {"Parameter": {"Name": Name, "Value": self.value}}

    def put_parameter(self, **kwargs):
        if self.fail_put:
            raise PermissionError("simulated AccessDenied")
        self.puts.append(kwargs)
        self.value = kwargs["Value"]


@pytest.fixture
def ssm(monkeypatch):
    monkeypatch.setenv(quota_settings.PARAMETER_ENV, PARAMETER)

    def install(fake):
        monkeypatch.setattr(quota_settings, "_ssm", lambda: fake)    # the store outlives restarts
        quota_settings.reset()
        return fake
    return install


def restart():
    """A new process: nothing cached in memory, neither the setting nor the counters."""
    quota.reset()


def test_stored_value_is_used_and_cached(ssm):
    fake = ssm(FakeSSM(value="40"))
    assert [quota.daily_limit() for _ in range(5)] == [40] * 5
    assert fake.gets == 1 and quota.current_limit() == (40, "ok")


@pytest.mark.parametrize("stored", [None, "abc", "101", "5000", "-3", ""])
def test_missing_or_invalid_value_blocks_recommendations_without_fallback(ssm, stored):
    ssm(FakeSSM(value=stored))
    assert quota.current_limit() == (0, "unavailable")       # never the deployment value of 100


def test_never_read_successfully_blocks_recommendations(ssm):
    ssm(FakeSSM(fail_get=True))
    assert quota.current_limit() == (0, "unavailable")


def test_transient_failure_keeps_the_last_valid_value_for_at_most_15_minutes(ssm):
    fake = ssm(FakeSSM(value="40"))
    assert quota_settings.read(now=1000.0) == (40, "ok")
    fake.fail_get = True
    assert quota_settings.read(now=1000.0 + 61) == (40, "stale")
    gets = fake.gets
    assert quota_settings.read(now=1000.0 + 65) == (40, "stale") and fake.gets == gets   # retry waits 10 s
    assert quota_settings.read(now=1000.0 + 72) == (40, "stale") and fake.gets == gets + 1
    assert quota_settings.read(now=1000.0 + 15 * 60) == (40, "stale")
    assert quota_settings.read(now=1000.0 + 15 * 60 + 11) == (None, "unavailable")      # too stale: blocked
    fake.fail_get = False
    assert quota_settings.read(now=1000.0 + 15 * 60 + 22) == (40, "ok")                 # recovers by itself


def test_an_invalid_value_read_later_blocks_at_once(ssm):
    fake = ssm(FakeSSM(value="40"))
    assert quota_settings.read(now=0.0) == (40, "ok")
    fake.value = "banana"
    assert quota_settings.read(now=61.0) == (None, "unavailable")


def test_sign_in_and_claim_reading_work_while_recommendations_are_blocked(client, login, audit_records, ssm):
    ssm(FakeSSM(fail_get=True))
    alice = login("alice")                                    # sign-in works
    assert client.get("/claims", headers=alice).status_code == 200
    assert client.get(f"/claims/{ALICE_CLAIM}", headers=alice).status_code == 200
    assert client.get("/me", headers=alice).status_code == 200
    with patch("api.main.run_claim_workflow") as workflow:
        response = client.post(f"/claims/{ALICE_CLAIM}/recommendation", headers=alice)
    assert response.status_code == 503 and "temporarily unavailable" in response.json()["detail"]
    workflow.assert_not_called()
    assert any(r["reason_code"] == "quota_setting_unavailable" for r in audit_records())


def test_write_goes_to_ssm_as_a_standard_string(client, login, admins, ssm):
    admins("bob")
    fake = ssm(FakeSSM(value="100"))
    response = client.put("/admin/quota", headers=login("bob"), json={"daily_limit": 75})
    assert response.status_code == 200 and response.json()["storage"] == "ssm"
    assert response.json()["setting_status"] == "ok"
    assert fake.puts == [{"Name": PARAMETER, "Value": "75", "Type": "String", "Tier": "Standard", "Overwrite": True}]
    assert quota.daily_limit() == 75


def test_write_failure_returns_503_keeps_the_old_value_and_is_audited(client, login, audit_records, admins, ssm):
    admins("bob")
    ssm(FakeSSM(value="60", fail_put=True))
    response = client.put("/admin/quota", headers=login("bob"), json={"daily_limit": 75})
    assert response.status_code == 503
    assert response.json() == {"detail": "The setting could not be saved. The previous value is still in force."}
    assert quota.daily_limit() == 60
    [record] = config_records(audit_records)
    assert (record["result"], record["reason_code"], record["old_value"], record["new_value"]) == (
        "error", "settings_store_unavailable", "60", "75")
    assert "simulated" not in json.dumps(audit_records())    # error messages are never logged


def test_the_setting_survives_a_restart_but_the_usage_counters_do_not(client, login, admins, ssm):
    admins("bob")
    fake = ssm(FakeSSM(value="100"))
    assert client.put("/admin/quota", headers=login("bob"), json={"daily_limit": 7}).status_code == 200
    with patch("api.main.run_claim_workflow", return_value={"claim_id": ALICE_CLAIM}):
        assert client.post(f"/claims/{ALICE_CLAIM}/recommendation", headers=login("alice")).status_code == 200
    assert quota.usage_today(["alice"]) == {"alice": 1}
    gets = fake.gets
    restart()
    assert quota.current_limit() == (7, "ok") and fake.gets == gets + 1     # read back from SSM
    assert quota.usage_today(["alice"]) == {"alice": 0}                     # documented limitation


# --- The evaluation quota bypass is not reachable from a request --------------------------

def test_no_header_or_parameter_raises_the_quota(client, login, monkeypatch):
    monkeypatch.setenv(quota.QUOTA_ENV, "1")
    alice = login("alice")
    tricks = {"X-Eval-Mode": "1", "CLAIMSENSE_EVAL_MODE": "1", "X-Claimsense-Quota": "1000",
              "X-Eval-Run": "acceptance_150", "X-Forwarded-For": "127.0.0.1"}
    url = f"/claims/{ALICE_CLAIM}/recommendation?eval=1&quota=1000&CLAIMSENSE_DAILY_RECOMMENDATION_QUOTA=1000"
    with patch("api.main.run_claim_workflow", return_value={"claim_id": ALICE_CLAIM}) as workflow:
        statuses = [client.post(url, headers={**alice, **tricks}).status_code for _ in range(3)]
    assert statuses == [200, 429, 429] and workflow.call_count == 1


def test_with_ssm_configured_the_environment_quota_is_ignored(ssm, monkeypatch):
    ssm(FakeSSM(value="5"))
    monkeypatch.setenv(quota.QUOTA_ENV, "100000")
    assert quota.daily_limit() == 5


def test_the_bypass_code_is_not_part_of_the_served_application():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    served = [root / "api" / "main.py", *sorted((root / "services").glob("*.py"))]
    for path in served:
        source = path.read_text(encoding="utf-8")
        assert "claimsense_eval" not in source, path       # the runner is never imported by the app
    for name in ("quota.py", "quota_settings.py"):
        source = (root / "services" / name).read_text(encoding="utf-8")
        for marker in ("fastapi", "starlette", "Request", "headers", "query_params", "cookies"):
            assert marker not in source, (name, marker)      # the limit never comes from request input


# --- Step 11.5 item 5: MCP timing instrumentation ------------------------------------------

def test_claim_read_logs_where_the_time_goes_without_any_data(api_env, monkeypatch):
    from services.auth import create_access_token, get_user
    records = []
    monkeypatch.setattr(mcp_client, "log_mcp_timing", lambda **kw: records.append(kw))
    token = create_access_token(get_user("alice"))
    with request_context("alice", "req-timing", "adjuster", access_token=token):
        asyncio.run(mcp_client.get_claim_data(ALICE_CLAIM))
    [record] = records
    assert (record["operation"], record["transport"], record["outcome"], record["request_id"]) == (
        "get_claim_data", "stdio", "ok", "req-timing")
    assert set(record["tools_ms"]) == {"get_claim", "get_policy", "get_documents"}
    assert record["session_open_ms"] > 0 and record["total_ms"] >= sum(record["tools_ms"].values())
    assert ALICE_CLAIM not in json.dumps(record) and token not in json.dumps(record)
