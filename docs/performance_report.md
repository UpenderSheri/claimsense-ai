# Claim-loading performance: before and after Step 11.5

**Measured:** 2026-12-05 (before, previous release `a097adf9…`) and after the
roll-forward (final release `1b310ba5…`). Both runs used the same read-only
script (`~/claimadvisor_perf.py`, owner, CloudShell): 10 authenticated reads
of `CLM-2024-1800` as alice, 3 s apart, plus health checks. No model calls.
**Audience:** reviewers of the Step 11.5 release.

## Results (milliseconds)

| Measure | Before | After |
|---|---|---|
| Successful reads | 10/10 | 10/10 |
| Request IDs captured | 10/10 | 10/10 |
| First read (client) | 5,049.6 | 5,212.4 |
| All reads: mean (client) | 756.6 | 758.8 |
| All reads: median (client) | 260.3 | 259.6 |
| Reads 2–10: mean (client) | 279.6 | 264.0 |
| Reads 2–10: median (client) | 260.2 | 257.9 |
| Reads 2–10: maximum (client) | 456.2 | 337.0 |
| Health endpoint mean (client) | 8.0 | 15.1 |
| FastAPI request mean (our request IDs only) | 748.38 | 748.58 |
| FastAPI request median | 251.6 | 247.1 |
| Lambda execution mean (window) | 28.47 | 24.75 |
| Lambda execution median (window) | 6.85 | 6.52 |
| Lambda invocations (window) | 60 | 60 |
| Lambda cold starts (window) | 2 | 2 |
| Lambda cold-start initialisation mean | 4,107.7 | 4,162.1 |

**New instrumentation**, after only: the `mcp_timing` log lines added in
Step 11.5. These are means per claim read, matched by request ID.

| MCP step | Mean (ms) |
|---|---|
| Session open (connect and MCP initialise) | 509.05 |
| `get_claim` | 77.51 |
| `get_policy` | 23.85 |
| `get_documents` | 129.40 |
| MCP total | 741.37 |

## Interpretation

- **No meaningful regression** in observed end-to-end average latency: the
  overall mean is 756.6 → 758.8 ms and the FastAPI mean 748.38 → 748.58 ms.
- **Reads after the first** were modestly faster (mean 279.6 → 264.0 ms,
  maximum 456.2 → 337.0 ms). With 10 samples per run this is **not
  evidence of a sustained improvement**. No application change targeted
  speed; the release only added measurement.
- **The first read stays around 5 s** in both runs. Each run saw 2 Lambda cold
  starts of about 4.1 s initialisation, so cold starts are the most likely
  contributor. They are **not resolved**, and a request-level link between
  the first read and a cold start is **not established**.
- **Where the time goes, from the new breakdown:** the MCP part of a claim
  read averages 741 ms across the 10 reads. Opening the MCP session (509 ms
  on average) is the largest step; the three tool calls take about 231 ms
  together. These are means over the 10 reads, including the cold first one,
  so they are **indicative, not representative percentiles**.
- **Lambda invocations:** 60 for 10 reads is a window-level count, so
  **about 6 invocations per claim read is an unconfirmed estimate**.
- **Health checks** rose from 8.0 to 15.1 ms (mean of 5 requests). The
  absolute values are tiny and the sample is small; no conclusion is drawn.

## Limits of this comparison

- 10 reads per run; p95 values from these runs are indicative only.
- One time window per run, one claim, one user, from CloudShell in the same
  region. Not representative of browser users elsewhere.
- Lambda figures are window-level. The script checks that no other claim
  traffic reached the app or the Lambda in the window before attributing
  them.
- **Owner decision:** no caching, provisioned concurrency or other
  architectural change before submission. Candidates for later, in order:
  1. connection reuse across requests;
  2. MCP session reuse;
  3. caching.

  All of them keep the per-request user JWT, RBAC and data isolation
  (`docs/post_submission_backlog.md`).
