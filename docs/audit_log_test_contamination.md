# Decision log: test contamination record

**Recorded:** 2026-12-01 (Step 5.7B.3A). **Status:** documented; historical
records preserved unchanged (project decision: do not delete or modify audit
records).

## What happened

`services/audit_logger.AUDIT_FILE` defaults to `logs/claim_audit.jsonl` (the
Milestone 3 decision log, git-ignored). Some automated tests ran the real
workflow without redirecting it, so simulated runs appended decision records
to the real log:

- **2026-12-01 03:03:09–03:20:00 UTC: 43 records.** 41 for CLM-2024-1800, 1
  for CLM-2024-1873 and 1 for CLM-TEST-001.
  - 5 of them came from the Step 5.7B.1 CLI regression test, which ran in a
    subprocess (03:03:09, 03:05:31, 03:13:50, 03:18:10, 03:20:00).
  - The other 38 came from pre-existing tests during full-suite runs (03:14:38
    and the 03:16:19 burst).
  - All were produced against a local simulated OpenAI server or with mocked
    agents. No real model call is behind them.
- **Earlier dates.** The log holds 47 records for the test-only claim id
  `CLM-TEST-001` across several days, so earlier full-suite runs were affected
  too. Records for instructor claim ids from earlier test runs cannot be told
  apart reliably from real CLI/API runs, because the record does not say which
  process wrote it.

The records are metadata only (claim id, decision, codes, clause ids, status),
with no prompts, document text, tokens or personal names.

## Preserved state

At the time of recording, the logs were left untouched:

| File | Records | SHA-256 |
|---|---|---|
| `logs/claim_audit.jsonl` | 805 | `21777e3231c38e65971e84a8763e0c34119e9544021404b9fa50848417fa2075` |
| `logs/access_audit.jsonl` | n/a | `e5c434396e1ef6137a57fc9d4e520c5bf8c8b7df01e554955b08193eb4da4359` |

Anyone using the decision log for analysis should exclude CLM-TEST-001 and the
2026-12-01 03:03–03:20 UTC window, and treat other test-period records with
care.

## Prevention (Step 5.7B.2)

- `tests/conftest.py`: an autouse fixture redirects the decision log for every
  test to a temporary file. The suite also forces a fake OpenAI key and an
  unreachable base URL.
- Subprocess tests (`test_agent_event_loop.py` test 6 and
  `tests/support/tracing_probe.py`) redirect the log explicitly.
- Verified: a full-suite run left `logs/claim_audit.jsonl` unchanged (805
  records, same timestamp).

RTM: G-26.

## 2026-12-04: local console verification (Step 5.9)

- **2 records appended** to `logs/claim_audit.jsonl` (lines 807–808; the log
  had 806 lines, the last dated 2026-12-02 and unrelated):
  - 04:58:13 UTC, CLM-2024-1873, `route_specialist`;
  - 04:58:15 UTC, CLM-2024-1800, `flag_review`.
  Both have `engine: rules` and `ai_analysis_status: failed`.
- **Source:** a local, zero-cost verification server for the new console (real
  API and stdio MCP, OpenAI replaced by the test suite's fake server), started
  from the project directory. The decision-log path is relative
  (`logs/claim_audit.jsonl`), so the records went to the real log. No real
  model call is behind them.
- **Handling:** preserved unchanged, as for the earlier entries. Later local
  demos run in a container, so nothing is written to the host's `logs/`.
