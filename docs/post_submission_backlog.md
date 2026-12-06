# Step 11.5: application improvements (implementation plan and status)

**Status: complete and deployed (2026-12-06).** Items 1–4 and the item 5
instrumentation are live in release `cc9aa7f` (image `sha256:1b310ba5…`,
CI gate run #31). The image-rollback rehearsal and roll-forward were done,
and the application code is now frozen. Records:
- `aws/DEPLOYMENT.md` (Step 11.5 deployment record);
- `docs/incident_drill_report.md` (addendum);
- `docs/performance_report.md`;
- `docs/known_limitations.md`.
**Audience:** the project owner and reviewers.

## 1. Recommendation quota

- **Per user, per UTC day:** one application-wide limit applied to each user
  separately, not a shared pool. Counters are keyed by (user, date).
- **Default 100.** Enforcement is unchanged: a refusal comes before any MCP,
  RAG or model call and is audited.
  - Over the limit: 429.
  - Limit 0 (disabled): 429 "New recommendations are currently disabled by an
    administrator".
  - Setting unreadable: 503.
- **OpenAI cost:** the live evaluations cost about $0.12–0.17 per 150
  recommendations, about $0.001 each (model-assisted cases cost more,
  rule-decided ones nothing). The worst case at 100 per user: 5 accounts × 100
  = 500 a day ≈ **$0.50–1.00 a day**, which would be about $15–30 a month only
  if every account used its full quota every day. Expected grading use is a few
  dollars. The OpenAI key's own limit ($5 a month, recorded in
  `aws/DEPLOYMENT.md`) is the hard backstop: beyond it, recommendations fail
  rather than overspend.

## 2. Usage hidden from regular users

`/me` returns `is_admin`, and the usage fields only for administrators. The
console shows the usage line only to them. Every user's quota is still
enforced on the server.

## 3. Administrator screen and persistent setting

| Aspect | Design |
|---|---|
| Who | `CLAIMSENSE_ADMIN_USERS` (comma-separated); the deployment sets `bob`. If unset, nobody is an administrator (fail closed) |
| Separation | `services/admin.py` grants **no** claim access. Claims stay under `services/rbac.py`, unchanged (tested with alice as admin: david's claim is still 403) |
| API | `GET /admin/quota` returns the limit, setting status, storage and today's usage per account. `PUT /admin/quota` takes `{"daily_limit": n}`: a strict integer **0–100**, no extra fields. A non-admin gets 403, audited as `not_administrator` |
| Audit | Event `configuration`, action `admin:quota:update`, recording the administrator, timestamp, old value, new value and result (success or error) |
| Console | **Administration** (admins only): the limit and its status, a usage table, a validated number field, and success or error messages |
| Storage | SSM `/claimsense/app/daily-recommendation-quota`: a Standard-tier String, initial value 100, not secret |

**Read policy when SSM is configured** (`services/quota_settings.py`; never
fails open):

| Situation | Effect |
|---|---|
| Valid value read (0–100) | Used and re-read every 60 s |
| Nothing valid read yet: SSM unreachable, parameter missing or invalid | New recommendations **blocked** (503). There is **no fallback** to 100 |
| A read fails after a valid value was read | The last valid value stays in force for **at most 15 minutes** after the last successful read (maximum staleness), with a retry every 10 s. After that, blocked until a read succeeds |
| A read returns an invalid value | Blocked at once: the configuration is wrong, not a transient failure |
| Sign-in, claim list, claim details, PDFs | Never read the setting, so they keep working |

**Write policy:** SSM is written first; the value in force changes only after
success. On failure: 503 "The previous value is still in force", the previous
setting stays, and the failed attempt is audited. Logs record the exception
class only.

**Restarts:** the setting is read back from SSM by every new process (tested
with a simulated restart). It's verified live after the deployment and after
each rollback transition.

**Evaluation isolation:** the live-evaluation runner raises the quota only for
its own in-process test application, by setting the environment and removing
the SSM parameter name.
- The served application never imports the runner.
- The quota modules take no request input (no headers, query parameters or
  cookies).
- With SSM configured, the environment value is ignored entirely.
- Tested: headers such as `X-Eval-Mode`, `CLAIMSENSE_EVAL_MODE` and
  `X-Claimsense-Quota`, and query parameters such as `?quota=1000`, change
  nothing. An administrator's SSM limit can never cap an evaluation either.

**IAM (owner approval needed):**
- **New task role** `claimadvisor-ecs-task`:
  - trust: `ecs-tasks.amazonaws.com`, limited by `aws:SourceAccount` and
    `aws:SourceArn`;
  - one inline policy: `ssm:GetParameter` and `ssm:PutParameter` on the one
    parameter ARN (`aws/iam/claimadvisor-ecs-task-*.json`);
  - no KMS (the parameter is a String), and the execution role is unchanged.
- **`iam:PassRole`:** `UpdateExpressGatewayService` accepts `taskRoleArn`
  (confirmed by the owner from the AWS documentation). The caller must be
  allowed to pass it.
  - `aws/iam/claimadvisor-deployer-passrole-policy.json` scopes this to the
    three ClaimAdvisor roles:
    - task and execution roles, only to `ecs-tasks.amazonaws.com`;
    - the infrastructure role, only to `ecs.amazonaws.com`.
  - It's needed only for a least-privilege deployer. The CloudShell
    administrator session already has the permission.
  - The Codespace deployer (`claimsense-deployer`) doesn't deploy ECS and
    isn't changed.

**Cost:** the Standard-tier parameter and its standard-throughput API calls
are free. **$0.**

**New dependency:** `boto3==1.44.19` plus `botocore`, `jmespath` and
`s3transfer`, pinned by a dry-run resolution. It's imported only when SSM is
configured.

## Usage counters: not persistent (limitation)

This is separate from the limit, which *is* persistent.
- The per-user counters for the current day live in the API process's memory.
- A restart or redeployment (including each rollback transition) resets them
  to zero, so a user could make up to another full limit that day. The worst
  extra cost per restart is 500 × about $0.001.
- With more than one task, each would count separately. The service is pinned
  to one task.
- Making the counters persistent would need a shared store such as DynamoDB
  or ElastiCache. Not introduced without approval.

## 4. Loading indicator

"Loading claim..." (`role="status"`) appears as soon as a claim is selected.
- **Stale responses:** each selection gets a sequence number. Only the latest
  selection may render, show an error or hide the indicator, so a slower,
  older response or failure never overwrites a newer claim.
- **Timeout:** 30 s through `AbortController`, showing "Loading took too
  long".
- **Failures** hide the indicator and show the error.
- **Tests:** the DOM harness tests cover each case.

## 5. Claim-loading performance: measure first

- **Implemented:** instrumentation only.
  - Each MCP read logs `mcp_timing` with the session open, each tool call and
    the total, tied to the request id. No claim data or tokens are logged.
- **Current structure:**
  - One MCP session per claim read: 4 sequential Function URL round trips
    (initialize plus 3 tools).
  - A new session and TLS connection per request.
- **Measurement** (`~/claimadvisor_perf.py`, owner-run, read-only, no model
  calls):
  - our requests are identified by the `X-Request-ID` the API returns, so app
    figures cover our requests only;
  - Lambda `REPORT` lines carry no app request id. The script therefore
    checks that no other claim traffic reached the app or the Lambda in the
    window, and reports Lambda figures as attributable only when that holds;
  - with 10 samples, p95 is **indicative**;
  - "unattributed overhead" is app time minus attributed Lambda execution
    (network, Function URL, TLS, session handling, serialisation together).
    It is not an exact network figure.
- **Baseline (production, 2026-12-05, current image `93cf175…`, owner-run):**

  | Measure | Value |
  |---|---|
  | Claim reads | 10 of 10 succeeded; 10 of 10 request ids captured |
  | First read (client) | 5,049.6 ms |
  | Next nine reads (client) | mean 279.6 ms; fastest 242.5 ms; slowest 456.2 ms |
  | All ten (client) | mean 756.6 ms, median 260.3 ms |
  | FastAPI, our requests only | mean 748.38 ms, median 251.6 ms |
  | Health check (client) | mean 8 ms |
  | Lambda, whole window | 60 invocations; execution mean 28.47 ms, median 6.85 ms; 2 cold starts, init mean 4,107.7 ms |

  Caveats:
  - The 60 invocations are a **window-level** observation. Lambda `REPORT`
    lines carry no app request id, so they aren't tied to individual claim
    reads. **About 6 invocations per claim read is an unconfirmed estimate**
    (60 ÷ 10), not a verified finding; the protocol-level calls behind it
    aren't confirmed.
  - Cold starts are the leading **suspected** contributor to the 5-second
    first read. A request-level correlation isn't established.
  - With 10 samples, percentiles are indicative.
  - **Owner decision:** no caching, provisioned concurrency or other
    architectural change before submission. The loading indicator and the
    instrumentation stay. The "after" run uses the same script, and the new
    image's `mcp_timing` lines add the per-step breakdown.
- **Decision rule (after submission):** candidates, in order:
  1. connection reuse across requests;
  2. session reuse;
  3. caching.

  All of them keep the per-request user JWT, RBAC and data isolation.

## 6. Deployment and container-image rollback rehearsal (AC-8)

**Does a digest-only update roll back the whole configuration? No.**
- An Express update creates a new service revision from the values supplied.
  Changing only the image would keep the new environment (admin allowlist,
  SSM parameter name, quota 100) and the task role.
- So the rollback applies the **complete previous container definition**
  (image digest, environment, secrets, command), saved from the live service
  before the deployment. A diff then proves it matches.
- **The task role** may stay attached after rollback, since an update may
  not be able to remove `taskRoleArn`. That's harmless: the previous image
  makes no AWS calls, and the role can only read and write one non-secret
  parameter. It's recorded as a known difference.
- **The SSM parameter** stays and is unused by the old image.

**Release:** run #31 (`cc9aa7f`), image
`sha256:1b310ba5de83504cbaf6b0db354057e14e394f1c472ee10800b2a9c5023ccb25`,
accepted by the owner with the limitations recorded in
`docs/live_evaluation_runs.md`. The template now pins this digest. Production
keeps running `sha256:a097adf9…` until step 3.

**ECR scan rule (owner-approved, checked in the pre-flight):**
- **0 critical** findings.
- **No new high findings** compared with the deployed image `a097adf9…`.
- An existing high finding is accepted only after confirming that the CVE,
  the affected package and the fix availability match the deployed image's.
  Each accepted one is documented with its remediation status.
- **Stop** if the scan is incomplete or unavailable, or if it introduces any
  new critical or high finding.

**Step 3a pre-flight (owner, CloudShell, 2026-12-05, evidence
`~/claimadvisor-step3a-20261205T222405Z`): passed, exit 0.** The proposed
configuration differs from the live one in exactly the six approved changes.

**Accepted security exception (temporary, capstone):**
- **Findings:** 0 critical. Four HIGH findings, identical in the deployed
  image (`a097adf9…`) and the new image (`1b310ba5…`): CVE-2026-78408,
  CVE-2026-78409, CVE-2026-78410 and CVE-2026-76642.
- **Package:** all four are in `util-linux` 2.41.5-0+deb13u1 (Debian 13
  "trixie" base image).
- **Remediation status:** no stable Debian 13 fix had been identified as of
  2026-12-05; the owner checked the references. Accepted by the owner as a
  documented exception, because the release introduces no new critical or high
  finding.
- **Tracking:** in "Later" below, until Debian publishes fixes.

**Sequence** (CloudShell, each step after approval):

| # | Action | Verify after it |
|---|---|---|
| 0 | Save the live service description (`pre-11.5`) as evidence; run the item 5 baseline | — |
| 1 | Create the SSM parameter (100) and the task role with its policy | Parameter value 100 (String, Standard); role trust and policy as in the repo |
| 2 | Commit and push; free CI; then the **one paid gated run** (about $0.17, $1.60 cap) publishes the new image | Gate passed; digest recorded |
| 3 | **Deploy**: the new image by digest plus the new environment and `taskRoleArn` | Checks A |
| 4 | **Rollback**: re-apply the saved `pre-11.5` definition (`93cf175…`, `sha256:a097adf9…`, quota 25, no admin or SSM variables) | Checks A, plus a diff of the container definition against `pre-11.5` |
| 5 | **Roll forward**: re-apply step 3's definition | Checks A; the admin setting read back from SSM |
| 6 | Item 5 "after" measurement; incident-report addendum; AC-8 updated only if the evidence meets it | — |

**Checks A**, after every transition:
1. The service is ACTIVE with a COMPLETED deployment, running the expected
   digest.
2. The listener still has the ACM certificate.
3. The host rule still lists the Express host, `claimadvisor.ai` and
   `www.claimadvisor.ai`.
4. A2's two target groups are unchanged, with one healthy target.
5. All alarms are OK.
6. Both domains' health returns 200.
7. Sign-in and an authenticated claim read return 200.
8. After deploy and roll-forward only: bob's `/admin/quota` returns 200 with
   status `ok`; alice gets 403; the console shows no usage to alice.

**Additional cost:** no new AWS resources beyond the free parameter and role.
- During each transition, Express runs the old and new task side by side for
  a few minutes (cents).
- The paid gate is about $0.17 of OpenAI.

## Later (not in this release)

**Security:** rebuild on the patched Debian 13 base once fixes for
CVE-2026-78408, -78409, -78410 and -76642 (`util-linux`) are published.
That means a new gated release with the `apt-get upgrade` layer, then a
redeploy by digest. Check the Debian security tracker weekly until then.

Guest accounts (`docs/guest_access_design.md`), Lightsail
(`docs/hosting_strategy.md`), HSTS and an HTTP→HTTPS redirect, Node 24 GitHub
Actions, and persistent usage counters.
