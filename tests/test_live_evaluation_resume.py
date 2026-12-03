"""Step 5.7B.3B: scripts/run_live_evaluation.py --resume, against the local
simulated OpenAI server (no network, no cost)."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "run_live_evaluation.py"


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=ROOT, capture_output=True, text=True,
                          timeout=600, env={**os.environ})


@pytest.fixture(scope="module")
def complete_run(tmp_path_factory):
    out = tmp_path_factory.mktemp("eval") / "run"
    done = run("run", "--simulate", "--limit", "6", "--out", str(out))
    assert done.returncode == 0, done.stderr[-3000:]
    return out


def interrupted_copy(complete_run, tmp_path, keep=3, old_format=False):
    """The run as it would look after an interruption after `keep` cases."""
    out = tmp_path / "run"
    shutil.copytree(complete_run, out)
    lines = (out / "checkpoint.jsonl").read_text().splitlines()
    (out / "checkpoint.jsonl").write_text("\n".join(lines[:keep]) + "\n")
    for name in ("report.json", "report.md"):
        (out / name).unlink()
    meta = json.loads((out / "run.json").read_text())
    meta["finished"] = None
    if old_format:                         # run r3 was started before --resume existed
        meta.pop("segments")
    (out / "run.json").write_text(json.dumps(meta))
    return out, lines[:keep]


def test_resume_runs_only_the_missing_cases_and_keeps_earlier_records(complete_run, tmp_path):
    out, kept = interrupted_copy(complete_run, tmp_path, old_format=True)
    done = run("run", "--simulate", "--resume", "--out", str(out), "--prior-unrecorded-usd", "0.01")
    assert done.returncode == 0, done.stderr[-3000:]
    lines = (out / "checkpoint.jsonl").read_text().splitlines()
    assert lines[:3] == kept                                          # earlier records unchanged
    ids = [json.loads(line)["case_id"] for line in lines]
    assert len(ids) == 6 == len(set(ids))                             # no duplicates, nothing missing
    meta = json.loads((out / "run.json").read_text())
    first, second = meta["segments"]
    assert first["audit_evidence"].startswith("NOT PRESERVED") and first["cases"] == 3
    assert second["resumed_after"] == 3 and second["cases"] == 3 and second["prior_unrecorded_usd"] == 0.01
    report = json.loads((out / "report.json").read_text())
    assert sum(report["aggregates"]["status_counts"].values()) == 6 and len(report["run"]["segments"]) == 2
    assert any("2 segments" in w and "NOT preserved for segment(s) 1" in w for w in report["gate"]["warnings"])
    assert (out / "lifecycle-segment-2.jsonl").exists()
    assert list((out / "audit").glob("segment-2-*.jsonl"))            # audit persisted for the new segment


def test_new_runs_persist_audit_and_lifecycle_incrementally(complete_run):
    rows = [json.loads(line) for line in (complete_run / "lifecycle-segment-1.jsonl").read_text().splitlines()]
    assert rows[0]["label"] == "start" and rows[-1]["label"] == "segment end"
    assert rows[-1]["tracing"] == {"traces": 0, "spans": 0, "exports": 0}
    access = (complete_run / "audit" / "segment-1-access_audit.jsonl").read_text().splitlines()
    assert access and not any("privacy_blocked" in line for line in access)


@pytest.mark.parametrize("damage, message", [
    (lambda out: open(out / "checkpoint.jsonl", "a").write(
        (out / "checkpoint.jsonl").read_text().splitlines()[0] + "\n"), "duplicate case ids"),
    (lambda out: open(out / "checkpoint.jsonl", "a").write('{"case_id": "W1-\n'), "not valid JSON"),
    (lambda out: edit_meta(out, dataset_sha256="0" * 64), "dataset changed"),
    (lambda out: edit_meta(out, mode="live"), "does not match"),
    (lambda out: edit_meta(out, commit="8f2b99a2617c89411557cf23eb9193ce33bb6b65", segments=[]),
     "code changed since 8f2b99a2617c outside the execution script"),
])
def test_incompatible_checkpoints_are_refused(complete_run, tmp_path, damage, message):
    out, kept = interrupted_copy(complete_run, tmp_path)
    damage(out)
    before = (out / "checkpoint.jsonl").read_text()
    done = run("run", "--simulate", "--resume", "--out", str(out))
    assert done.returncode == 2 and message in done.stderr, done.stderr[-2000:]
    assert (out / "checkpoint.jsonl").read_text() == before               # nothing appended


def test_a_complete_run_is_not_resumed(complete_run, tmp_path):
    out = tmp_path / "run"
    shutil.copytree(complete_run, out)
    done = run("run", "--simulate", "--resume", "--out", str(out))
    assert done.returncode == 2 and "already in the checkpoint" in done.stderr


def edit_meta(out, **changes):
    meta = json.loads((out / "run.json").read_text())
    meta.update(changes)
    (out / "run.json").write_text(json.dumps(meta))


def test_repetition_series_signals_completion_by_file_not_process_pattern():
    """Step 5.7B.4M: the waiting mechanism cannot match its own process."""
    text = (ROOT / "scripts" / "run_repetitions.sh").read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "pgrep" not in code and "pkill" not in code and "ps " not in code
    assert '.series.done"' in code and '.series.pid"' in code
    assert "--allow-live" in code and "--resume" not in code              # never resumes automatically
