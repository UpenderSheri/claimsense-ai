"""Step 9C-2: Lambda ZIP packaging rules (no network, no AWS).

The real build (pip download of cp312 wheels) is run manually with
`python scripts/build_mcp_lambda.py`; these tests cover the allowlist,
exclusion and verification logic with small synthetic packages.
"""

import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from scripts import build_mcp_lambda as build

ROOT = Path(__file__).resolve().parents[1]


def pins(path):
    result = {}
    for line in path.read_text().splitlines():
        line = line.split("#")[0].strip()
        if "==" in line:
            name, version = line.split("==")
            result[name.strip().lower()] = version.strip()
    return result


# --- Requirements -------------------------------------------------------------------

def test_lambda_requirements_are_minimal_and_match_main_pins():
    lambda_pins = pins(ROOT / "requirements-mcp-lambda.txt")
    main_pins = pins(ROOT / "requirements.txt")

    assert set(lambda_pins) == {"mcp", "pymupdf", "pyjwt", "argon2-cffi", "fastapi", "uvicorn",
                                "opentelemetry-api"}   # transitive of fastapi, pinned (release image version)
    for name, version in lambda_pins.items():
        assert main_pins.get(name) == version, f"{name} pin differs from requirements.txt"
    for heavy in ("openai", "openai-agents", "chromadb", "boto3", "jupyterlab", "pytest"):
        assert heavy not in lambda_pins


# --- Allowlist -----------------------------------------------------------------------

def test_app_files_are_an_explicit_allowlist():
    files = build.collect_app_files(require_documents=False)
    names = [name for _, name in files]

    assert names[: len(build.APP_FILES)] == build.APP_FILES
    extra = names[len(build.APP_FILES):]
    assert all(re.fullmatch(r"data/instructor/session_pack/synthetic_documents/claims/[^/]+/[^/]+\.pdf", n)
               for n in extra)
    for forbidden_prefix in ("api/", "mcp_client/", "claimsense_agents/", "scripts/", "tests/",
                             "secrets/", "logs/", ".env", "retrieval/"):
        assert not any(n.startswith(forbidden_prefix) for n in names)
    assert "mcp_server/client.py" not in names  # unused legacy client is not shipped


def test_missing_documents_fail_the_build_by_default(tmp_path):
    for name in build.APP_FILES:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x")
    with pytest.raises(build.BuildError):
        build.collect_app_files(tmp_path)
    assert len(build.collect_app_files(tmp_path, require_documents=False)) == len(build.APP_FILES)


# --- ZIP writing and verification ----------------------------------------------------

@pytest.fixture
def fake_build(tmp_path):
    package = tmp_path / "package"
    (package / "somelib" / "tests").mkdir(parents=True)
    (package / "somelib" / "__init__.py").write_text("")
    (package / "somelib" / "tests" / "test_inside_dependency.py").write_text("")  # allowed
    (package / "somelib" / "_native.cpython-312-x86_64-linux-gnu.so").write_bytes(b"\0")
    (package / "somelib" / "__pycache__").mkdir()
    (package / "somelib" / "__pycache__" / "x.cpython-312.pyc").write_bytes(b"\0")  # skipped

    app_files = [(tmp_path / "app.py", "mcp_server/http_app.py"),
                 (tmp_path / "data.json", "data/instructor/claimsense_data.json")]
    for source, _ in app_files:
        source.write_text("{}")
    run_sh = tmp_path / "run.sh"
    run_sh.write_bytes(b"#!/bin/sh\r\nexec python3 -m uvicorn x:app\r\n")  # CRLF on purpose
    return {"package": package, "app_files": app_files, "run_sh": run_sh, "zip": tmp_path / "out.zip"}


def test_clean_zip_verifies_and_is_lambda_ready(fake_build):
    build.write_zip(fake_build["zip"], fake_build["package"], fake_build["app_files"], fake_build["run_sh"])
    report = build.verify_zip(fake_build["zip"])

    with zipfile.ZipFile(fake_build["zip"]) as archive:
        names = archive.namelist()
        run_info = archive.getinfo("run.sh")
        run_bytes = archive.read("run.sh")
    assert "somelib/__pycache__/x.cpython-312.pyc" not in names
    assert "somelib/tests/test_inside_dependency.py" in names
    assert (run_info.external_attr >> 16) & 0o777 == 0o755
    assert b"\r\n" not in run_bytes
    assert report["files"] == len(names)


FORBIDDEN_ENTRIES = [
    ".env", ".env.production", "secrets/demo_credentials.json", "logs/access_audit.jsonl",
    "tests/test_auth.py", ".git/HEAD", "pkg/.git/config", "pkg/__pycache__/m.cpython-312.pyc",
    "module.pyc", "api/main.py", "mcp_client/client.py", "claimsense_agents/run_claim_workflow.py",
    "scripts/get_token.py", "chroma_db/index.bin", "build/old.zip",
    "lib/_x.cpython-314-x86_64-linux-gnu.so", "lib/_x.cpython-312-aarch64-linux-gnu.so",
    "lib/_x.cpython-312-darwin.so", "lib/_x.musllinux.so",
]


@pytest.mark.parametrize("entry", FORBIDDEN_ENTRIES)
def test_forbidden_entries_fail_verification(fake_build, entry):
    build.write_zip(fake_build["zip"], fake_build["package"], fake_build["app_files"], fake_build["run_sh"])
    with zipfile.ZipFile(fake_build["zip"], "a") as archive:
        archive.writestr(entry, "x")
    with pytest.raises(build.BuildError) as error:
        build.verify_zip(fake_build["zip"])
    assert entry in str(error.value)


def test_non_executable_or_missing_run_sh_fails(fake_build, tmp_path):
    zip_path = tmp_path / "bad.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("mcp_server/http_app.py", "")
        archive.writestr("data/instructor/claimsense_data.json", "{}")
        info = zipfile.ZipInfo("run.sh")
        info.external_attr = (0o100000 | 0o644) << 16
        archive.writestr(info, "#!/bin/sh\n")
    with pytest.raises(build.BuildError, match="not executable"):
        build.verify_zip(zip_path)


def test_size_limits_are_enforced(fake_build, monkeypatch):
    build.write_zip(fake_build["zip"], fake_build["package"], fake_build["app_files"], fake_build["run_sh"])
    monkeypatch.setattr(build, "MAX_ZIPPED_DIRECT_UPLOAD", 10)
    with pytest.raises(build.BuildError, match="50 MB"):
        build.verify_zip(fake_build["zip"])


# --- run.sh and Lambda Web Adapter contract -------------------------------------------

def test_run_sh_matches_lambda_web_adapter_contract():
    script = (ROOT / "aws" / "lambda" / "run.sh").read_bytes()
    text = script.decode()
    assert b"\r\n" not in script
    assert text.startswith("#!/bin/sh\n")
    assert "mcp_server.http_app:app" in text
    assert "${AWS_LWA_PORT:-${PORT:-8080}}" in text  # adapter default port 8080
    assert "LAMBDA_TASK_ROOT" in text


def test_app_code_compiles_under_python_312():
    python312 = shutil.which("python3.12")
    if python312 is None:
        pytest.skip("python3.12 not installed")
    sources = [str(ROOT / name) for name in build.APP_FILES if name.endswith(".py")]
    code = "import sys\nfor f in sys.argv[1:]: compile(open(f).read(), f, 'exec')"
    result = subprocess.run([python312, "-c", code, *sources], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_existing_local_build_passes_verification():
    zip_path = build.DEFAULT_OUTPUT / build.ZIP_NAME
    if not zip_path.exists():
        pytest.skip("no local build (run scripts/build_mcp_lambda.py)")
    report = build.verify_zip(zip_path)
    assert report["pdfs"] > 0
    assert report["compressed_bytes"] < build.MAX_ZIPPED_DIRECT_UPLOAD
