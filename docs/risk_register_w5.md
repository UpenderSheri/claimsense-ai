# Risk register: W5 status (SoW D1, Part 4 update)

**Version:** 1.0, 2026-12-06. It updates the SoW's risk register (Part 4,
v1.0, 2026-10-07: R1–R5 and watch list W1–W5) with evidence from the build.
**Audience:** the client sponsor, Security and IT, and course evaluators.
**Method (the SoW's own rules):**
- likelihood (L) and impact (I) on a 1–5 scale, score = L × I;
- a risk moves to its residual score only once its "Tested by" slice passes
  in CI;
- updates use evidence, not opinion. Our W5 L/I values are our assessment
  from that evidence; the client hasn't reviewed them.

## Top 5

| # | Risk | SoW initial → planned residual | W5 status | Evidence | W5 score (our assessment) |
|---|---|---|---|---|---|
| R1 | Model hallucination (a fact, figure or document not in the claim file) | 16 → 8 | **Controls hold, but the early warning has fired.** Figures are computed before the model runs; the validator rejects invented figures and phantom documents; a rules-only card is shown if the model fails. **Validator rejection rate 7.1% in CI run #31, above the SoW's 2% early-warning line** | 0 figure mismatches (110 verified, run #31; every final-series repetition); invented-figure and phantom-document cases pass; `docs/output_validation_limitations.md`; G-30 (validator over-matching) | 2 × 4 = **8**. The residual is reached for harm (no wrong figures shown). The warning stays open because over-rejection sends cases to review (cost, not harm) |
| R2 | Coverage misread (wrongful denial or approval) | 15 → 5 | **Residual reached.** In-force check on dates; clause citations limited to retrieval; liability-only → deny for a senior to sign; zero false approvals as a release gate | 0 false approvals in every final-series repetition and in CI runs #17 and #31; 0 citations outside retrieval; AC-2, AC-4, AC-7 met | 1 × 5 = **5** |
| R3 | Auth failure (reading an unassigned claim) | 15 → 5 | **Residual reached.** JWT verified in the API **and** the MCP Lambda; deterministic per-claim RBAC before any agent; the caller's own JWT forwarded; every MCP call audited | AC-5 live (2026-12-04 and after the Step 11.5 roll-forward); AC-6 live; RBAC matrix tests; security cases 15/15 per run | 1 × 5 = **5** |
| R4 | Data leak (to the model vendor, a log or another session) | 10 → 5 | **Residual reached on the pilot's synthetic data.** Holder names withheld by the contract; one claim per dossier; audit logs hold codes and IDs; secrets in SSM; evaluation privacy check | Privacy check passed in every evaluation report; log-scan tooling (`scripts/scan_logs.py`); contract 2.1 verification found no JWTs or holder names in Lambda logs. **A log scan at every gate wasn't run as a recorded routine** | 1 × 5 = **5** (the log-scan cadence is a gap) |
| R5 | Scope creep | 12 → 6 | **Contained, with disclosure.** No auto-approval, no CMS write-back, no rental adjudication, no production data. **Step 11.5 added owner-approved enhancements beyond SoW §2** (an admin-managed daily quota, hidden usage, a loading indicator, timing logs). The only new write is an application setting in SSM, not CMS data | `docs/post_submission_backlog.md`; ADRs; SoW §3 exclusions unchanged | 2 × 3 = **6** |

## Watch list

| # | Risk | W5 status |
|---|---|---|
| W1 | Account guardrails block a service | **Occurred** (Cognito and Lambda restrictions in the lab), mitigated by the JWT fallback (DEC-012). The pilot runs in the owner's AWS account; the ECR registry is there too, not in the client's account |
| W2 | Latency misses p95 < 90 s | **Retired.** 3-run combined p95 16.1 s (AC-10) |
| W3 | OCR backlog makes cards say "cannot approve yet" | **Mitigated as planned.** The card names the pending document and why it matters (CLS-DOC-009). The OCR queue SLA from IT isn't recorded |
| W4 | Vendor fraud score drifts | **Unchanged.** The score stays an input; the 0.70 SIU threshold is owned by SIU. No drift monitoring in the pilot |
| W5 | Label disagreement | **Open.** The 128 synthetic labels and the clear/edge definitions are ours and **await client approval**. Instructor labels: 22/22 in every accepted run |

## New risks found during the build

| Risk | L × I | Mitigation in place | Remaining |
|---|---|---|---|
| Validator over-match sends good approvals to review (G-30); single clear case on the threshold margin (run #31: 90.9%) | 3 × 2 = 6 | Fail-safe (review, never approval); tracked per run | Narrow the pattern family, tested in both directions (future) |
| Agent judgment on narrative evidence (G-31) | 2 × 4 = 8 | Approval needs affirmative, document-cited assessments (ADR-028/029) | No deterministic check for prose; covered by repeated live runs |
| Image CVEs: 4 HIGH in `util-linux`, no Debian fix yet | 2 × 3 = 6 | 0 critical; identical in the previous image; documented exception | Rebuild once Debian publishes fixes |
| Cold-start latency on the first claim read (about 5 s) | 4 × 1 = 4 | Loading indicator | Not resolved (suspected cause, not proven) |
| In-memory usage counters reset on restart (one task) | 2 × 2 = 4 | Persistent limit in SSM; fail-closed reads | Counters not persistent |
| Operator session loss during changes (CloudShell disconnected twice) | 3 × 2 = 6 | Scripts record milestones and verify checksums; read-only recovery verification | Long sessions remain fragile |
| Model cost overrun | 1 × 2 = 2 | Per-user daily quota; $1.60 cap per gated run; ledger | OpenAI budget alerts are notifications; a hard cap isn't confirmed |
