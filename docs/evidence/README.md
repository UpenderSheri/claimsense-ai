# Sanitised AWS evidence (Steps 0–3d and Step 11)

**Audience:** course evaluators and the client's reviewers.
**Source:** the owner's AWS CloudShell, account `****3109`, us-east-1,
2026-12-05/06. Bundle `claimadvisor-evidence-public-20261206T140714347128Z`,
archive SHA-256
`1b0c2f35ecd7c4fd876da3323ccb51b86d0e6a3c59ce4122e364032a9da79eed`.

These are copies of the original files. The originals stay in CloudShell
unchanged. Only allowlisted, already-masked summaries, timelines and
verification outputs are included. Raw deployment configurations, IAM
policies, credentials, tokens and secrets are excluded. Every file was scanned
automatically and then reviewed by hand before it was committed.

## Provenance (from `MANIFEST.json`)

| Label | Meaning | Files |
|---|---|---|
| `original-checksum-verified` | Matches the `SHA256SUMS` written when the step completed | 7 |
| `recovery-checksum-verified` | Matches the `SHA256SUMS` of the separate read-only recovery verification run after the 3d disconnect | 3 |
| `interrupted-session` | The original Step 3d run; CloudShell disconnected, so no `SHA256SUMS` was written. **Its checksum was generated during packaging, not at deployment completion** | 1 |
| `standalone-packaging-checksum` | Has no checksum of its own; the checksum was generated during packaging | 3 |

`MANIFEST.json` lists each file's SHA-256, size, source and label.
`PROVENANCE.txt` restates the definitions. This README isn't in the
manifest.

## Files

| File | What it shows | Provenance |
|---|---|---|
| `step00-snapshot/summary-masked.json` | Production before Step 11.5: image `a097adf9…`, quota 25, no task role, 5 alarms OK, Lambda concurrency 5 | original |
| `step01-ssm-iam/summary-masked.json` | SSM quota parameter (100, Standard); task role with a permissions boundary and one inline policy; 8 IAM simulations; production unchanged | original |
| `step3a-preflight/summary-masked.json` | Pre-flight checks before deployment, including the ECR scan rule and approved differences only; warnings reviewed | original |
| `step3b-deployment/summary-masked.json`, `timeline.txt` | Deployment of `1b310ba5…` (584 s); bob admin 200, alice admin 403, claim read 200, new console `c3499d58ba30` | original |
| `step3c-image-rollback/report-masked.json`, `timeline.txt` | **Container image rollback** to `a097adf9…`: deployment 599.2 s, service recovery 612.2 s, functional recovery 634.8 s (617.9 s excluding 16.9 s of password entry); quota 25; SSM 90; **task role `claimadvisor-ecs-task` retained (the known difference)** | original |
| `step3d-rollforward-interrupted/timeline.txt` | Roll-forward to `1b310ba5…` completed in 624 s. The log ends where the authenticated checks start (CloudShell disconnected) | interrupted session |
| `step3d-recovery-verification/report-masked.json`, `timeline.txt`, `bob-quota-response.json` | Separate read-only verification after the disconnect: final image running; alice 200/403/admin 403; bob admin 200; **persisted quota 90 overrides the deployment default of 100**; alarms OK. The exact roll-forward recovery time is `null` (not measured) | recovery |
| `performance/claimadvisor-perf-baseline.json`, `claimadvisor-perf-after.json` | Claim-loading measurements before and after (10 reads each); see `docs/performance_report.md` | standalone |
| `step11-drill/claimadvisor-drill-timeline.txt` | Step 11 incident drill: outage at 03:06:41; A3 after 128 s, A4 after 129 s, A1 after 569 s; 91 of 91 requests 502; configuration rollback; recovery verified at 573 s; A4 back to OK 373 s after restoration | standalone |

## Known limitations of this evidence

- The original Step 3d run has no checksums of its own, and no authenticated
  recovery time. The authenticated checks passed in the separate recovery
  verification.
- The roll-forward and recovery runs label their console check "previous
  console version verified". That wording was reused from the rollback
  script. A current-state check on 2026-12-06 found the final release's
  console served (see `docs/incident_drill_report.md`).
- The performance files and the drill timeline carry checksums from
  packaging time only.
- The files contain masked identifiers only: `****3109`, public resource
  names, image digests, the public commit `cc9aa7f`, the public service
  endpoint and one ECS task ID. They contain no credentials, tokens or
  account IDs.

Related documents: `docs/incident_drill_report.md` (D7, AC-8),
`aws/DEPLOYMENT.md` (Step 11.5 deployment record),
`docs/performance_report.md`, `docs/known_limitations.md`.
