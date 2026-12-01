# Live evaluation runs

Record of the live (real OpenAI) evaluation runs and how to run one. Evidence
folders are under `reports/` (git-ignored; never committed).

## Run log

| Run | Date (UTC) | Commit | Scope | Outcome | Evidence |
|---|---|---|---|---|---|
| 5.7A (r1) | 2026-12-01 01:11 | `8f2b99a` | 150 cases, 1 repeat, $5 budget | Completed. 107 pass, 9 fail, 34 inconclusive; event-loop defect in 63 cases (ADR-020); recorded cost $0.0617; report definitions 1.1 | `reports/live-r1-20261201T011140Z/` (preserved unchanged) |
| 5.7B.3A smoke | 2026-12-01 13:56 | `c406e95` | 9 authorized + 1 unauthorized request | All 14 integration checks passed; estimated $0.0126 | `reports/smoke-5.7B.3A-20261201T135619Z/` |
| 5.7B.3B (r2) | 2026-12-01 14:16–14:39 | `4fe546d` | 150 cases, 1 repeat, $5 budget | **Interrupted, no report** (see below) | `reports/live-r2-20261201T141622Z/` (`console.log` only; preserved) |
| 5.7B.3B (r3) segment 1 | 2026-12-01 15:48–16:06 | `e7c1347` | 150 cases, 1 repeat, budget $4.80 | **Interrupted after 104 cases** when the Codespace VM stopped (machine restarted 17:08); 104 checkpoint records intact; recorded spend $0.0858; case 105 (SYN-ADV-005) was in flight and lost (about $0.002, unrecorded). Audit and lifecycle evidence of this segment were not preserved (temporary folder / end-of-run file) | `reports/live-r3-20261201T154831Z/` |
| 5.7B.3B (r3) segment 2 | see `run.json` | resume commit | the remaining 46 cases (SYN-ADV-005 onwards), `--resume` | Approved resume; audit and lifecycle evidence persisted per case | same folder |

### Why run r2 is incomplete

The run was started as a background job of the Claude Code session, and the
process ended when that session ended (14:39:33 UTC). It had finished 139 of
150 requests (136 returning 200, 3 returning 403) and stopped during the
security cases.

The runner kept outcomes in memory until the end, and the wrapper saved them
only after the last case, so no scored results, report, token usage or audit
logs survived. Only the workflow's progress log (`console.log`) remains.

The log shows at least 122 Document Reader, 88 Fraud/SIU and 88 Final agent
completions (the Coverage agent prints nothing), with no "AI analysis failed"
line, no event-loop error and no traceback. Its spend was not recorded: the
estimate is $0.15–0.20, and the exact figure is on the OpenAI billing
dashboard.

The run could not be resumed without its outcomes, so a full re-run was
approved (r3) with a budget of $4.80: $5 less the upper estimate for r2.

Prevention:
- `scripts/run_live_evaluation.py` checkpoints each case as it finishes.
- It runs fully detached from the session (`setsid nohup`).
- It takes a single-run lock.
- An interrupted run is never resumed automatically.

## How to run

```bash
# 1. Free check of the plumbing (local simulated OpenAI server, fixed retrieval):
python scripts/run_live_evaluation.py run --simulate --limit 8 --out reports/sim-check

# 2. Live run, detached so it survives the terminal / Claude Code session
#    (needs a clean committed tree and OPENAI_API_KEY in the environment or .env):
OUT=reports/live-r3-$(date -u +%Y%m%dT%H%M%SZ)
setsid nohup .venv/bin/python scripts/run_live_evaluation.py run --allow-live --budget 4.80 \
    --out "$OUT" > "$OUT.launch.log" 2>&1 < /dev/null &

# 3. Check progress (process alive?, cases checkpointed, last progress line):
.venv/bin/python scripts/run_live_evaluation.py status --out "$OUT"
tail -f "$OUT/progress.log"
pgrep -af run_live_evaluation.py      # exactly one process expected

# 4. After an interruption: report only what completed (never resumed automatically):
.venv/bin/python scripts/run_live_evaluation.py finalize --out "$OUT" --allow-partial

# 4b. Resume ONLY with approval: runs the cases missing from the checkpoint as a new
#     segment, after strict checks (checkpoint integrity and unique ids, same mode,
#     dataset SHA-256 and model, and no code change since the run's commit outside the
#     execution script, tests and docs); spend already recorded and --prior-unrecorded-usd
#     are deducted from the run's budget:
setsid nohup .venv/bin/python scripts/run_live_evaluation.py run --allow-live --resume \
    --prior-unrecorded-usd 0.01 --out "$OUT" > "$OUT.resume.log" 2>&1 < /dev/null &

# 5. Analysis (codes, ids and numbers only), compared with run 5.7A:
.venv/bin/python scripts/analyse_live_evaluation.py --out "$OUT" \
    --baseline reports/live-r1-20261201T011140Z/report.json
```

## Evidence files

| File | Contents |
|---|---|
| `run.json` | mode, commit, pid, start/finish, budget, dataset and SHA-256 |
| `progress.log` | one line per case: id, HTTP status, score status, running spend |
| `checkpoint.jsonl` | one sanitized, scored record per finished case (`claimsense_eval/checkpoint.py`): score, checks, reasons, decision and route, concern and rejection codes, figures, retrieved / AI-cited / rule-source clause ids, per-call metadata (status, response ids, tokens, latency, queue wait, execution). No model prose, prompts, document text, JWTs, keys or names; each line passes the report privacy check. |
| `report.json`, `report.md` | the evaluation report (eval-report-1.2), built from the checkpoint |
| `lifecycle-segment-N.jsonl` | resource samples every 30 s, appended as they happen, then shutdown cleanup and SDK tracing counters (must be 0) at the segment's end |
| `audit/segment-N-*.jsonl` | this segment's isolated access audit and decision log lines, appended after each case (privacy-checked; never `logs/`) |
| `console.log` | the workflow's progress lines |
| `analysis.txt` | output of the analysis script |
