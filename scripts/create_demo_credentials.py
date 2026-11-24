"""Create demo login credentials for the ClaimSense API (Milestone 4).

Prompts for a password for each instructor user and writes ONLY Argon2
hashes to secrets/demo_credentials.json. Plaintext passwords are never
written to disk, printed, or logged.

Usage (from the project root):
    python scripts/create_demo_credentials.py              # all instructor users
    python scripts/create_demo_credentials.py alice bob    # selected users
    python scripts/create_demo_credentials.py --force      # replace existing file
"""

import argparse
import getpass
import json
import os
import subprocess
import sys
from pathlib import Path

# Allow `python scripts/create_demo_credentials.py` from the project root.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from services.auth import credentials_file, hash_password, load_users  # noqa: E402

SECRETS_DIR = PROJECT_ROOT / "secrets"
DOCKERIGNORE_FILE = PROJECT_ROOT / ".dockerignore"
DOCKERIGNORE_SECRETS_PATTERNS = {"secrets", "secrets/", "/secrets", "secrets/*", "secrets/**"}
MIN_PASSWORD_LENGTH = 12


def is_git_ignored(path: Path) -> bool:
    """True if Git ignores this path (git check-ignore exits 0)."""
    result = subprocess.run(
        ["git", "check-ignore", "--quiet", str(path)],
        cwd=PROJECT_ROOT,
        capture_output=True,
    )
    return result.returncode == 0


def is_docker_ignored() -> bool:
    """True if .dockerignore excludes the top-level secrets/ directory."""
    if not DOCKERIGNORE_FILE.exists():
        return False
    lines = DOCKERIGNORE_FILE.read_text(encoding="utf-8").splitlines()
    return any(line.strip() in DOCKERIGNORE_SECRETS_PATTERNS for line in lines)


def check_output_is_protected(output: Path) -> None:
    """Refuse to write credentials anywhere Git or Docker could pick them up."""
    if not output.is_relative_to(PROJECT_ROOT):
        return  # Outside the repo and the Docker build context.

    if not output.is_relative_to(SECRETS_DIR):
        sys.exit(f"Refusing to write credentials inside the project outside {SECRETS_DIR}.")
    if not is_git_ignored(output):
        sys.exit("Refusing to continue: secrets/ is not ignored by Git (.gitignore).")
    if not is_docker_ignored():
        sys.exit("Refusing to continue: secrets/ is not excluded by .dockerignore.")


def prompt_password(user_id: str) -> str:
    """Prompt (without echo) until a valid, confirmed password is entered."""
    while True:
        password = getpass.getpass(f"Password for {user_id}: ")
        if len(password) < MIN_PASSWORD_LENGTH:
            print(f"  Password must be at least {MIN_PASSWORD_LENGTH} characters.")
            continue
        if getpass.getpass(f"Confirm password for {user_id}: ") != password:
            print("  Passwords do not match. Try again.")
            continue
        return password


def write_credentials(output: Path, hashes: dict) -> None:
    """Write hashes atomically with owner-only permissions (0600)."""
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp_path = output.with_name(output.name + ".tmp")

    fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(hashes, file, indent=2)
        file.write("\n")

    os.replace(temp_path, output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "users",
        nargs="*",
        help="Instructor usernames to create (default: all instructor users).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Explicitly confirm replacing an existing credentials file.",
    )
    args = parser.parse_args()

    instructor_users = load_users()
    selected = args.users or list(instructor_users)

    unknown = [user for user in selected if user not in instructor_users]
    if unknown:
        sys.exit(
            f"Unknown user(s): {', '.join(unknown)}. "
            f"Valid users: {', '.join(instructor_users)}."
        )

    output = credentials_file().resolve()
    check_output_is_protected(output)

    if output.exists() and not args.force:
        sys.exit(
            f"{output} already exists. Re-run with --force to replace it. "
            "Existing credentials were not changed."
        )

    hashes = {}
    for user_id in selected:
        group = instructor_users[user_id]["group"]
        print(f"\n{user_id} ({group})")
        hashes[user_id] = hash_password(prompt_password(user_id))

    write_credentials(output, hashes)
    print(f"\nWrote Argon2 hashes for {len(hashes)} user(s) to {output}")


if __name__ == "__main__":
    main()
