"""Get a ClaimSense JWT for a real user, for CLI use (Milestone 4, Step 9A).

Prompts for the password without echo and prints ONLY the access token to
stdout, so it can be captured:

    export CLAIMSENSE_ACCESS_TOKEN=$(python scripts/get_token.py bob)

Uses the same credentials (Argon2 hashes) and JWT secret as the API. The
login is audited like an API login. The password is never printed or logged.
There is no service/superuser token: every token belongs to a real user and
expires after 30 minutes.

Exit codes: 0 token printed, 1 login failed, 2 configuration error.
"""

import argparse
import getpass
import sys
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(PROJECT_ROOT / ".env")

from services.access_audit import log_access_event  # noqa: E402
from services.auth import authenticate_user, create_access_token  # noqa: E402

ACTION = "cli:get_token"


def main(argv=None, password_prompt=getpass.getpass) -> int:
    parser = argparse.ArgumentParser(description="Print a ClaimSense JWT for a real user.")
    parser.add_argument("username", help="Instructor username, e.g. alice or bob.")
    args = parser.parse_args(argv)
    request_id = uuid.uuid4().hex

    try:
        password = password_prompt(f"Password for {args.username}: ")
        user = authenticate_user(args.username, password)
        token = create_access_token(user) if user else None
    except Exception as error:  # e.g. credentials file or JWT secret missing
        print(f"Login failed: configuration error ({type(error).__name__}).", file=sys.stderr)
        return 2

    if token is None:
        log_access_event("login", action=ACTION, attempted_user_id=args.username,
                         result="denied", reason_code="invalid_credentials", request_id=request_id)
        print("Login failed.", file=sys.stderr)
        return 1

    log_access_event("login", action=ACTION, user_id=user.user_id, user_group=user.group,
                     result="allowed", request_id=request_id)
    print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
