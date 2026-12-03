#!/usr/bin/env bash
# Run N live evaluation repetitions one after another (Steps 5.7B.4M, 5.7B.4N).
#
#   scripts/run_repetitions.sh PREFIX N BUDGET_PER_RUN DATASET LEDGER_REMAINING_USD
#
# Repetition n writes reports/PREFIX-rep<n>-<UTC stamp>/ through
# scripts/run_live_evaluation.py (its own lock, budget and safeguards apply).
# Nothing is resumed or restarted automatically. The series STOPS:
#   exit=3  ledger guard: the next repetition's cap exceeds the remaining ledger
#           (LEDGER_REMAINING_USD minus the recorded spend of this series)
#   exit=2  a repetition did not finish (refused, interrupted or failed to run);
#           its spend is unknown, so nothing further starts
#   exit=4  a repetition does not meet every mandatory threshold on its own
#           (`run_live_evaluation.py check`: e.g. a false approval)
#   other   the runner's own exit code
#
# Completion is signalled by FILES, never by matching process names (a
# pattern such as `pgrep -f <script>` also matches the waiting shell itself):
#   reports/PREFIX-<stamp>.series.pid    this script's PID, written at start
#   reports/PREFIX-<stamp>.series.done   written at the end: "exit=<code> completed=<n> spent=<usd> reason=<...>"
# Wait with:  while [ ! -f reports/PREFIX-<stamp>.series.done ]; do sleep 20; done
set -u
cd "$(dirname "$0")/.."
PREFIX=$1; N=$2; BUDGET=$3; DATASET=$4; REMAINING=$5
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
BASE=reports/$PREFIX-$STAMP
echo $$ > "$BASE.series.pid"
completed=0; code=0; spent=0; reason=completed
for n in $(seq 1 "$N"); do
  left=$(python3 -c "print(f'{$REMAINING - $spent:.6f}')")
  if python3 -c "import sys; sys.exit(0 if $BUDGET <= $REMAINING - $spent + 1e-9 else 1)"; then :; else
    code=3; reason="ledger_guard:cap_${BUDGET}_exceeds_remaining_${left}"; break
  fi
  OUT=reports/$PREFIX-rep$n-$STAMP
  .venv/bin/python scripts/run_live_evaluation.py run --allow-live --budget "$BUDGET" \
      --dataset "$DATASET" --out "$OUT" > "$OUT.launch.log" 2>&1 < /dev/null
  code=$?
  verdict=$(.venv/bin/python scripts/run_live_evaluation.py check --out "$OUT" 2>&1)
  check=$?
  echo "$verdict" > "$OUT.check.log"
  cost=$(echo "$verdict" | sed -n 's/^cost_usd=\([0-9.]*\).*/\1/p')
  [ -n "$cost" ] && spent=$(python3 -c "print(f'{$spent + $cost:.6f}')")
  if [ "$code" -ne 0 ]; then reason="runner_exit_$code"; break; fi
  if [ "$check" -eq 2 ]; then code=2; reason=repetition_not_finished; break; fi
  if [ "$check" -ne 0 ]; then code=4; reason=mandatory_threshold_not_met; completed=$n; break; fi
  completed=$n
done
echo "exit=$code completed=$completed spent=$spent reason=$reason" > "$BASE.series.done"
echo "$BASE"
