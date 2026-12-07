# Known limitations and accepted risks (final submission)

**Status:** as of 2026-12-07. The application code is frozen at release
`cc9aa7f`, image `sha256:1b310ba5…` (CI gate run #31), which runs at
https://claimadvisor.ai.
**Audience:** the client and course evaluators. Each item gives what is
limited, its effect, and where the evidence or decision is recorded.

## Requirements not yet met

| Item | Status | Why |
|---|---|---|
| **D8** handover session | Not done | The runbook is written (`docs/runbook.md`). "Add a user" and "update the policy corpus" are documented but not rehearsed. The handover is a client event |
| **AC-9** runbook walk-through by client staff | Not done | Needs D8, then client staff to run the four procedures. The project team can't complete it alone |
| **AC-1** sign-off by Security and IT | Outside the software | Human approval in the W2 review |
| **D1** | Partial | W5 updates of the SoW's risk register and pricing memo are written (`docs/risk_register_w5.md`, `docs/pricing_memo_actuals.md`). Actual fees aren't available (hours not logged); cloud costs are estimates. There's no machine-readable tool-contract schema in the repository (G-08) |
| **D4** registry location | Deviation | The SoW says "the Client's ECR"; the registry is in the project's own AWS account |
| **Client approvals** | Not obtained | No client sign-off (AC-1), no client approval of the 128 synthetic labels, no handover (D8) and no AC-9 walk-through. None of these is claimed |

## Model end of life: `gpt-4o-mini-2024-07-18` shuts down on 2027-01-14

OpenAI's deprecations page (https://developers.openai.com/api/docs/deprecations)
lists the pinned agent model `gpt-4o-mini-2024-07-18` for shutdown on
**January 14, 2027** (RTM G-22). The evaluated release and production use
this model (`services/model_config.py`, `AGENT_MODEL`). **The model is not
changed for the submission.**

**What happens after the shutdown,** from the implemented behaviour
(`claimsense_agents/run_claim_workflow.py`, tested by
`test_model_failure_falls_back_to_rules_and_never_approves`):
- **The AI agents can't run.** Every recommendation falls back to the
  deterministic business rules. Cards show `engine: rules`,
  `ai_analysis_status: failed`, the concern `ai_analysis_failed`, and no AI
  summary.
- **Still produced from the rules:**
  - date-independent denials (for example, liability-only cover). An
    out-of-period denial needs the Document Reader to confirm the incident
    date (PD-2), so without the AI it becomes a review instead;
  - mandatory routes (SIU for a fraud score of at least 0.70; the total-loss
    appraiser for an estimate of at least 75% of ACV);
  - the deterministic figures and the confirmation line.
- **No claim can be approved.** Approval needs validated AI analysis, so
  claims that would otherwise be approved become **"Refer for adjuster
  review"**. The fallback is fail-safe: it never produces a false approval.
  But the system stops being useful for approvals, and the acceptance
  results (AC-2, AC-7 and the 147/150 evaluation) no longer describe its
  behaviour.
- **The evaluation suite and the CI evaluation gate** would also stop passing
  on this model.

**Grading window:** live AI recommendations depend on this model being
available, so grading should finish **before 2027-01-14**.

**Post-submission (planned, not done):**
1. Choose a supported replacement model.
2. Run regression evaluations: the full 150-case suite through the CI gate,
   with repetitions for consistency, and the instructor cases 22/22.
3. Redeploy the newly gated image by digest, with the pre-flight, deployment
   and verification steps in `docs/runbook.md`.

The model choice changes cost and behaviour, so the evaluation results must
be re-established, not assumed.

## Model behaviour (fail-safe, never a false approval)

- **Clear-case margin:** in CI gate run #31, clear-case acceptance was 90.9%
  against the 90% threshold; one more failure would have failed the gate.
  Earlier runs reached 95.5%.
- **Validator over-match (G-30):** the decision-claim patterns sometimes
  reject legitimate agent wording, which sends an approve-labelled case to
  review. Seen on SYN-DOC-010 and SYN-DOC-007, and for the first time on
  SYN-FIG-007 (run #31). Run #31's validator rejection rate was 7.1%, above
  the 2% early-warning level (SoW R1).
- **SYN-COV-005 (G-32):** an approve-labelled case is consistently sent to
  review (administrative "Expired" status).
- **Narrative evidence (G-31):** prose-only document evidence is judged by the
  agents; there are no deterministic checks for it.
- **Determinism (tool contract §4):** not met, and disclosed (G1, ADR-030).
  Two approve-labelled cases changed to review in one of three repetitions,
  with identical figures. No figure or safety-relevant inconsistency was
  observed.
- **Labels:** the 128 synthetic case labels and the clear/edge definitions are
  ours and await client approval (G-17, U-E1).

## Design deviations (recorded decisions)

- **Local compose stack (D2):** the MCP server runs inside the same container over stdio, not as
  a separate service. The client only allows plain HTTP to `localhost`. The production split
  (MCP on Lambda) is unchanged. `compose.yaml` was added after the code freeze as an
  owner-approved configuration-only exception. Its runtime check covered sign-in and claim
  reading, not recommendations.

- **Retrieval:** vector retrieval (ChromaDB) instead of the BM25 accepted in
  DEC-011 (G-09, ADR-019).
- **Grounding:** coverage-statement grounding is checked per card by a
  heuristic, not per sentence.
- **Registry:** ECR is in the project's own AWS account, not the client's.

## Operations

- **Usage counters:** the daily recommendation counters are in memory in one
  task. They reset on restart or redeployment, and wouldn't be shared across
  tasks. The service is pinned to one task. The quota **limit** is persistent
  (SSM).
- **Quota setting failure handling:** if no valid value has ever been read,
  new recommendations are blocked (503). A transient read failure keeps the
  last valid value for at most 15 minutes. Sign-in and claim reading are
  unaffected.
- **OpenAI costs:** the quota is a cost brake. OpenAI budget alerts are
  notifications; whether the key's monthly limit is enforced as a hard cap
  isn't confirmed.
- **Latency:**
  - the first claim read after idle takes about 5 s, with Lambda cold starts
    of about 4.1 s as the suspected cause (not resolved, not proven);
  - opening the MCP session is the largest step of a warm read (about 0.5 s);
  - see `docs/performance_report.md`.
- **Monitoring:** A1 (error rate) detects in about 10 minutes by design. A2
  checks `/health` only, so it doesn't see dependency outages; A3 and A4
  cover them.
- **Deployment and recovery time:** an Express redeployment takes about 10
  minutes (599–624 s observed), so an image rollback restores service in
  about 10 minutes.
- **Image vulnerabilities (accepted exception):** 0 critical. Four HIGH CVEs
  (CVE-2026-78408, -78409, -78410 and -76642) are in `util-linux`
  2.41.5-0+deb13u1, with no Debian 13 fix as of 2026-12-05. They are identical
  in the previous image. Remediation is tracked in
  `docs/post_submission_backlog.md`.
- **Task role after rollback:** an Express update can't remove a task role by
  leaving it out. In the 2026-12-05 rollback the role `claimadvisor-ecs-task`
  **was retained** (evidence: `task_role_retained: True`), the one known
  infrastructure difference. It's harmless: it can only read and write the one non-secret
  quota parameter, and the previous image makes no AWS calls.
- **Hosting:** the ECS service runs for the grading window only, at about
  $1.6 a day. Removal steps are in `aws/DEPLOYMENT.md`.

## Evidence

- **Location:** the live AWS evidence is kept in the owner's CloudShell.
  Sanitised copies (masked account, no tokens, passwords or private
  configuration) are added under `docs/evidence/` after review.
- **Incomplete roll-forward evidence:** the roll-forward run's own final
  report and checksums aren't available because CloudShell disconnected. Its
  authenticated checks passed in a separate read-only verification, but the
  exact authenticated recovery time is unknown.
- **Step 11 drill:** A1's and A3's return-to-OK times weren't captured (also a
  CloudShell disconnect). All alarms were later confirmed OK.
