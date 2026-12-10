# AI Claim Advisor (ClaimSense AI): handover index

**Audience:** Interview Kickstart evaluators and the client's reviewers.
**As of:** 2026-12-10. Public release of the repository for capstone
evaluation is **approved** (ADR-034) and pending the final visibility change;
access is described in section 24.
**Read first:** this index, then `README.md`, then the traceability matrix
(section 20).

## Releases: what is deployed, and what this submission adds

| Item | Commit or tag | What it is |
|---|---|---|
| **Production application release** | **`cc9aa7f`** | The code built once by CI, evaluated on 150 cases (run #31: 147/150, instructor 22/22, 0 false approvals), published to ECR as `claimsense/agents:cc9aa7f…` (digest `sha256:1b310ba5…`) and **running at https://claimadvisor.ai** |
| Final submission documentation | the final submission commit on `main` | Documentation, sanitised evidence, the local `compose.yaml`, tests and the deployment template's digest pin. **No application code differs from `cc9aa7f`** |

## 1. Project overview

AI Claim Advisor drafts a first-decision **recommendation** for auto
physical-damage claims: approve, deny, refer for review, or route to a
specialist. It gives figures, reasoning and policy citations. A licensed
adjuster confirms every outcome; the system never approves, denies, pays or
writes to the claims system.
- **Scope and acceptance criteria:** the instructor's SoW
  (`data/instructor/session_pack/ClaimSense_W2_SoW_Pricing_Architecture.docx`).
- **Summary:** `README.md` ("Status").

## 2. Python source code

| Area | Location |
|---|---|
| API and console | `api/main.py`, `app/console/` |
| Agents and workflow | `claimsense_agents/` |
| Business rules, guardrails, quota, security | `services/` |
| Retrieval (RAG) | `retrieval/` |
| MCP server and client | `mcp_server/`, `mcp_client/` |
| Evaluation framework | `claimsense_eval/`, `evals/` |
| Scripts | `scripts/` |

The repository layout table is in `README.md`.

## 3. Synthetic data
- `data/instructor/claimsense_data.json`: 20 claims, 15 policies, users and
  per-claim access, the 12-clause policy manual.
- `data/instructor/session_pack/`: CSV exports and **74 synthetic claim PDFs**.
- `evals/datasets/acceptance_150.jsonl`: the 150-case acceptance set (22
  instructor-labelled cases plus 128 synthetic cases with our proposed labels,
  **not yet approved by the client**).

## 4. Architecture
- `README.md` ("Architecture"): the production diagram and trust boundaries.
- `DECISIONS.md`: ADRs.
- Hosting: `docs/hosting_strategy.md`.
- Custom domain: `docs/custom_domain.md`.

## 5. Four AI agents and orchestration
- **Agents:** Document Reader, Coverage, Fraud/SIU and Final Recommendation
  (OpenAI Agents SDK, `gpt-4o-mini-2024-07-18`, temperature 0;
  `services/model_config.py`).
- **Orchestration:** `claimsense_agents/run_claim_workflow.py`. The rules run
  first; the agents run only when needed; then deterministic validation and
  combination.
- **Model end of life (2027-01-14):** see `docs/known_limitations.md`.

## 6. Deterministic business rules

`services/business_rules.py`: the DEC-009 gate order, net payable
`max(min(estimate, ACV) − deductible, 0)` and the total-loss ratio, all in
Decimal; SIU and total-loss routes; senior confirmation for denials and for
amounts over $25,000. Decisions and assumptions are recorded in the
traceability matrix (section 9 there).

## 7. AI guardrails
- **Validation:** `services/output_validator.py` checks figures, document IDs,
  clause citations, decision claims and cross-record references.
- **Combination:** `services/recommendation_policy.py`. Approval only from
  validated AI analysis; routes are never overridden.
- **Withheld text:** ADR-031 hides rejected AI text.
- **On every card:** the confirmation line. There are no write tools.
- Limits: `docs/output_validation_limitations.md`.

## 8. RAG and MCP
- **RAG:** a ChromaDB index of the policy manual, built from the corpus by
  `retrieval/ingest.py`. Citations must come from the claim's retrieved
  clauses.
- **MCP:** contract `claimsense-mcp-2.1`. Each tool call verifies the user's
  JWT and claim access again and writes one audit record.
- Docs: `README.md` ("MCP configuration"), `docs/mcp_deployment_compatibility.md`.

## 9. Evaluation framework and results
- **Framework:** `docs/evaluation_framework_design.md`.
- **Run log, cost ledger and every result:** `docs/live_evaluation_runs.md`.
- **CI gate run #31** (the released code): 147/150 (98%), instructor 22/22,
  **0 false approvals** in evaluated cases, p95 11.2 s (one run).
- **Final 3 × 150 series:** formal verdict PASS, combined p95 16.1 s.
- **Limitations:** clear cases 90.9% in run #31 (threshold 90%); validator
  rejections 7.1%.

## 10. Automated tests

`tests/`: **2,058 passed** locally; GitHub CI **2,056 passed, 2 skipped, 0
failed**. Tests create their own secrets and credentials, and OpenAI is
blocked. Details: `README.md` ("Testing").

## 11. Security and RBAC
- **Mechanisms:** JWT (HS256) and Argon2; two-layer RBAC (`services/rbac.py`
  and `mcp_server/access.py`); secrets in SSM; strict CSP;
  administrator-only quota settings (`services/admin.py`).
- **Evidence:** AC-5 and AC-6 live in `aws/DEPLOYMENT.md`.
- **Docs:** `README.md` ("Authentication and RBAC").

## 12. Local setup and Docker Compose

`README.md` ("Setup from a fresh clone", "Docker"). You bring **your own**
OpenAI key, JWT secret and passwords. `docker compose up --build`
(`compose.yaml`) runs the app with the local MCP server, verified at runtime.

## 13. AWS deployment and CI/CD
- **Deployment record:** `aws/DEPLOYMENT.md`, covering:
  - the Lambda;
  - the ECS Express service (`aws/ecs/express-service.template.json`);
  - IAM (`aws/iam/`);
  - the custom domain;
  - the Step 11.5 deployment.
- **CI/CD:** `.github/workflows/ci.yml` (`test` → `eval-gate` → `publish`;
  ADR-032).

## 14. Monitoring and production evidence
- **Dashboard and alarms:** `aws/cloudwatch/` (dashboard and alarms A1–A4);
  configuration in `aws/DEPLOYMENT.md` ("Monitoring").
- **Sanitised evidence:** `docs/evidence/` (see its `README.md` for the
  provenance categories).

## 15. Incident recovery and rollback

`docs/incident_drill_report.md`:
- **Step 11 drill:** detection by A3, A4 and A1; recovery at 573 s.
- **Addendum:** a container-image rollback (599.2 s deployment; 617.9 s
  functional recovery excluding password entry) and roll-forward (624 s). The
  retained task role is disclosed.

## 16. Performance and cost reports
- `docs/performance_report.md`: claim loading before and after.
- `docs/pricing_memo_actuals.md`: measured model cost against the SoW's
  estimates; cloud costs labelled as estimates.

## 17. Risk register

`docs/risk_register_w5.md`: the SoW's R1–R5 and watch list, updated with
evidence, plus new risks.

## 18. Operational runbook (SoW D8)

`docs/runbook.md`: add a user; roll back (rehearsed); escalate manually;
update the policy corpus. **The handover session and the AC-9 walk-through by
client staff haven't taken place.**

## 19. Known limitations

`docs/known_limitations.md`, including:
- the model shutdown on 2027-01-14 and its fail-safe rules fallback;
- client-dependent items not completed;
- accepted CVEs;
- operational limits.

## 20. Requirements traceability

`docs/requirements_traceability_matrix.md`:

| Status | Items |
|---|---|
| Met | D2–D7 (deviations disclosed for D3, D4, D6); AC-2–AC-8; AC-10 |
| Partial | D1, D8 |
| Not completed | **AC-1** (client sign-off); **AC-9** (client walk-through) |

## 21. Demo guide

`docs/demo_guide.md`: the evaluator accounts (usernames only), sample claims
for each outcome, and how to check a recommendation against the documents.

## 22. Presentation

The final 8-slide presentation, with speaker notes in the PowerPoint file:
- [PowerPoint](presentation/AI_Claim_Advisor_Submission_Presentation.pptx)
  (`docs/presentation/AI_Claim_Advisor_Submission_Presentation.pptx`)
- [PDF](presentation/AI_Claim_Advisor_Submission_Presentation.pdf)
  (`docs/presentation/AI_Claim_Advisor_Submission_Presentation.pdf`)

## 23. Video recording

[AI Claim Advisor - Recorded Project Demonstration](https://drive.google.com/file/d/1WEBaysj-5PraTHUgax7neQMocp3DLPFP/view?usp=drive_link)
(Google Drive, viewable by anyone with the link). The same link is in the
GitHub release notes and the IK submission.

## 24. Secure evaluator access

- **Repository:** public release is approved at IK's request and pending
  the final visibility change. IK Operations confirmed in writing on
  2026-12-10 that the instructor-provided synthetic claim and policy data,
  datasets and evaluation cases may be published (ADR-034). No credentials,
  passwords or account IDs are in the repository.
- **Live application:** https://claimadvisor.ai. The usernames are in
  `docs/demo_guide.md`. **Passwords are sent only through the IK submission
  channel, never in the repository, release notes or issues.**
- **Limits during grading:**
  - 100 recommendations per user per UTC day;
  - the OpenAI key has a monthly limit;
  - **AI recommendations depend on the pinned model, available until
    2027-01-14.**
- **After grading:** rotate the evaluator passwords, delete the ECS service
  and cluster (`aws/DEPLOYMENT.md`, cleanup), and decide about the Lambda,
  the SSM parameters and the task role.
- **Running it yourself:** clone the repository and follow `README.md`
  ("Setup from a fresh clone"), with your own secrets. No project secret is
  needed.

## Outstanding client-dependent items (not claimed as done)

- **AC-1:** Security and IT sign-off.
- **Labels:** client approval of the 128 synthetic evaluation labels.
- **D8:** the handover session.
- **AC-9:** client staff run each of the four runbook procedures once.
