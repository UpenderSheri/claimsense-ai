# Deploying the ClaimSense MCP server to AWS Lambda

This guide explains, in plain English, how the MCP server is put on AWS Lambda
(SoW deliverable D5, Milestone 4), how to collect the AC-5/AC-6 evidence, and
how to switch between AWS accounts (for example your personal account and the
Interview Kickstart lab). Nothing here runs automatically: every AWS change
needs `--apply` and you must type the target account's last 4 digits.

## Targets: one name per AWS account

A **target** is a short name for "deploy to this account". The same ZIP and
code deploy to every target; only these settings differ:

| Setting | Default for target `personal` | Where it lives |
|---|---|---|
| AWS CLI profile | `claimsense-personal` | `~/.aws/config` (your machine only) |
| Region | `us-east-1` | default, or `aws/target_settings/personal.json` |
| Expected account ID (optional safety pin) | not pinned | `aws/target_settings/personal.json` (git-ignored) |
| JWT secret | `CLAIMSENSE_JWT_SECRET_PERSONAL` | your `.env` (git-ignored) |
| Demo login passwords (hashes) | `secrets/demo_credentials.personal.json` | git-ignored |

For the IK lab the same rules give `claimsense-ik`, `CLAIMSENSE_JWT_SECRET_IK`
and `secrets/demo_credentials.ik.json`. To change a default, copy
`aws/target_settings/example.json` to `aws/target_settings/<target>.json`.

Safety rules built into the scripts:
- Every AWS call uses **only** the target's profile and region. AWS credential
  variables in your shell (`AWS_ACCESS_KEY_ID`, `AWS_PROFILE`, ...) are ignored,
  so they cannot send a deploy to the wrong account.
- Before changing anything, the deploy shows the target, profile, region and
  the signed-in account (masked, e.g. `********1234`) and asks you to type its
  last 4 digits. Root-user credentials are refused. If the target pins an
  expected account ID, any other account is refused.
- Each target has its **own** JWT secret. The deploy refuses if two targets
  share one. Secrets are never copied between accounts.
- Account IDs, role ARNs, Function URLs and SSM ARNs are never written in
  code: they are looked up from AWS at run time.

## What gets created in each account

| Thing | Name | Why |
|---|---|---|
| Secret in SSM Parameter Store (SecureString, AWS-managed `aws/ssm` key) | `/claimsense/mcp/jwt-secret` | Signs and checks login tokens. Lambda reads it at start-up; it is never in the code, the ZIP, the function settings or the logs. |
| IAM role | `claimsense-mcp-lambda` | The function may write its logs and read that one secret. Nothing else. |
| CloudWatch log group, 90-day retention | `/aws/lambda/claimsense-mcp` | Where every audit record lands (SoW §6). |
| Lambda function (Python 3.12, x86_64, 512 MB, 30 s) + AWS Lambda Web Adapter layer `LambdaAdapterLayerX86:30` | `claimsense-mcp` | Runs the same MCP server we test locally, over MCP's HTTP transport. |
| Function URL, AuthType `NONE` | `https://<id>.lambda-url.<region>.on.aws/mcp` | AWS does not check callers here; **our code does**: every MCP tool rejects a request without a valid user JWT (DEC-012). |

Expected cost: about $0 (Lambda free tier; tiny logs; standard SSM
parameters are free). Reserved concurrency of 2 caps how many copies run.

## Sign in (temporary credentials only)

Never use the root user or create long-lived access keys for this. Two good
options, both giving short-lived credentials that the CLI refreshes:

**Option A - IAM Identity Center (recommended).** In the AWS console, enable
IAM Identity Center, create a user for yourself, create a permission set from
`aws/iam/claimsense-deployer-policy.json` (least privilege: only the
ClaimSense resources), and assign it to your account. Then in the Codespace:

```bash
aws configure sso --profile claimsense-personal     # answer the prompts; region us-east-1
aws sso login --profile claimsense-personal --use-device-code
```

`--use-device-code` shows a URL and a code to open in your own browser, which
suits a Codespace.

**Option B - console sign-in (`aws login`).** If Identity Center is not
available on your account plan, sign in to the console as an IAM user (not
root) that has the deployer policy, then:

```bash
aws login --profile claimsense-personal --remote
```

`--remote` prints a URL; you sign in in your browser and paste back the code.

Check which account you are signed in to (read-only):
`aws sts get-caller-identity --profile claimsense-personal --region us-east-1`.
Do not paste credentials into chats, `.env`, or any file in this repository.

## Step 0 - one-time local preparation per target

Example for `personal` (replace with `ik` for the lab):

1. Give the target its own JWT secret in `.env` **without printing it**:

   ```bash
   grep -q '^CLAIMSENSE_JWT_SECRET_PERSONAL=' .env 2>/dev/null || \
     python -c "import secrets; print('CLAIMSENSE_JWT_SECRET_PERSONAL=' + secrets.token_urlsafe(48))" >> .env
   ```

   The deploy script only reads `.env`; it never writes or overwrites it.
2. Create the target's demo logins (you choose the passwords at hidden prompts):

   ```bash
   CLAIMSENSE_CREDENTIALS_FILE=secrets/demo_credentials.personal.json \
     python scripts/create_demo_credentials.py
   ```
3. Build the package once (the same ZIP serves every target):
   `python scripts/build_mcp_lambda.py --smoke-python /usr/bin/python3.12`.

## Step 1 - look at the plan (no AWS calls)

```bash
python aws/deploy_mcp_lambda.py --target personal
```

Shows the target, profile, region, secret variable and the eight steps, and
checks the secret, the ZIP and that the profile exists - all locally.

## Step 2 - deploy

```bash
python aws/deploy_mcp_lambda.py --target personal --apply
```

In order, it:

0. **Checks who you are**: shows the account (masked) and the signed-in role,
   refuses root or an unexpected account, and asks for the last 4 digits.
1. **Checks** the ZIP and that it plus the adapter layer fits Lambda's 250 MB limit.
2. **Stores the secret** in SSM. If it already exists it is *not* changed; the
   script only checks (without printing) that it equals the target's secret,
   and stops if not.
3. **Creates the role** (or keeps it) with exactly the two permissions above.
4. **Creates the log group** with 90-day retention.
5. **Creates the function** (or uploads the new code and settings).
6. **Limits concurrency** to 2 and reads it back. This cap is mandatory: if
   AWS refuses it (new accounts often have a quota too small to reserve
   capacity), the deploy **stops before the public URL is created**. Ask AWS
   for a higher Lambda concurrency quota (Service Quotas), then deploy again.
7. **Creates the Function URL** and the two public-invoke permissions AWS has
   required since October 2025 (`lambda:InvokeFunctionUrl` and
   `lambda:InvokeFunction` via the URL).
8. **Locks the MCP server** to that URL's host name (other Host headers get 421).

Running it again is safe: what exists is kept or updated, never duplicated.
Every step and any error is saved in `aws/evidence/<target>/<timestamp>/deploy.log`.

## Step 3 - collect evidence

```bash
python aws/collect_evidence.py --target personal             # settings only (read-only)
python aws/collect_evidence.py --target personal --ac5-ac6   # + AC-5 / AC-6
```

- **AC-5**: alice and bob ask for `CLM-2024-2019` through the local API, which
  calls the target's Lambda: expect alice 403, bob 200. The API uses the
  target's own secret and demo logins for this run only.
- **AC-6**: CloudWatch must hold exactly one MCP audit record for each of bob's
  three MCP calls (user, tool, claim, result) and none for alice.
- The audit lines are scanned for holder names, VINs, tokens and keys.

Agents are replaced by the deterministic fallback unless you add
`--with-agents` (real OpenAI calls). Results go to
`aws/evidence/<target>/<timestamp>/` (git-ignored: review before sharing).

## Switching from your personal account to the IK lab

No code changes:

1. Tighten the deployer policy first (see "Security concern" under
   Permissions), then ask IK to grant it. It uses wildcards, not account IDs,
   so it works in any account.
2. Sign in to the lab as profile `claimsense-ik` (SSO, `aws login`, or the
   temporary credentials the lab gives you saved under that profile name).
3. Step 0 for `ik`: a new `CLAIMSENSE_JWT_SECRET_IK` and
   `secrets/demo_credentials.ik.json`. Optionally pin the lab account in
   `aws/target_settings/ik.json` (`"expected_account_id": "<12 digits>"`).
4. `python aws/deploy_mcp_lambda.py --target ik`, then `--apply`, then
   `python aws/collect_evidence.py --target ik --ac5-ac6`.

Both deployments can exist side by side; neither touches the other. To run
the local API against one of them by hand, set `CLAIMSENSE_MCP_URL` to that
target's Function URL + `/mcp` and `CLAIMSENSE_JWT_SECRET` to that target's
secret for that shell only (the evidence script does this for you).

## If AWS refuses

The deploy stops at the first refusal; the log shows the exact AWS error code
and message, the region and the step - the evidence the SoW asks for (§7:
"the attempt, the exact error, the region, and the decision"). Record the
decision in `DECISIONS.md`; the same server keeps working locally over HTTP
(`uvicorn mcp_server.http_app:app`) with AC-5/AC-6 covered by the tests.

## Permissions

The deploying identity needs `aws/iam/claimsense-deployer-policy.json`:
SSM (the `/claimsense/mcp/*` parameter), IAM (only the
`claimsense-mcp-lambda` role; `PassRole` only to Lambda; only the basic
execution policy can be attached), Lambda (only `claimsense-mcp` plus reading
the public adapter layer) and CloudWatch Logs (only its log group). It also
contains the delete actions used by the cleanup below.

**Security concern - fix before the IK account.** `iam:PutRolePolicy` on
`claimsense-mcp-lambda`, together with `iam:PassRole` and the Lambda code
actions, lets the holder give that role any permissions and run code as it
(a privilege-escalation path). That is acceptable in a personal account whose
owner is already administrator. Before asking IK to grant the policy, add a
permissions boundary to the role (and require it with an
`iam:PermissionsBoundary` condition) or have an administrator create the role
once so the deployer needs no IAM write actions; consider moving the delete
actions to a separate cleanup policy.

Common blockers: lab accounts that deny IAM role creation or `iam:PassRole`;
Lambda denied to assumed-role sessions (seen in the reference lab); an
organization policy forbidding public Function URLs
(`lambda:FunctionUrlAuthType`); new accounts whose concurrency quota is 10
(the deploy stops before the public URL; request a quota increase). With the AWS-managed `aws/ssm` key no extra
KMS permission is normally needed; a `KMSAccessDeniedException` would appear
in the function's logs as a `SecretLoadError`.

## Rollback (not run automatically; add `--profile claimsense-<target>`)

- **Emergency stop** (blocks all requests, keeps everything):
  `aws lambda put-function-concurrency --function-name claimsense-mcp --reserved-concurrent-executions 0 --region us-east-1 --profile claimsense-personal`
  (undo: deploy again).
- **Remove public access only**:
  `aws lambda delete-function-url-config --function-name claimsense-mcp --region us-east-1 --profile claimsense-personal`
- **Previous code version**: check out the previous commit, rebuild the ZIP,
  and deploy again.
- **Rotate a target's secret** (only if it leaked): delete that account's SSM
  parameter, replace `CLAIMSENSE_JWT_SECRET_<TARGET>` in `.env`, deploy again.
  Existing tokens for that target stop working.

## Cleanup - delete everything in one account (not run automatically)

```bash
P="--profile claimsense-personal --region us-east-1"
aws lambda delete-function-url-config --function-name claimsense-mcp $P
aws lambda delete-function --function-name claimsense-mcp $P
aws logs delete-log-group --log-group-name /aws/lambda/claimsense-mcp $P
aws ssm delete-parameter --name /claimsense/mcp/jwt-secret $P
aws iam delete-role-policy --role-name claimsense-mcp-lambda --policy-name claimsense-mcp-read-jwt-secret $P
aws iam detach-role-policy --role-name claimsense-mcp-lambda \
  --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole $P
aws iam delete-role --role-name claimsense-mcp-lambda $P
```

Deleting the log group also deletes the audit records; export them first if
they are needed as evidence.

## CI image registry (Step 5.8, ADR-032) - proposed, not yet applied

One-time setup so the `publish` job of `.github/workflows/ci.yml` can push the
gated image. It runs only with the owner's approval, from the owner's own
signed-in session (the `claimsense-deployer` policy has no ECR or OIDC
permissions). Account IDs are never written to the repository: `$P` is
`--profile claimsense-<target>` and `<ACCOUNT_ID>`/`<REGION>` are filled in
locally.

| Resource | Name | Settings |
|---|---|---|
| ECR repository | `claimsense/agents` | `IMMUTABLE` tags, scan on push, AES-256 encryption |
| IAM OIDC identity provider | `token.actions.githubusercontent.com` | audience `sts.amazonaws.com` (skip if the account already has it) |
| IAM role | `claimsense-github-ecr-push` | trust: `aws/iam/github-oidc-ecr-push-trust-policy.json` (only `repo:UpenderSheri@332938610/claimsense-ai@1383464714:environment:release`); inline policy `claimsense-ecr-push`: `aws/iam/claimsense-ecr-push-policy.json` (login token + push to `claimsense/agents` only; no pull, delete or other repositories); max session 1 hour |

```bash
aws ecr create-repository --repository-name claimsense/agents \
  --image-tag-mutability IMMUTABLE --image-scanning-configuration scanOnPush=true \
  --encryption-configuration encryptionType=AES256 $P
aws iam create-open-id-connect-provider --url https://token.actions.githubusercontent.com \
  --client-id-list sts.amazonaws.com $P
sed "s/<ACCOUNT_ID>/$ACCOUNT_ID/" aws/iam/github-oidc-ecr-push-trust-policy.json > /tmp/trust.json
sed "s/<ACCOUNT_ID>/$ACCOUNT_ID/; s/<REGION>/$REGION/" aws/iam/claimsense-ecr-push-policy.json > /tmp/push.json
aws iam create-role --role-name claimsense-github-ecr-push --max-session-duration 3600 \
  --assume-role-policy-document file:///tmp/trust.json $P
aws iam put-role-policy --role-name claimsense-github-ecr-push --policy-name claimsense-ecr-push \
  --policy-document file:///tmp/push.json $P
rm /tmp/trust.json /tmp/push.json
```

Then, in GitHub, set the environment `release` (deployment branches: `main`
only) with the secret `AWS_ECR_PUSH_ROLE_ARN` (the role's ARN), the secret
`OPENAI_API_KEY`, and the variable `AWS_REGION`.

**Rollback (SoW D8):** images are immutable and tagged by commit SHA; roll back
by deploying the previous SHA's image. **Cleanup:** `aws iam delete-role-policy`,
`aws iam delete-role`, `aws ecr delete-repository --repository-name
claimsense/agents --force` (deletes the images), and the OIDC provider if
nothing else uses it.

## AI Claim Advisor on ECS Express Mode (Step 5.9, Phase 1)

Service definition: `aws/ecs/express-service.template.json`. `<ACCOUNT_ID>` is
filled in only in CloudShell. The image is pinned **by digest** to the gated
release `93cf175…` (`sha256:a097adf9…`, workflow #17).

**Step 11.5 (2026-12-05):** the template now pins the gated release `cc9aa7f…`
(`sha256:1b310ba5…`, workflow #31), with quota 100, the admin allowlist, the
SSM quota parameter and the task role `claimadvisor-ecs-task`. **Production
still runs `sha256:a097adf9…` until the approved Step 11.5 deployment.** The
pre-Step-11.5 definition is saved in the owner's CloudShell snapshot for the
rollback rehearsal.

**Step 11.5 deployment record (2026-12-05/06, owner, CloudShell):**

| Step | Result |
|---|---|
| 0 Snapshot and baseline | Pre-11.5 configuration saved (14 files, checksummed); claim-loading baseline measured |
| 1 SSM parameter, task role | `/claimsense/app/daily-recommendation-quota` (String, Standard, 100); role `claimadvisor-ecs-task` with a permissions boundary and one inline policy (GetParameter/PutParameter on that parameter only); 8 of 8 IAM simulations as expected |
| 2 Gated release | CI run #31, `cc9aa7f`: 147/150, 0 false approvals, $0.1757; image `sha256:1b310ba5…` |
| 3a Pre-flight | Passed. ECR scan: 0 critical; 4 HIGH `util-linux` CVEs identical to the previous image (accepted exception, see `docs/known_limitations.md`) |
| 3b Deployment | `1b310ba5…` live (deployment 584 s), Administration screen verified; quota changed 100 → 90 in the UI, confirmed in SSM |
| 3c **Image rollback** | To `a097adf9…`: deployment 599.2 s, functional recovery 617.9 s excluding password entry; original quota 25; SSM kept 90 |
| 3d Roll-forward | To `1b310ba5…`: deployment 624 s; the app read the persisted 90, not its default 100; authenticated checks passed in a separate verification (the 3d session disconnected) |
| Final | Quota restored to 100 in the UI and confirmed in SSM; all five alarms OK; Lambda concurrency 5 |

**Production now runs `sha256:1b310ba5…` (release `cc9aa7f`).** Details:
`docs/incident_drill_report.md` (addendum) and `docs/performance_report.md`.

**Prepared on 2026-12-04, before the service** (owner, CloudShell; all free):

| Resource | Setting (verified in CloudShell) |
|---|---|
| AWS Budget `claimadvisor-monthly` | $50 a month; email alerts at actual $25 and $50, and forecast $50 |
| SSM `/claimsense/app/openai-api-key` | SecureString (`alias/aws/ssm`). A dedicated key: 90-day expiry, $5 a month key limit, Responses-write and Embeddings only |
| SSM `/claimsense/app/demo-credentials` | SecureString: the five evaluator Argon2id hashes. The full SHA-256 of the stored value matched the file |
| SSM `/claimsense/mcp/jwt-secret` | Existing, **shared with the MCP Lambda**, so the app's tokens verify there |
| Log group `/claimsense/app` | 30-day retention |
| Role `claimadvisor-ecs-task-execution` | Trust `ecs-tasks.amazonaws.com`. Inline only: ECR login; pull **only** `claimsense/agents`; write **only** `/claimsense/app`; `ssm:GetParameters` on **exactly the three parameters above**. No task role (the app calls no AWS API) |
| Role `claimadvisor-ecs-express-infrastructure` | Trust `ecs.amazonaws.com`. AWS-managed `AmazonECSInfrastructureRoleforExpressGatewayServices` |

**Container start-up.** The image is unchanged. The command writes the
credentials secret to `/tmp/credentials.json` (umask 077), removes it from
the environment, and starts uvicorn with proxy headers. It was verified
locally:

- health 200; the file is mode 600; the JSON is no longer in the server's
  environment;
- the weak local-demo password is refused;
- a token signed with the shared secret reads a claim through the live
  Lambda;
- the audit goes to stdout (CloudWatch).

**Deployed 2026-12-04 (Step 7c):** service `claimadvisor` in cluster
`claimadvisor`. ACTIVE, deployment COMPLETED, 1 task, 512 CPU / 1024 MB, image
`claimsense/agents@sha256:a097adf9…`. Endpoint:
`https://cl-15034cffb6f84086be8b6276bba015b5.ecs.us-east-1.on.aws`.

- **Endpoint lookup:** `aws ecs describe-express-gateway-service --service-arn
  <arn> --query 'service.activeConfigurations[0].ingressPaths[0].endpoint'`.
  The deploy script's generic search for the endpoint failed after the
  service was already up; only that lookup failed.
- **First checks:** HTTPS health 200 (TLS verified), `/` → 307 `/console/`,
  console 200, unauthenticated 401, wrong password 401, plain HTTP refused.

**Live verification (Step 8b, evidence `aws/evidence/personal/*-ecs-live/`):**

- **Headers:** console CSP, `X-Frame-Options: DENY`, nosniff, no-referrer,
  `no-cache`; API `no-store`.
- **Authentication:** missing, malformed, expired and forged tokens all 401.
- **Profiles:** all five correct names and roles, quota "0 of 25", PDF viewing
  for the evaluator accounts. Claim lists 6 / 20 / 3 / 6 / 4.
- **AC-5:** alice gets 403 on CLM-2024-2019 (details and recommendation),
  with no MCP call. bob gets 200 through MCP contract 2.1 (5 documents, no OCR
  text returned).
- **PDFs:** own PDF 200 (`%PDF-`, no-store); pending document 409; foreign
  document 404; another user's claim 403, refused before MCP.
- **Recommendations (live model):**
  - alice CLM-2024-1800: **approve, $2,700**, AI validated, 13.9 s;
  - carol CLM-2024-1873: **route to SIU, $30,200**, senior confirmation, 10.4 s;
  - both carry the confirmation line and `human_review_required`; quota went
    to 1 of 25.
- **AC-6:** every allowed call's request ID has exactly the expected MCP audit
  records in the Lambda's CloudWatch log (3 per claim read or
  recommendation, 1 per PDF). Refused requests have none.
- **Cost:** $0.0045.

**Browser and application-audit verification (Step 8c, owner):**

- **Browser:** alice signed in with her **AWS password**; header Alice Tran ·
  Adjuster; exactly 6 claims. CLM-2024-1800: the 4-page repair estimate PDF
  (DOC-00073) opened; recommendation **Approve, $2,700** ($3,200 covered minus
  the $500 deductible), with the CLS-PAY-012 confirmation line. Quota went
  from 1 to 2 of 25. Sign-out worked.
- **Application audit** in CloudWatch `/claimsense/app` (codes only):
  - `claims:list` 7 allowed;
  - `claims:read` 5 allowed, 1 denied (AC-5);
  - `claims:recommend` 3 allowed, 1 denied (AC-5);
  - `documents:view` 4 allowed, 1 denied;
  - login 2 allowed, 1 denied (wrong password);
  - `token_validation` 5 denied;
  - `run_claim_workflow` 3 successes.

**Custom domain `claimadvisor.ai` (Step 9, configured 2026-12-04/05):**

| Item | Configuration |
|---|---|
| Domain | `claimadvisor.ai`, registered at Cloudflare (2 years, expires 2028-12-04) |
| Certificate | ACM public certificate (free, not exportable): `claimadvisor.ai` plus `www.claimadvisor.ai`, DNS-validated, valid to 2027-06-20, auto-renewed while the validation CNAMEs stay in Cloudflare |
| Load balancer | Express-managed `ecs-express-gateway-alb-fb012244`, HTTPS:443 (`ELBSecurityPolicy-TLS13-1-2-Ext1-PQ-2025-09`). The custom certificate is an **additional SNI certificate**; the Express certificate stays the default |
| Routing | The Express rule at priority 44990 (forward to the service) now has host values `[cl-15034….ecs.us-east-1.on.aws, claimadvisor.ai, www.claimadvisor.ai]`. Only the condition changed; the forward action was verified unchanged. The original rule is backed up in CloudShell, with an executable rollback |
| DNS | Cloudflare: apex and `www` CNAME to `ecs-express-gateway-alb-fb012244-612838942.us-east-1.elb.amazonaws.com`, **DNS only**, TTL Auto. Both ACM validation CNAMEs kept |
| Extra cost | none (ACM, Cloudflare DNS and the SNI certificate are free) |

- **First routing test:** right after the rule change, the custom hosts got the
  load balancer's default 404 for a few seconds. A retest across all 6
  load-balancer IPs passed 24 of 24 checks; no rollback was needed.
- **Public verification** (`aws/evidence/personal/*-domain/`), both domains:
  - DNS resolves to the load balancer; TLSv1.3; certificate CN and SAN
    correct;
  - health 200; `/` → 307 `/console/`; console and assets 200, with the
    console security headers and API `no-store`;
  - unauthenticated, forged, expired and wrong-password requests all 401;
  - alice: `/me` 200, 6 claims, own PDF 200, david's claim 403;
  - port 80 refused.
- **Owner browser check:** both domains open the AI Claim Advisor login.
- **Hardening notes (not applied):** no HSTS header (an application change);
  no HTTP→HTTPS redirect listener (port 80 is closed instead).

## Monitoring (Step 10, SoW D7, configured 2026-12-05)

All resources are in us-east-1; definitions are in `aws/cloudwatch/`
(`dashboard.json`, `alarms.json`). Container Insights stays **disabled**. The
Express-managed `claimadvisor/claimadvisor/RollbackAlarm` is untouched.

| Component | Configuration |
|---|---|
| SNS topic | `claimadvisor-alerts`; 1 confirmed email subscription (address not recorded); no SSE (CloudWatch can't publish to topics encrypted with the AWS-managed key; messages carry alarm metadata only) |
| Metric filters on `/claimsense/app` | `LoginDenied`, `AuthorizationDenied` (includes quota), `QuotaExceeded`, `WorkflowError`. Namespace `ClaimAdvisor`, value 1, default 0, no dimensions. Patterns checked with `test-metric-filter` against real and synthetic records |
| Dashboard `claimadvisor` | 9 widgets: requests and 5XX; error rate (A1 formula); response time p50/p95; healthy and unhealthy targets in both Express target groups plus the A2 total; ECS CPU and memory; MCP Lambda invocations, errors, throttles, duration and concurrency; the four `ClaimAdvisor` metrics |
| A1 `claimadvisor-A1-error-rate` | (target 5XX + ELB 5XX) / (RequestCount + ELB 503) × 100 > 5%, only with ≥ 10 requests per 5 min; 2 of 3 × 5 min; missing data OK |
| A2 `claimadvisor-A2-no-healthy-target` | HealthyHostCount summed over both Express target groups < 1; 2 of 3 × 1 min; missing data = breaching |
| A3 `claimadvisor-A3-mcp-lambda-errors` | Lambda errors + throttles ≥ 3 per 5 min; 1 of 2 periods (late datapoints still alarm); missing data OK |
| A4 `claimadvisor-A4-workflow-errors` | `ClaimAdvisor/WorkflowError` ≥ 3 in 5 min; 1 of 1; missing data OK |

**Limitations:**

- **A1:**
  1. RequestCount excludes requests with no selected target, so ELB 503 is
     added to the denominator.
  2. ELB 502/504 are already in RequestCount. Rare ELB 500/501 errors can
     slightly overstate the rate (it errs toward alarming).
  3. TLS and connection-level failures aren't counted.
  4. It's silent below 10 requests per 5 minutes; outages without traffic are
     A2's job.
  5. Detection takes about 10–15 minutes.
- **A2:**
  1. It sums both Express target groups, so it survives traffic shifts during
     deployments and rollbacks.
  2. **It ignores forwarding weights:** a healthy target in the weight-0 group
     would keep A2 OK (A1 would still catch the resulting 5XX/503 errors).
  3. If Express replaces a target group (a new ARN), A2 watches stale
     dimensions and alarms (missing = breaching), so it fails loud; update the
     dimensions.
  4. A broad metrics outage can also trigger it.
  5. It reflects `/health` only; functional failures are A3's and A4's job.

**Verification (Step 10f, owner, CloudShell):**

- All four alarms evaluated to OK.
- In the last 30 minutes: RequestCount 50, HealthyHostCount 1 (30
  datapoints), ECS memory peak 19.04%; all four `ClaimAdvisor` metrics
  publishing (6 datapoints each, sum 0).
- SNS: 1 confirmed subscription, 0 pending; all alarms send ALARM and OK to
  the topic.
- Direct SNS test email received.
- Alarm path: A4 was forced to ALARM at 01:50:43 UTC and returned to OK by
  itself at 01:51:58 UTC; the OK email was received. The ALARM email is
  pending the owner's confirmation; the state change and its history are
  verified.
- Both domains: health 200, TLS verified. Lambda reserved concurrency 5.

**Monitoring cost (us-east-1):**

| Item | Count | Allowance | Cost |
|---|---|---|---|
| Alarm metrics (regional) | 17: A1–A4 = 9, RollbackAlarm = 6, other existing = 2 | 10 free | 7 × $0.10 ≈ **$0.70/month** |
| Custom metrics | 4 | 10 free | $0 |
| Dashboard | 1 | 3 free | $0 |
| SNS email | a few | 1,000 free | $0 |
| **Total** | | | **≈ $0.70/month** (stops when the alarms are deleted) |

**Incident drill (Step 11, 2026-12-05, verified).** Full report:
`docs/incident_drill_report.md`.

- **Outage:** at 03:06:41 UTC the `claimsense-mcp` reserved concurrency was
  set from 5 to 0. All 91 drill claim reads returned 502.
- **Detection:** A3 fired after 128 s, A4 after 129 s and A1 after 569 s. A2
  correctly stayed OK.
- **Recovery:** a **configuration rollback** to concurrency 5 at 03:16:13 UTC.
  Functional recovery was verified at 03:16:14 UTC (573 s from the start):
  claim read 200 and both domains' health 200. A4 returned to OK at 03:22:26
  UTC (373 s after restoration); A1's and A3's exact recovery times weren't
  captured. A later check confirmed all five alarms OK.
- **Not tested:** a container-image rollback.
- **Cleanup:** the temporary Scheduler group `claimadvisor-drill`, its IAM
  policy and the role `claimadvisor-drill-scheduler` were deleted. The
  dashboard, alarms and SNS topic stay.

**Custom domain** (procedure reference): ACM certificate for
`claimadvisor.ai`, validated by a DNS-only CNAME in Cloudflare; the
certificate is added to the Express load balancer's HTTPS listener;
`claimadvisor.ai` is added to the service's host-header rule; and an apex
CNAME (DNS only) points to the load balancer.

- **After any Express service update or rollback, verify:**
  1. `aws elbv2 describe-listener-certificates` still lists the certificate;
  2. the service's listener rule still includes `claimadvisor.ai`;
  3. `curl -I https://claimadvisor.ai/health` returns 200.
- **To restore:** re-add the certificate (`aws elbv2 add-listener-certificates`)
  and the host value (`aws elbv2 modify-rule`), using the commands recorded
  in the evidence.

**Cleanup after grading:**

1. Delete the Express service, which removes the load balancer, target group
   and security groups it created.
2. Then delete the cluster.

The log group, roles, SSM parameters and ACM certificate are free to keep,
or can be deleted. The MCP Lambda stays.
