# Step 12: final submission plan

**Status:** planning only. Step 12 follows the incident drill (Step 11) and
the enhancements (Step 11.5, `docs/post_submission_backlog.md`).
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
   4. Evidence: the 150-case evaluation (gate passed, 149/150, 0 false
      approvals, p95 15.3 s); CI/CD gate; ECR scan (critical 10 → 0); live
      verification.
   5. Operations: CloudWatch dashboard and alarms, incident drill and
      recovery, runbook, costs (hosting ≈ $1.6/day; evaluation ledger
      ≈ $2.61 of $5).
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

- [ ] The service runs the latest gated image; the custom-domain rule and A2's
      dimensions are re-verified after any update.
- [ ] All alarms OK; the budget alert is configured.
- [ ] The repository is clean (no secrets); the final commit is tagged.
- [ ] After grading: delete the ECS service and cluster (`aws/DEPLOYMENT.md`,
      cleanup), and consider Lightsail (`docs/hosting_strategy.md`).
