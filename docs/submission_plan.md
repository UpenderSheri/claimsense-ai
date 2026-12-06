# Step 12: final submission plan

**Status:** Steps 11 and 11.5 are complete. The application code is frozen at
release `cc9aa7f` (image `sha256:1b310ba5…`, live at https://claimadvisor.ai).
Step 12 is in preparation; the remaining items are listed at the end.
**Audience:** the project owner preparing the capstone submission.

## Deliverables

1. **Client presentation: 5–6 slides.**
   1. The problem and the AutoSure context: first-decision time, and the human
      adjuster stays in control.
   2. The solution: AI Claim Advisor at https://claimadvisor.ai. Four agents,
      deterministic business rules, RAG citations, MCP as the single audited
      data path.
   3. Safety and security: JWT plus two-layer RBAC, MCP authorization and
      audit, PDF restrictions, the mandatory confirmation line, quotas,
      secrets in SSM, no false approvals.
   4. Evidence:
      - the final 3 × 150 series passed (combined p95 16.1 s, 0 false
        approvals);
      - CI gate run #31 on the released code: 147/150, instructor 22/22,
        0 false approvals;
      - ECR scan: 0 critical; 4 accepted, unchanged util-linux HIGHs;
      - live AC-5/AC-6 verification.

      State the limitations too: clear 90.9% (narrow margin) and
      validator rejections 7.1%.
   5. Operations:
      - CloudWatch dashboard and alarms;
      - incident drill (recovery 573 s);
      - image rollback rehearsal (about 10 min) and roll-forward;
      - the persistent admin quota setting;
      - costs: hosting ≈ $1.6/day; evaluation ledger ≈ $2.79 of $5.
   6. *(optional)* Limitations (G-30, G-31, G-32) and next steps (enhancement
      backlog, Lightsail move, guest access).
2. **Recorded live demo: at most about 10 minutes.** The 10-minute length is a
   working assumption, **not a confirmed submission requirement**; check the
   course instructions.
   - Sign in as alice. Approve CLM-2024-1800 ($2,700): open the estimate PDF,
     check the figures and the confirmation line.
   - The honest 403 on CLM-2024-2019.
   - carol: CLM-2024-1873 routed to SIU (senior confirmation).
   - eve or david: a deny or total-loss example from `docs/demo_guide.md`.
   - Briefly: the CloudWatch dashboard and the CI gate run.
   - About 4–6 live recommendations, ≈ $0.01.
3. **Repository and evidence:** README (live URL, setup, tests), deployment
   record (`aws/DEPLOYMENT.md`), evaluation record
   (`docs/live_evaluation_runs.md`), RTM, ADRs, incident report.
4. **Access for graders:** the live URL plus evaluator credentials, shared
   through the submission channel (never in the repository).

## Before submitting

- [x] The service runs the latest gated image (`1b310ba5…`, verified after
      the roll-forward); the custom-domain rule and A2's dimensions were
      re-verified.
- [x] All alarms OK; the budget alert is configured.
- [ ] The repository is clean (no secrets); the final commit is tagged.

## Remaining before submission (as of 2026-12-06)

Deliverables against SoW §2: see `docs/requirements_traceability_matrix.md`
(section 1) and `docs/known_limitations.md`.

| # | Item | State | Owner |
|---|---|---|---|
| 1 | **D8 runbook** (`docs/runbook.md`) | Written; awaiting owner review. "Add a user" and "update the corpus" not rehearsed | Project → owner |
| 2 | **D1 W5 updates** (`docs/risk_register_w5.md`, `docs/pricing_memo_actuals.md`) | Written; awaiting owner review | Project → owner |
| 3 | **D2 `docker compose up`** | Done: `compose.yaml` and `tests/test_compose_config.py`, verified at runtime 2026-12-06 (README) | Owner review |
| 4 | Sanitised evidence in `docs/evidence/` | Inventory, then an explicit-allowlist bundle; manual review before commit | Owner (CloudShell) → review |
| 5 | Presentation (5–6 slides) and recorded demo (about 10 min, working assumption) | To do | Owner |
| 6 | README review: live URL, release `cc9aa7f`, links to the final documents; evaluator access through the submission channel | To do | Project |
| 7 | Tag the final commit after the documentation is pushed | To do | Owner approval |
| 8 | **Client events, not claimable by the project:** AC-1 sign-off; client approval of the synthetic labels; D8 handover session; AC-9 walk-through by client staff | Not done; disclosed | Client and owner |
| 9 | After grading: delete the ECS service and cluster; keep or delete the SSM parameter, task role and boundary policy | Later | Owner |
