"""Step 5.8 (ADR-032): the CI release gate, offline (no OpenAI, no AWS, no GitHub).

SoW D4 / architecture: "Build -> eval gate -> push ... No image reaches ECR
unless the gate is green." These tests pin the workflow structure that
guarantees it, the image identity between the gate and the push, the budget
protection, the least-privilege AWS proposal and the image's provenance.
"""

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from claimsense_eval import report as report_module
from claimsense_eval.cost import load_settings
from claimsense_eval.loader import load_dataset

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
JOBS = WORKFLOW["jobs"]
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
RELEASE = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main'"


def _steps(job):
    return JOBS[job]["steps"]


def _step(job, needle):
    found = [s for s in _steps(job) if needle in (s.get("run") or "") or needle in (s.get("uses") or "")]
    assert len(found) == 1, f"{job}: expected one step with {needle!r}"
    return found[0]


def _index(job, needle):
    return _steps(job).index(_step(job, needle))


def test_three_jobs_and_triggers():
    triggers = WORKFLOW.get("on", WORKFLOW.get(True))
    assert set(JOBS) == {"test", "eval-gate", "publish"}
    assert {"push", "pull_request", "workflow_dispatch"} <= set(triggers)
    assert JOBS["eval-gate"]["needs"] == "test"
    assert JOBS["publish"]["needs"] == "eval-gate"


@pytest.mark.parametrize("job", ["eval-gate", "publish"])
def test_release_jobs_run_only_on_a_manual_release_from_main(job):
    assert RELEASE in " ".join(JOBS[job]["if"].split())
    assert JOBS[job]["environment"] == "release"


def test_a_failed_or_skipped_gate_cannot_publish():
    condition = " ".join(JOBS["publish"]["if"].split())
    assert "needs.eval-gate.result == 'success'" in condition
    # Status functions would let publish run after a failed, skipped or cancelled gate.
    assert not re.search(r"\b(always|failure|cancelled)\s*\(", condition)
    for job in ("eval-gate", "publish"):
        assert "continue-on-error" not in JOBS[job]
        assert all("continue-on-error" not in step for step in _steps(job))


def test_the_gate_step_fails_the_job_on_any_mandatory_failure():
    run_step = _step("eval-gate", "run_live_evaluation.py run")["run"]
    assert "--allow-live" in run_step and '--budget "$EVAL_BUDGET_USD"' in run_step
    assert "evals/datasets/acceptance_150.jsonl" in run_step
    check = _step("eval-gate", "run_live_evaluation.py check")["run"]
    assert 'exit "${PIPESTATUS[0]}"' in check
    # The check's exit code survives the `tee`: simulate `check` exiting 4 (a mandatory failure) and 0.
    for code in (4, 0):
        script = re.sub(r"docker run .*?\\\n\s*python scripts/run_live_evaluation.py check[^|]*",
                        f"sh -c 'echo problem; exit {code}' ", check, flags=re.S)
        result = subprocess.run(["bash", "-e", "-c", script], cwd=ROOT / "tests", capture_output=True)
        (ROOT / "tests" / "check.txt").unlink(missing_ok=True)
        assert result.returncode == code


def test_the_image_is_built_once_and_published_only_after_the_gate():
    build = _index("eval-gate", "docker build")
    evaluate = _index("eval-gate", "run_live_evaluation.py run")
    gate = _index("eval-gate", "run_live_evaluation.py check")
    save = _index("eval-gate", "docker save")
    upload_image = [i for i, s in enumerate(_steps("eval-gate")) if "gated-image" in str(s.get("with", {}))]
    assert build < evaluate < gate < save and upload_image and min(upload_image) > gate
    # The evaluation runs INSIDE the release image.
    assert '"$IMAGE"' in _step("eval-gate", "run_live_evaluation.py run")["run"]
    publish = " ".join(s.get("run") or "" for s in _steps("publish"))
    assert "docker build" not in publish                      # never rebuilt
    assert "docker load" in publish and "image-id.txt" in publish and "image.revision" in publish
    assert 'claimsense/agents:$GITHUB_SHA"' in publish         # immutable commit-SHA tag only


def test_oidc_only_where_needed_and_no_long_lived_aws_keys():
    assert WORKFLOW["permissions"] == {"contents": "read"}
    assert JOBS["publish"]["permissions"] == {"contents": "read", "id-token": "write"}
    assert all("permissions" not in JOBS[j] for j in ("test", "eval-gate"))
    text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "AWS_ACCESS_KEY_ID" not in text and "AWS_SECRET_ACCESS_KEY" not in text
    assert "role-to-assume" in str(_step("publish", "configure-aws-credentials"))


def test_the_openai_key_reaches_only_the_eval_gate():
    for job in ("test", "publish"):
        assert "OPENAI_API_KEY }}" not in json.dumps(JOBS[job])
    assert _step("test", "pytest")["env"] == {"OPENAI_API_KEY": "", "OPENAI_BASE_URL": "http://127.0.0.1:9"}


def test_ci_budget_keeps_the_pre_start_protection():
    budget = float(JOBS["eval-gate"]["env"]["EVAL_BUDGET_USD"])
    settings = load_settings()
    cases = len(load_dataset(ROOT / "evals/datasets/acceptance_150.jsonl").cases)
    estimate = cases * settings["estimated_cost_per_claim_usd"]
    assert estimate == pytest.approx(1.50) and settings["estimated_cost_per_claim_usd"] == 0.01   # unchanged
    assert estimate <= budget <= 1.60     # starts (a $0.50 cap is refused before any call) and is the accepted cap
    assert JOBS["eval-gate"]["concurrency"]["cancel-in-progress"] is False


def test_python_pinned_to_the_accepted_environment():
    assert WORKFLOW["env"]["PYTHON_VERSION"] == "3.14.2"
    # actions/setup-python publishes 3.14.2 for Ubuntu 22.04/24.04 only; ubuntu-latest (26.04) lacks it.
    assert {job["runs-on"] for job in JOBS.values()} == {"ubuntu-24.04"}
    assert re.search(r"^FROM python:3\.14\.2-slim$", DOCKERFILE, re.M)


def test_image_runs_the_api_and_holds_no_secret():
    assert 'CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]' in DOCKERFILE
    for line in DOCKERFILE.splitlines():
        if line.startswith(("ENV", "ARG")) or line.startswith("    "):
            assert not re.search(r"KEY|SECRET|TOKEN|PASSWORD", line.split("#")[0]), line
    ignored = set((ROOT / ".dockerignore").read_text(encoding="utf-8").split())
    assert {".env", "secrets", "logs", "reports", "aws/evidence", ".git"} <= ignored


def test_aws_proposal_is_least_privilege_and_holds_no_account_id():
    trust = json.loads((ROOT / "aws/iam/github-oidc-ecr-push-trust-policy.json").read_text())
    [statement] = trust["Statement"]
    assert statement["Action"] == "sts:AssumeRoleWithWebIdentity"
    assert statement["Condition"]["StringEquals"] == {
        "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
        "token.actions.githubusercontent.com:sub": "repo:UpenderSheri@332938610/claimsense-ai@1383464714:environment:release"}
    push = json.loads((ROOT / "aws/iam/claimsense-ecr-push-policy.json").read_text())
    token, repo = push["Statement"]
    assert token["Action"] == "ecr:GetAuthorizationToken"
    assert set(repo["Action"]) == {"ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload",
                                   "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage"}
    assert repo["Resource"].endswith(":repository/claimsense/agents")
    for text in (json.dumps(trust), json.dumps(push)):
        assert not re.search(r"\d{12}", text) and "*\"" not in text.replace('"Resource": "*"', "")


# --- provenance inside the release image (no git, no .git) ------------------------

SHA = "a" * 40


def test_git_state_in_a_checkout_is_unchanged():
    state = report_module.git_state()
    assert re.fullmatch(r"[0-9a-f]{40}", state["sha"]) and isinstance(state["dirty"], bool)
    assert "source" not in state


def test_git_state_in_the_image_uses_the_build_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(report_module, "PROJECT_ROOT", tmp_path)         # not a git work tree
    monkeypatch.setenv("CLAIMSENSE_SOURCE_COMMIT", SHA)
    assert report_module.git_state() == {"sha": SHA, "dirty": False, "source": "image_build_commit"}


@pytest.mark.parametrize("baked", ["", "not-a-sha", "a" * 39])
def test_git_state_without_a_valid_build_commit_is_dirty(tmp_path, monkeypatch, baked):
    monkeypatch.setattr(report_module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("CLAIMSENSE_SOURCE_COMMIT", baked)
    assert report_module.git_state() == {"sha": None, "dirty": True}   # a live run then refuses


def test_git_state_without_a_git_executable(tmp_path, monkeypatch):
    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")
    monkeypatch.setattr(report_module.subprocess, "run", no_git)
    monkeypatch.setenv("CLAIMSENSE_SOURCE_COMMIT", SHA)
    assert report_module.git_state()["sha"] == SHA
    monkeypatch.delenv("CLAIMSENSE_SOURCE_COMMIT")
    assert report_module.git_state() == {"sha": None, "dirty": True}


# --- Instructor claim PDFs (Step 5.8 CI fix) ------------------------------------------

CHECK = "scripts/check_instructor_documents.py"


def test_test_job_has_full_history_and_requires_the_pdfs_before_the_suite():
    assert _steps("test")[0]["with"] == {"fetch-depth": 0}
    assert _index("test", CHECK) < _index("test", "pytest")


def test_eval_gate_requires_the_pdfs_before_any_paid_call_and_inside_the_image():
    checks = [i for i, s in enumerate(_steps("eval-gate")) if CHECK in (s.get("run") or "")]
    assert len(checks) == 2
    paid = [_index("eval-gate", "retrieval/ingest.py"), _index("eval-gate", "run_live_evaluation.py run")]
    assert checks[0] < min(paid)                                   # in the checkout, before the index build
    assert _index("eval-gate", "docker build") < checks[1] < paid[1]   # in the built image, before the evaluation
    assert '"$IMAGE"' in _steps("eval-gate")[checks[1]]["run"]


def test_the_pdf_check_fails_when_any_inventory_pdf_is_missing(monkeypatch, capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("check_docs", ROOT / CHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.main() == 0                                      # this checkout has all 74
    assert "74 of 74" in capsys.readouterr().out
    monkeypatch.setattr(module, "_pdf_paths", lambda claim_id: {})
    assert module.main() == 1
    assert "Missing 74 of 74" in capsys.readouterr().err


def test_image_applies_debian_security_updates_without_touching_python():
    """ECR scan of the first release image: stale Debian layer (10 critical, 55 high)."""
    update = DOCKERFILE.index("apt-get upgrade -y")
    assert DOCKERFILE.index("FROM python:3.14.2-slim") < update < DOCKERFILE.index("pip install")
    assert "rm -rf /var/lib/apt/lists/*" in DOCKERFILE
    assert "requirements.txt" in DOCKERFILE and "pip install --upgrade" not in DOCKERFILE
