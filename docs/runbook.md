# AI Claim Advisor operational runbook (SoW D8)

**Version:** 1.0, 2026-12-06. Release `cc9aa7f`, image `sha256:1b310ba5…`,
live at https://claimadvisor.ai.
**Audience:** the client's IT and claims-operations staff who run the pilot,
and the project owner.
**Status:** the four SoW procedures are below. **The client handover session
and the AC-9 walk-through (each procedure executed once by client staff) have
not taken place yet.** Section 6 is the record to fill in at that session.

| Procedure | Status |
|---|---|
| 1 Add a user | Documented, **not rehearsed** end to end. Its steps reuse the rehearsed release procedure in section 2.1 |
| 2 Roll back | **Rehearsed on production:** image rollback (2026-12-05, 599.2 s deployment); configuration rollback (Step 11 drill, 573 s recovery) |
| 3 Escalate manually | Documented. The operational path was exercised in the Step 11 drill (alarms → owner) |
| 4 Update the policy corpus | Documented, **not rehearsed**. It reuses the rehearsed gated-release and deployment steps |

## 0. Ground rules for every procedure

- **Where you work:** AWS CloudShell in the pilot account (us-east-1), signed
  in with an administrator role. The Codespace deployer
  (`claimsense-deployer`) can deploy the MCP Lambda but has no ECS, IAM or
  ECR access.
- **Check the account first:** `aws sts get-caller-identity`; the account
  must end in `3109`.
- **Secrets never appear** in a terminal, a file in the repository or a
  ticket. That covers passwords, JWTs, the JWT secret, the OpenAI key and
  password hashes. Use hidden prompts (`getpass`).
- **Production changes go through a gated image.** CI builds the image once,
  evaluates it on the 150-case suite, and only then publishes it to ECR by
  commit SHA (`.github/workflows/ci.yml`). The service is deployed **by
  digest**, never by tag. Paid evaluation runs need the budget owner's
  approval (about $0.18 per run).
- **Express keeps whatever you don't send.** An ECS Express update keeps any
  field you leave out, so every deployment sends the **complete** container
  configuration and compares it with a saved snapshot.
- **After every deployment, run the checks in section 5.**

## 1. Add a user

**What a user is in this pilot.** The pilot reads users from the mock CMS
export, not from a directory service:
- **Identity and group:** `users` in `data/instructor/claimsense_data.json`.
  The group is one of `adjuster`, `senior-adjuster`, `fraud-investigator` or
  `total-loss-appraiser`.
- **Per-claim access:** each claim's `access` entry in the same file. The API
  (`services/rbac.py`) and the MCP Lambda (`mcp_server/access.py`) both
  enforce it.
- **Password:** an Argon2id hash in the SSM SecureString
  `/claimsense/app/demo-credentials`. The container writes it to
  `/tmp/credentials.json` (mode 600) when the task starts.
- **Optional rights:**
  - administrator: `CLAIMSENSE_ADMIN_USERS`, deployment value `bob`;
  - PDF viewing: `CLAIMSENSE_DOCUMENT_VIEWERS`, default the five evaluator
    accounts.

Because identity and access are baked into the image and the Lambda package,
**adding a user is a release, not a console action.** With a real CMS this
would become a CMS change, and is out of the pilot's scope (SoW §3).

**Steps:**
1. **Change request.** Record the new user ID, CMS group, and which claims
   they may read, with the reason for each. Senior adjusters read all claims;
   adjusters their own assignments; fraud investigators claims with a score of
   at least 0.50; total-loss appraisers escalated claims or an estimate of at
   least 75% of ACV (SoW contract §3.5). The claims-operations owner approves
   it.
2. **Data.** Add the user under `users` (`group`, `name`). Add an `access`
   entry for this user to **every** claim, with `allowed` true or false and a
   reason. A missing entry means denied (`no_access_rule`), never allowed.
3. **Offline tests:** `python -m pytest`. The RBAC matrix tests
   (`test_rbac_matrix.py`, `test_mcp_rbac_matrix.py`) must pass, and
   `/claims` for the new user must list exactly the claims allowed in step 1.
4. **Password hash.** On a trusted machine:
   - run `python scripts/create_demo_credentials.py <user>`. It prompts with
     a hidden prompt and writes only the hash to the git-ignored `secrets/`
     folder;
   - merge the new entry into the JSON stored in
     `/claimsense/app/demo-credentials`, with
     `aws ssm put-parameter --type SecureString --overwrite`, reading the
     value from a file and **never echoing it**;
   - check the stored value's SHA-256 against the local file;
   - give the password to the user through an out-of-band channel.
5. **Release:** commit and push. Free CI runs; then one gated CI run
   (`workflow_dispatch` on `main`), which evaluates and publishes the image.
6. **MCP Lambda:** rebuild and redeploy the Lambda so its packaged data knows
   the user (`scripts/build_mcp_lambda.py`, `aws/deploy_mcp_lambda.py`; see
   `aws/DEPLOYMENT.md`).
7. **Service:** deploy the new image digest with the Step 3a pre-flight and
   Step 3b deployment procedure (section 2.1). A new task also reloads the
   credentials secret.
8. **Verify:**
   - the user signs in; `/me` shows the right name and role; `/claims` lists
     exactly the approved claims;
   - one allowed claim returns 200 and one not-allowed claim returns 403;
   - CloudWatch has one audit record per MCP call for that request ID.

**Remove a user:** the same steps in reverse. Delete the hash from the SSM
JSON; set the user's `access` entries to false or remove the user. Release
and deploy. Existing tokens expire within 30 minutes. To revoke all tokens
immediately, rotate `/claimsense/mcp/jwt-secret` (section 3.2, last row).

## 2. Roll back

Pick the narrowest rollback that removes the fault.

### 2.1 Container image rollback (application release). Rehearsed

**Use it when** a new release misbehaves: errors, wrong results, a failed
check after deployment.

**Rehearsed:** 2026-12-05, `1b310ba5…` → `a097adf9…`, then rolled forward
(`docs/incident_drill_report.md`, addendum):
- deployment 599.2 s;
- functional recovery 617.9 s, excluding password entry;
- roll-forward deployment 624 s.

**Steps:**
1. **Before every deployment**, save the live configuration as a snapshot
   with checksums (Step 0): the Express service, the task definition,
   listener certificates and rules, target groups, alarms and Lambda
   concurrency.
2. **Pre-flight (Step 3a), read-only.** Build the rollback input from the
   snapshot: the complete previous container configuration (image digest,
   environment, secrets, command). Diff it against the live configuration;
   only the expected fields may differ. Check that the previous image is
   still in ECR.
3. **Rollback (Step 3c).**
   - The operator types `ROLLBACK`.
   - **One** `aws ecs update-express-gateway-service --cli-input-json`
     call, with automatic CLI retries off (`AWS_MAX_ATTEMPTS=1`).
   - The new ECS service deployment is monitored until SUCCESSFUL. An AWS
     revert, a timeout, or an unclear or ambiguous error stops the
     procedure. **Never retry blindly**: first establish the state with a
     read-only check.
4. **Verify (section 5).** Also confirm:
   - the running task's `Main` container digest equals the previous image;
   - the container configuration equals the snapshot;
   - the console serves the previous release's assets.
5. **Known differences after a rollback:**
   - the task role `claimadvisor-ecs-task` may stay attached, because Express
     can't remove it through an omitted field. It's harmless with the
     previous image, which makes no AWS calls;
   - the SSM quota parameter is unused by the previous image, and is read
     again after a roll-forward;
   - per-user usage counters reset.
6. **Roll forward (Step 3d)** once the fault is fixed: re-apply the verified
   configuration of the newer release the same way.

The scripts used are in the owner's CloudShell (`claimadvisor_step3a.py`,
`_step3c.py`, `_step3d.py`). Their logic is described above; they aren't in
the repository because they're tied to the pilot account's evidence folders.

### 2.2 Configuration rollback. Rehearsed (Step 11 drill)

Return a changed setting to its last-known-good value, then verify it.
- **Example:** MCP Lambda reserved concurrency 0 → 5. Recovery was verified
  573 s after the fault was induced:
  `aws lambda put-function-concurrency --function-name claimsense-mcp --reserved-concurrent-executions 5 --region us-east-1`,
  then `aws lambda get-function-concurrency` must read back 5.
- **Daily quota:** use bob's **Administration** screen (range 0–100). Every
  change is audited with old value, new value, administrator and time. Confirm
  with `aws ssm get-parameter --name /claimsense/app/daily-recommendation-quota`.

### 2.3 MCP Lambda code rollback. Documented, not rehearsed

Check out the previous commit, rebuild the ZIP with
`scripts/build_mcp_lambda.py`, and deploy it again with
`aws/deploy_mcp_lambda.py`, following `aws/DEPLOYMENT.md` ("Rollback").
Verify the contract version (`claimsense-mcp-2.1`) and one claim read.

## 3. Escalate manually

### 3.1 A claim: when the recommendation can't be relied on

The system only drafts recommendations. It never approves, denies or pays,
and it never writes to the CMS (CLS-PAY-012, DEC-001). Every escalation is a
**human action in the CMS**.

| Situation | What the adjuster does |
|---|---|
| The card says the AI analysis is unavailable or rejected, or shows "Refer for adjuster review" | Decide manually from the claim file and the policy manual. The deterministic figures and rule checks on the card still apply |
| The service is down (5XX, "temporarily unavailable") or the daily limit is reached | Work the claim manually; tell operations (3.2) |
| Fraud score ≥ 0.70, or the adjuster suspects fraud | Route to SIU (fraud investigator) in the CMS |
| Estimate ≥ 75% of ACV (possible total loss) | Route to the total-loss appraiser; mark the claim Escalated |
| Injury reported | Escalated to an injury-qualified adjuster (the injury desk) |
| Any denial, or net payable above $25,000 | A senior adjuster must confirm before any action (DEC-003, CLS-PAY-012) |
| The adjuster disagrees with the card | The adjuster's decision stands; note the reason so the evaluation set can learn from it (SoW risk-register rule) |

### 3.2 Operations: alarms and incidents

| Signal | Meaning | First action |
|---|---|---|
| A3 MCP Lambda errors or throttles (detected in about 2 min in the drill) | Claim data path failing | Check `get-function-concurrency` (must be 5) and the Lambda logs; roll the configuration back (2.2) |
| A4 workflow errors | User-facing failures | Check the `/claimsense/app` logs for `mcp_unavailable` or `workflow_exception` |
| A1 error rate > 5% (about 10 min by design) | Sustained 5XX | Decide between 2.2 and 2.1, based on what changed last |
| A2 no healthy target | The container is down | ECS service events; if a deployment caused it, image rollback (2.1) |
| A suspected secret leak | Security incident | Rotate the affected SSM secret and redeploy. For `/claimsense/mcp/jwt-secret` (shared by the API and the Lambda), redeploy both; every token becomes invalid |

**Escalation path** (SoW roles):
1. The on-duty operator (owner during the pilot).
2. The forward-deployed engineer.
3. IT (Tom Ngata) for AWS or network issues; Security (Marcus Chen) for
   anything touching access or data.
4. The claims director (Dana Whitfield), if claims handling is affected for
   more than one working session.

Record every incident in the style of `docs/incident_drill_report.md`:
timeline, detection, impact, root cause, recovery and lessons.

## 4. Update the policy corpus

The pilot's manual is frozen at 12 clauses (SoW CD-5). **Any change is a
change request (SoW §8)**, and it must be re-evaluated because coverage
citations depend on it.

1. **Change request:** which clauses change and why. The claims-operations
   owner and the label owner (Bob Reyes) approve it, because evaluation labels
   may change too.
2. **Data:** update the `corpus` entries (`id`, `title`, `text`, `file`) in
   `data/instructor/claimsense_data.json`. Keep clause IDs stable; a new
   clause gets a new ID. If any business rule refers to a clause
   (`services/business_rules.py`, `rule_source_clauses`), update it with the
   same review.
3. **Evaluation set:** update or add cases whose expected citations or
   decisions change (`evals/datasets/acceptance_150.jsonl`). Bob approves the
   labels.
4. **Offline tests:** `python -m pytest`. The citation and validator tests
   must pass, and the policy-clauses endpoint must list the new set.
5. **Gated release:** commit and push; then one gated CI run. The `eval-gate`
   job rebuilds the retrieval index from the corpus
   (`python retrieval/ingest.py`, OpenAI embeddings), builds the image with
   it, and runs the 150-case gate. AC-4 must hold: 0 citations from outside
   retrieval and every coverage statement grounded. Only then is the image
   published.
6. **Deploy:** by digest, with 2.1's pre-flight and deployment steps; verify
   with section 5. Then sign in, open a claim and check that a new
   recommendation cites the updated clause.
7. **Roll back:** by image (2.1). The corpus and its index are inside the
   image.

## 5. Checks after any deployment, rollback or configuration change

1. The service is ACTIVE, with 1/1 tasks and one PRIMARY/COMPLETED
   deployment. The running task uses the active task definition; the `Main`
   digest is the intended image.
2. The ACM certificate is still on the HTTPS listener. The host rule still
   lists the Express host, `claimadvisor.ai` and `www.claimadvisor.ai`.
3. The target groups and health checks are unchanged, every target group
   with a positive weight has a healthy target, and A2 watches the current
   target groups.
4. Both domains return 200 on `/health` with valid TLS.
5. Sign-in works; an allowed claim returns 200 and a not-allowed claim 403;
   the admin endpoint returns 403 for a regular user and 200 for bob.
6. All five alarms are OK; Lambda concurrency is 5; the SSM quota is as
   expected; there are no `settings_error` log lines.

## 6. Handover and AC-9 walk-through (to complete with the client)

AC-9: "All four procedures executed once by Client staff." **Not done yet.**

| Procedure | Executed by (client staff) | Date | Environment | Result | Signature |
|---|---|---|---|---|---|
| 1 Add a user | | | | | |
| 2 Roll back | | | | | |
| 3 Escalate manually | | | | | |
| 4 Update the policy corpus | | | | | |

Handover session (D8): date, attendees and the cut-over checklist (SoW §3:
the handover includes the cut-over checklist but not the cut-over itself)
are still to be recorded.
