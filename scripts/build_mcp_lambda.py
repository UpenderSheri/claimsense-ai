"""Build the AWS Lambda ZIP for the ClaimSense MCP HTTP server (Step 9C-2).

Local only: downloads Python 3.12 / x86_64 wheels from PyPI and builds
build/mcp_lambda/claimsense-mcp-lambda.zip. Never contacts AWS.

Contents (allowlist only - nothing else can enter the ZIP):
- Python dependencies from requirements-mcp-lambda.txt (cp312, manylinux x86_64)
- mcp_server/{server,access,http_app,lambda_secrets}.py
- services/{auth,rbac,access_audit,request_context}.py
- data/instructor/claimsense_data.json and the synthetic claim PDFs
- run.sh (Lambda Web Adapter startup script, mode 0755)

The finished ZIP is then verified: no .env, secrets, logs, Git metadata,
tests, caches or bytecode; native libraries must be cp312/abi3 x86_64 Linux;
size within Lambda limits.

Usage:
    python scripts/build_mcp_lambda.py                    # build + verify
    python scripts/build_mcp_lambda.py --smoke-python /usr/bin/python3.12
        # additionally run the built ZIP via run.sh under Python 3.12 and
        # exercise tools/list and tools/call over HTTP on localhost
"""

import argparse
import fnmatch
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = PROJECT_ROOT / "requirements-mcp-lambda.txt"
RUN_SCRIPT = PROJECT_ROOT / "aws" / "lambda" / "run.sh"
DEFAULT_OUTPUT = PROJECT_ROOT / "build" / "mcp_lambda"
ZIP_NAME = "claimsense-mcp-lambda.zip"

PYTHON_VERSION = "3.12"
# Amazon Linux 2023 has glibc 2.34, so any manylinux tag up to 2.34 runs.
# pip treats each --platform as an exact tag, so list the common ones.
PLATFORMS = [
    "manylinux_2_34_x86_64",
    "manylinux_2_28_x86_64",
    "manylinux_2_17_x86_64",
    "manylinux2014_x86_64",
]

APP_FILES = [
    "mcp_server/server.py",
    "mcp_server/access.py",
    "mcp_server/http_app.py",
    "mcp_server/lambda_secrets.py",
    "services/auth.py",
    "services/rbac.py",
    "services/access_audit.py",
    "services/request_context.py",
    "services/model_input.py",  # server-side holder-name redaction (Step 5.3E)
    "services/data_source.py",  # evaluation data override; refused on Lambda (Step 5.4B)
    "data/instructor/claimsense_data.json",
]
DOCUMENTS_DIR = "data/instructor/session_pack/synthetic_documents/claims"

# Lambda quotas (docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html)
MAX_ZIPPED_DIRECT_UPLOAD = 50 * 1024 * 1024
MAX_UNZIPPED_INCL_LAYERS = 250 * 1024 * 1024
LAYER_HEADROOM = 20 * 1024 * 1024  # reserve for the Lambda Web Adapter layer

# Anywhere in the ZIP: credentials, environment files, VCS metadata, caches.
FORBIDDEN_ANYWHERE = [
    ".env", ".env.*", "*/.env", "*/.env.*", "*demo_credentials*", "*.jsonl",
    ".git/*", "*/.git/*", "__pycache__/*", "*/__pycache__/*", "*.pyc", "*/.pytest_cache/*",
]
# Top level only (project directories that must never ship; third-party
# packages may legitimately contain e.g. a "tests" subpackage).
FORBIDDEN_TOP_LEVEL = [
    "secrets/*", "logs/*", "tests/*", ".github/*", ".pytest_cache/*", "chroma_db/*", ".venv/*",
    "api/*", "mcp_client/*", "claimsense_agents/*", "scripts/*", "retrieval/*", "evals/*", "build/*",
]
FORBIDDEN_PATTERNS = FORBIDDEN_ANYWHERE + FORBIDDEN_TOP_LEVEL


class BuildError(RuntimeError):
    pass


def collect_app_files(root: Path = PROJECT_ROOT, require_documents: bool = True) -> list[tuple[Path, str]]:
    """(source, archive name) pairs for the application part of the ZIP."""
    files = [(root / name, name) for name in APP_FILES]
    missing = [name for source, name in files if not source.is_file()]
    if missing:
        raise BuildError(f"Missing application files: {missing}")

    pdfs = sorted((root / DOCUMENTS_DIR).glob("*/*.pdf"))
    if not pdfs and require_documents:
        raise BuildError(f"No claim PDFs found under {DOCUMENTS_DIR} (session_pack is untracked).")
    files += [(pdf, pdf.relative_to(root).as_posix()) for pdf in pdfs]
    return files


def install_dependencies(target: Path) -> None:
    """pip-install Linux x86_64 / cp312 wheels into target (PyPI only)."""
    command = [
        sys.executable, "-m", "pip", "install",
        "--requirement", str(REQUIREMENTS),
        "--target", str(target),
        *[arg for platform in PLATFORMS for arg in ("--platform", platform)],
        "--implementation", "cp",
        "--python-version", PYTHON_VERSION,
        "--only-binary=:all:",
        "--no-compile",
        "--quiet",
        "--disable-pip-version-check",
    ]
    subprocess.run(command, check=True)


def _add_file(archive: zipfile.ZipFile, source: Path, name: str, mode: int = 0o644) -> None:
    info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (0o100000 | mode) << 16  # regular file + permissions
    archive.writestr(info, source.read_bytes())


def write_zip(zip_path: Path, package_dir: Path, app_files: list[tuple[Path, str]],
              run_script: Path = RUN_SCRIPT) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w") as archive:
        for source in sorted(p for p in package_dir.rglob("*") if p.is_file()):
            name = source.relative_to(package_dir).as_posix()
            if "__pycache__/" in name or name.endswith(".pyc"):
                continue
            _add_file(archive, source, name)
        for source, name in app_files:
            _add_file(archive, source, name)
        script = run_script.read_bytes().replace(b"\r\n", b"\n")  # LF endings required
        info = zipfile.ZipInfo("run.sh", date_time=(2026, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = (0o100000 | 0o755) << 16
        archive.writestr(info, script)


def _native_library_problem(name: str) -> str | None:
    base = name.rsplit("/", 1)[-1]
    if not (base.endswith(".so") or ".so." in base):
        return None
    for bad in ("aarch64", "arm64", "darwin", "win_amd64", "musllinux"):
        if bad in base:
            return f"wrong platform native library: {name}"
    if "cpython-3" in base and "cpython-312" not in base:
        return f"wrong Python version native library: {name}"
    return None


def verify_zip(zip_path: Path) -> dict:
    """Check contents and limits. Returns sizes; raises BuildError on problems."""
    with zipfile.ZipFile(zip_path) as archive:
        infos = archive.infolist()
    names = [info.filename for info in infos]
    problems = []

    for name in names:
        # "tests/*" only matches names starting with "tests/" (top level).
        if any(fnmatch.fnmatch(name, pattern) for pattern in FORBIDDEN_PATTERNS):
            problems.append(f"forbidden file: {name}")
        native = _native_library_problem(name)
        if native:
            problems.append(native)

    for required in ["run.sh", "mcp_server/http_app.py", "data/instructor/claimsense_data.json"]:
        if required not in names:
            problems.append(f"missing required file: {required}")
    run_info = next((info for info in infos if info.filename == "run.sh"), None)
    if run_info is not None and (run_info.external_attr >> 16) & 0o111 == 0:
        problems.append("run.sh is not executable")

    compressed = zip_path.stat().st_size
    uncompressed = sum(info.file_size for info in infos)
    if compressed > MAX_ZIPPED_DIRECT_UPLOAD:
        problems.append(f"zipped size {compressed} exceeds the 50 MB direct-upload limit")
    if uncompressed > MAX_UNZIPPED_INCL_LAYERS - LAYER_HEADROOM:
        problems.append(f"unzipped size {uncompressed} leaves no room for the adapter layer (250 MB limit)")

    if problems:
        raise BuildError("ZIP verification failed:\n  " + "\n  ".join(problems))
    return {"files": len(names), "compressed_bytes": compressed, "uncompressed_bytes": uncompressed,
            "pdfs": sum(name.endswith(".pdf") for name in names)}


def smoke_test(zip_path: Path, python: str) -> dict:
    """Run the ZIP via run.sh under the given Python (3.12) on localhost and
    call tools/list and tools/call. Uses a throwaway JWT secret; prints no token."""
    sys.path.insert(0, str(PROJECT_ROOT))
    with tempfile.TemporaryDirectory() as tmp:
        task_root = Path(tmp) / "task"
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(task_root)
        for info in zipfile.ZipFile(zip_path).infolist():  # restore exec bits
            mode = (info.external_attr >> 16) & 0o777
            if mode:
                os.chmod(task_root / info.filename, mode)

        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        (bin_dir / "python3").symlink_to(python)  # run.sh calls python3

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        secret = secrets.token_urlsafe(48)
        env = {
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "HOME": tmp,
            "LAMBDA_TASK_ROOT": str(task_root),
            "AWS_LWA_PORT": str(port),
            "CLAIMSENSE_JWT_SECRET": secret,
            "CLAIMSENSE_ACCESS_AUDIT_SINK": "stdout",
            "CLAIMSENSE_MCP_ALLOWED_HOSTS": f"127.0.0.1:{port}",
            "PYTHONNOUSERSITE": "1",
        }
        log_path = Path(tmp) / "server.log"
        with open(log_path, "w") as log:
            proc = subprocess.Popen(["/bin/sh", str(task_root / "run.sh")], env=env,
                                    stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 60
            while True:
                if proc.poll() is not None:
                    raise BuildError("Smoke test: server exited during startup:\n"
                                     + log_path.read_text()[-1500:])
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise BuildError("Smoke test: server did not start within 60 s")
                    time.sleep(0.2)

            os.environ["CLAIMSENSE_JWT_SECRET"] = secret
            from services.auth import create_access_token, get_user
            bob = create_access_token(get_user("bob"))
            alice = create_access_token(get_user("alice"))

            import http.client

            def call(method, params, token=None, path="/mcp"):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                body = {"jsonrpc": "2.0", "id": 1, "method": method}
                if params is not None:
                    body["params"] = params
                conn.request("POST", path, json.dumps(body), headers)
                response = conn.getresponse()
                return response.status, json.loads(response.read() or b"null")

            def tool_payload(result):
                content = result["result"]
                return content.get("structuredContent") or json.loads(content["content"][0]["text"])

            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", "/")
            readiness_status = conn.getresponse().status

            _, listed = call("tools/list", None)
            tools = [tool["name"] for tool in listed["result"]["tools"]]
            claim_args = {"name": "get_claim", "arguments": {"claim_id": "CLM-2024-2019"}}
            bob_claim = tool_payload(call("tools/call", claim_args, bob)[1])
            alice_claim = tool_payload(call("tools/call", claim_args, alice)[1])
            anonymous = tool_payload(call("tools/call", claim_args)[1])
            docs = tool_payload(call("tools/call", {"name": "get_documents",
                                                    "arguments": {"claim_id": "CLM-2024-2019"}}, bob)[1])
            docs_version = docs.get("contract_version") if isinstance(docs, dict) else None
            docs = docs.get("documents", docs) if isinstance(docs, dict) else docs
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()

        server_log = log_path.read_text()
        python_version = subprocess.run([python, "-c", "import sys; print(sys.version.split()[0])"],
                                        capture_output=True, text=True).stdout.strip()
        audit_lines = [json.loads(l) for l in server_log.splitlines() if l.startswith("{")]
        return {
            "python": python_version,
            "readiness_GET_/": readiness_status,
            "tools": tools,
            "bob_get_claim": bob_claim.get("claim_id") or bob_claim.get("error", {}).get("code"),
            "bob_documents": len(docs) if isinstance(docs, list) else docs,
            "documents_contract_version": docs_version,
            "alice_get_claim": alice_claim.get("error", {}).get("code"),
            "no_token_get_claim": anonymous.get("error", {}).get("code"),
            "audit_records_on_stdout": len(audit_lines),
            "token_in_server_output": bob in server_log or alice in server_log,
            "secret_in_server_output": secret in server_log,
        }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build the ClaimSense MCP Lambda ZIP (local only).")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--smoke-python", help="Python 3.12 interpreter to smoke-test the built ZIP with.")
    args = parser.parse_args(argv)

    package_dir = args.output / "package"
    zip_path = args.output / ZIP_NAME
    if args.output.exists():
        shutil.rmtree(args.output)
    package_dir.mkdir(parents=True)

    try:
        app_files = collect_app_files()
        print(f"Installing dependencies for Python {PYTHON_VERSION} / x86_64 manylinux (glibc <= 2.34) ...")
        install_dependencies(package_dir)
        write_zip(zip_path, package_dir, app_files)
        report = verify_zip(zip_path)
    except (BuildError, subprocess.CalledProcessError) as error:
        print(f"Build failed: {error}", file=sys.stderr)
        return 1

    mb = 1024 * 1024
    print(f"Built {zip_path.relative_to(PROJECT_ROOT)}")
    print(f"  files: {report['files']} (claim PDFs: {report['pdfs']})")
    print(f"  compressed:   {report['compressed_bytes'] / mb:.1f} MB (limit 50 MB direct upload)")
    print(f"  uncompressed: {report['uncompressed_bytes'] / mb:.1f} MB (limit 250 MB incl. layers)")

    if args.smoke_python:
        try:
            result = smoke_test(zip_path, args.smoke_python)
        except BuildError as error:
            print(f"Smoke test failed: {error}", file=sys.stderr)
            return 1
        print("Smoke test:", json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
