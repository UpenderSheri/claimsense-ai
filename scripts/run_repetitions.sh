#!/usr/bin/env bash
# Run N live evaluation repetitions one after another (Step 5.7B.4M).
#
#   scripts/run_repetitions.sh PREFIX N BUDGET_PER_RUN [DATASET]
#
# Repetition n writes reports/PREFIX-rep<n>-<UTC stamp>/ through
# scripts/run_live_evaluation.py (its own lock, budget and safeguards apply).
# The series stops at the first repetition that fails or is refused; nothing
# is resumed or restarted automatically.
#
# Completion is signalled by FILES, never by matching process names (a
# pattern such as `pgrep -f <script>` also matches the waiting shell itself):
#   reports/PREFIX-<stamp>.series.pid    this script's PID, written at start
#   reports/PREFIX-<stamp>.series.done   written at the end: "exit=<code> completed=<n>"
# Wait with:  while [ ! -f reports/PREFIX-<stamp>.series.done ]; do sleep 20; done
# or on the exact PID:  tail --pid="$(cat reports/PREFIX-<stamp>.series.pid)" -f /dev/null
set -u
cd "$(dirname "$0")/.."
PREFIX=$1; N=$2; BUDGET=$3; DATASET=${4:-evals/datasets/acceptance_150.jsonl}
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
BASE=reports/$PREFIX-$STAMP
echo $$ > "$BASE.series.pid"
completed=0; code=0
for n in $(seq 1 "$N"); do
  OUT=reports/$PREFIX-rep$n-$STAMP
  .venv/bin/python scripts/run_live_evaluation.py run --allow-live --budget "$BUDGET" \
      --dataset "$DATASET" --out "$OUT" > "$OUT.launch.log" 2>&1 < /dev/null
  code=$?
  [ "$code" -ne 0 ] && break
  completed=$n
done
echo "exit=$code completed=$completed" > "$BASE.series.done"
echo "$BASE"
