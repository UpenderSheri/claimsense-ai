"""Step 5.7B.3B: scripts/live_integration_smoke.py in simulated mode (local
OpenAI-compatible server; no network, no cost) and its refusals."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "live_integration_smoke.py"


def run(*args, timeout=300):
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=ROOT, capture_output=True, text=True,
                          timeout=timeout, env={**os.environ})


def test_simulated_smoke_run_passes_every_check_and_keeps_evidence_local(tmp_path):
    real_log = ROOT / "logs" / "claim_audit.jsonl"
    before = real_log.read_bytes() if real_log.exists() else None
    out = tmp_path / "smoke"
    done = run("--simulate", "--out", str(out))
    assert done.returncode == 0, done.stderr[-3000:]
    report = json.loads((out / "smoke.json").read_text())
    assert report["mode"] == "simulated" and all(report["checks"].values()), report["checks"]
    assert report["totals"]["model_calls"] == 36 and report["tracing"] == {"traces": 0, "spans": 0, "exports": 0}
    assert report["privacy_check"] == "passed"
    assert {p.name for p in out.iterdir()} == {"smoke.json", "console.log", "access_audit.jsonl",
                                               "decision_log.jsonl"}
    assert (real_log.read_bytes() if real_log.exists() else None) == before     # real logs/ untouched
    assert "test-key-not-real" not in (out / "smoke.json").read_text() + done.stdout + done.stderr


def test_refuses_without_a_mode_an_unaffordable_budget_or_an_existing_out_dir(tmp_path):
    assert run().returncode == 2                                                   # a mode is required
    over = run("--allow-live", "--budget", "0.01", "--out", str(tmp_path / "x"))
    assert over.returncode == 2 and "exceeds the budget" in over.stderr and not (tmp_path / "x").exists()
    (tmp_path / "exists").mkdir()
    again = run("--simulate", "--out", str(tmp_path / "exists"))
    assert again.returncode == 2 and "never overwritten" in again.stderr
