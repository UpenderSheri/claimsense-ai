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

---

# Addendum: container image rollback and roll-forward (Step 11.5, 2026-12-05/06)

**Purpose.** The drill above showed a *configuration* rollback. The SoW
architecture says the gated container image is "what gets rolled back", so a
**container-image rollback** was rehearsed separately on the live service,
then rolled forward to the final release.
**Images:**
- **Final release:** `sha256:1b310ba5…`, CI gate run #31, built from commit
  `cc9aa7f`.
- **Previous gated release:** `sha256:a097adf9…`, run #17, commit `93cf175`.

## Sequence

| Step | Change | Result |
|---|---|---|
| Deployment (3b) | `a097adf9…` → `1b310ba5…`, with the Step 11.5 settings and the task role `claimadvisor-ecs-task` | Completed in **584 s** (evidence timeline). Verified. bob's Administration screen worked; alice got 403 on the admin endpoint and saw no usage. bob changed the quota 100 → 90 in the UI, confirmed independently in SSM |
| **Rollback (3c)** | `1b310ba5…` → `a097adf9…`, re-applying the saved pre-Step-11.5 container configuration (image, environment, secrets, command) | **Exit 0, verified.** Details below |
| Roll-forward (3d) | `a097adf9…` → `1b310ba5…`, the configuration verified in 3b | Deployment completed. Authenticated checks passed in a separate read-only verification (see "Evidence limitations") |
| Restore | quota 90 → 100 in bob's Administration screen | Confirmed independently in SSM |

## Rollback results (3c)

Timed from the update request:

| Measure | Seconds |
|---|---|
| Deployment completed (new ECS service deployment SUCCESSFUL) | **599.2** |
| Service recovery (configuration, routing, both domains, TLS, previous console) | **612.2** |
| Authenticated functional recovery | **634.8** |
| Functional recovery, excluding operator password entry | **617.9** |

Rollback report values (Step 3c evidence, `report-masked.json`):
- exit status `0`, verdict **ROLLED BACK AND VERIFIED**;
- running image digest
  `sha256:a097adf9deb1893b4ebce6ceaf1342d17faed965665922f9d6ee13d03ba17038`;
- task role retained `True` (`claimadvisor-ecs-task`);
- persistent SSM quota `90`.

Verified after the rollback:
- **Image:** `a097adf9…`, in both the active task definition and the running
  task.
- **Configuration:** the container configuration equals the pre-Step-11.5
  snapshot. The only difference is the **retained task role** (see
  "Evidence limitations").
- **Application:** quota back to the original **25** (old application `/me`).
  alice: her own claim 200, another adjuster's claim 403. The old application
  has no administration endpoint.
- **Routing and certificates:**
  - the listener certificates and three-host routing rule are unchanged;
  - target groups and health checks are unchanged, and the target group
    serving traffic is healthy;
  - A2's configuration equals the snapshot.
- **SSM:** the quota parameter **stayed 90**. The previous image doesn't read
  it.
- **Monitoring:** Lambda concurrency 5; all five CloudWatch alarms OK.
- **Evidence:** checksums verified.

## Roll-forward results (3d)

- **Deployment:** completed in **624 s** (ECS service deployment SUCCESSFUL on
  `1b310ba5…`).
- **Persisted setting:** the final application read the stored quota of
  **90** from SSM rather than its deployment default of 100, which proves the
  administrator's setting survives redeployments. The quota was then restored
  to 100 through bob's UI and confirmed in SSM.
- **Authorization after roll-forward:** alice's own claim 200, another
  adjuster's claim 403, the admin endpoint 403; bob's admin endpoint 200.
- **Monitoring:** all five CloudWatch alarms OK.

## Evidence limitations (stated as found)

- **Roll-forward timing:** CloudShell disconnected **before the roll-forward
  script's authenticated checks**. Those checks passed afterwards in a
  separate read-only verification
  (`claimadvisor-recovery3d-20261206T004213092424Z`). **The exact
  authenticated recovery time for the roll-forward is therefore not
  available.** Only the 624 s deployment time is measured.
- **Console label in the roll-forward runs:** the roll-forward run and the
  recovery verification log their console check as "previous console
  version verified". The wording was reused from the rollback script, so
  these runs don't show which console version was served.
  - The 3b deployment did verify the new console (`c3499d58ba30`).
  - A separate **current-state** check on 2026-12-06 at 14:37 UTC (public
    HTTPS) found both domains serving the final release's console
    (`app.js?v=c3499d58ba30`, health 200). That's today's state, not a
    measurement of the roll-forward.
- **Evidence checksums:** the rollback evidence and the separate recovery
  verification passed their checksums. The roll-forward run ended at the
  disconnect, so its own final report and checksum step aren't claimed.
- **Task role on rollback, the known infrastructure difference:** the
  rollback evidence records the task role as **retained**:
  `task_role_retained: True`, `task_role: claimadvisor-ecs-task`. An Express
  update can't remove a task role by leaving it out, so the rolled-back
  service kept it.
  - This is the **one known difference** from the pre-Step-11.5
    configuration, which had no task role.
  - It's accepted as harmless: the previous image makes no AWS calls, and the
    role can only read or write the one non-secret quota parameter (permissions
    boundary plus one inline policy).
  - The rollback check accepted only this exact role; any other role would
    have failed it.
- **Where the evidence lives:** the owner's CloudShell. Sanitised copies are
  added to the repository only after review (`docs/evidence/`).

## What the two exercises show together (AC-8)

| AC-8 element | Evidence |
|---|---|
| Error shown on the dashboard | Step 11 drill: 5XX, error rate, Lambda throttles and `WorkflowError` on the `claimadvisor` dashboard; alarms A3 (128 s), A4 (129 s) and A1 (569 s) |
| Rollback completed | Step 11 configuration rollback (verified at 573 s), and the Step 11.5 **container-image rollback** (verified, 599.2 s deployment, 617.9 s functional recovery excluding password entry) |
| Report filed | This report and addendum |

The image rollback was a planned rehearsal. It wasn't the response to the
drilled Lambda fault, which was resolved by the configuration rollback. Both
were exercised on the live service on the same day.

## Additional lessons

1. **An image rollback restores the configuration only if you send it.** An
   Express update keeps what you don't send. So the rollback re-applied the
   complete saved container configuration and checked it against the snapshot.
2. **Settings outlive images.** The SSM-backed quota persisted through
   rollback and roll-forward, and the old image simply ignored it. Settings
   should stay backward compatible with the previous release.
3. **Deployments take about 10 minutes on Express** (599–624 s here), so
   recovery-time targets must allow for this. The configuration rollback was
   faster (573 s, including detection).
4. **Long operator sessions are fragile.** CloudShell disconnected twice
   (Step 11 alarm monitoring and the 3d authenticated checks). Scripts should
   record each verified milestone as it happens, and a read-only verification
   script should be ready.
