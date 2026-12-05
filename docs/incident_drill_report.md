# Incident drill report: MCP Lambda outage (Step 11, SoW D7)

**Date:** 2026-12-05 (all times UTC). **Type:** controlled, rehearsed incident
on the live deployment (`claimadvisor.ai`, ECS Express service plus the
`claimsense-mcp` Lambda). **Status:** resolved and verified.
**Audience:** the client, course evaluators and the project owner.

## Summary

The MCP Lambda's reserved concurrency was deliberately set from 5 to 0, so every
MCP call was throttled and authenticated claim reads failed. The monitoring
detected the outage within about 2 minutes (A3 and A4), the error-rate alarm
A1 fired after about 9.5 minutes, and a **configuration rollback** to the
last-known-good value (5) restored service. Recovery was verified functionally
**573 seconds (9 min 33 s)** after the outage started.

## Timeline

| Time (UTC) | T + s | Event |
|---|---|---|
| before 03:06 | | Baseline verified: concurrency 5, all alarms OK, authenticated claim read HTTP 200, both domains healthy |
| 03:06:41 | 0 | **Outage induced:** reserved concurrency 5 → 0 |
| ~03:08:49 | 128 | **A3** `claimadvisor-A3-mcp-lambda-errors` in ALARM (email received) |
| ~03:08:50 | 129 | **A4** `claimadvisor-A4-workflow-errors` in ALARM (email received) |
| ~03:16:10 | 569 | **A1** `claimadvisor-A1-error-rate` in ALARM |
| 03:16:13 | 572 | **Configuration rollback:** reserved concurrency 0 → 5, read back as 5 |
| 03:16:14 | 573 | **Functional recovery verified:** authenticated claim read 200; `claimadvisor.ai` and `www.claimadvisor.ai` health 200 |
| 03:22:26 | 945 | **A4 back to OK**, 373 s after the configuration was restored |
| later | | A1 and A3 return-to-OK times not captured (CloudShell disconnected). Independent check: all five alarms OK (A1–A4 and the Express-managed RollbackAlarm), concurrency 5, both domains healthy |

## Impact

- 91 synthetic claim-read requests were sent during the outage; **all 91
  failed** with HTTP 502 (the API's response when the MCP server is
  unavailable). No requests succeeded during the window.
- Claim, policy and document reads, and recommendations, were unavailable for
  about 9.5 minutes. Sign-in and `/health` stayed up.
- No data was lost or changed; the system has no write tools. Drill traffic
  used one evaluator account and claim reads only (no model calls, no AI cost).

## Root cause (simulated)

A configuration change set the MCP Lambda's reserved concurrency to 0. Lambda
throttled every invocation, the API's MCP client received errors, and the API
returned 502 and logged `workflow` / `error` / `mcp_unavailable` audit records.
The container itself stayed healthy.

## Detection

| Alarm | Signal | Fired | Result |
|---|---|---|---|
| A3 | Lambda errors + throttles ≥ 3 per 5 min | 128 s | Detected; first and most specific signal |
| A4 | `WorkflowError` metric filter ≥ 3 per 5 min | 129 s | Detected; confirms user-facing failures |
| A1 | Load-balancer 5XX rate > 5% (≥ 10 requests), 2 of 3 × 5 min | 569 s | Detected; the SoW's error-rate alarm, slower by design |
| A2 | No healthy target | did not fire | Correct: `/health` doesn't depend on MCP |

The errors were visible on the `claimadvisor` dashboard (5XX, error rate,
Lambda throttles and `WorkflowError` widgets).

## Recovery: configuration rollback, not image rollback

- **Done in this drill:** a **configuration rollback**. The Lambda setting was
  returned to its last-known-good value (reserved concurrency 5) and verified.
  An EventBridge Scheduler safety net (a one-time schedule to restore the value
  automatically) was armed but wasn't needed.
- **Not tested in this drill:** a **container image (deployment) rollback**,
  meaning redeploying the ECS service to a previous gated image. The service
  image was unchanged throughout. This drill doesn't demonstrate it.

## Lessons learned

1. **A3 and A4 are the fast signals** for dependency failures (about 2 min). A1
   is slower (about 9.5 min, within its documented 10–15 minute design range),
   so dependency alarms should stay separate from the error-rate alarm.
2. **`/health` doesn't cover MCP**, so A2 correctly stayed OK. A dependency
   outage relies on A1, A3 and A4.
3. **Interactive tooling:** bash `read` was unreliable in CloudShell (it
   consumed pasted input). The drill used Python `getpass` and a script file
   instead.
4. **Session loss:** CloudShell disconnected during post-recovery alarm
   monitoring (not during the outage). A4's return to OK was recorded
   (03:22:26, 373 s after restoration); A1's and A3's exact times were not.
   Their OK states were confirmed by a later independent check. The armed Scheduler
   safety net covers a disconnect during the outage itself.
5. **Follow-up:** add an image-rollback procedure and rehearsal to the D8
   runbook.

## Evidence and cleanup

- Evidence kept privately by the owner: the drill timeline, alarm history and
  emails (not committed: they contain account identifiers and an email
  address).
- **Preserved:** the dashboard, the four alarms, the SNS topic and the
  timeline.
- **Removed after the drill:** the Scheduler group `claimadvisor-drill`, its
  IAM policy and the role `claimadvisor-drill-scheduler`.
