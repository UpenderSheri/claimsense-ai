"""Authentication for the ClaimSense API (Milestone 4).

- Identities come from the instructor dataset (claimsense_data.json "users").
- Passwords are verified against Argon2 hashes stored in a gitignored
  credentials file (secrets/demo_credentials.json by default).
- Access tokens are HS256 JWTs signed with CLAIMSENSE_JWT_SECRET.
- The user's group is ALWAYS re-read from the instructor data. The "group"
  claim inside a token is informational only and never used to authorize.
"""

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = PROJECT_ROOT / "data" / "instructor" / "claimsense_data.json"
DEFAULT_CREDENTIALS_FILE = PROJECT_ROOT / "secrets" / "demo_credentials.json"

JWT_SECRET_ENV = "CLAIMSENSE_JWT_SECRET"
CREDENTIALS_FILE_ENV = "CLAIMSENSE_CREDENTIALS_FILE"
JWT_ALGORITHM = "HS256"
JWT_ISSUER = "claimsense-ai"
ACCESS_TOKEN_EXPIRE_MINUTES = 30
MIN_SECRET_BYTES = 32
REQUIRED_CLAIMS = ["sub", "iss", "iat", "exp"]

_password_hasher = PasswordHasher()


@dataclass(frozen=True)
class AuthenticatedUser:
    user_id: str
    name: str
    group: str


class TokenError(Exception):
    """A bearer token was missing or failed validation.

    `reason` is a short machine-readable code for audit logging.
    It is never returned to the client.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------------------
# Users and credentials
# ---------------------------------------------------------------------------

def load_users() -> dict:
    """Return the instructor users: {user_id: {"name": ..., "group": ...}}."""
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    return data["users"]


def get_user(user_id: str) -> AuthenticatedUser | None:
    """Look up a user in the instructor data (the authorization source)."""
    record = load_users().get(user_id)
    if record is None:
        return None
    return AuthenticatedUser(
        user_id=user_id,
        name=record["name"],
        group=record["group"],
    )


def credentials_file() -> Path:
    return Path(os.environ.get(CREDENTIALS_FILE_ENV, DEFAULT_CREDENTIALS_FILE))


def load_credentials() -> dict:
    """Return {user_id: argon2_hash} from the gitignored credentials file."""
    path = credentials_file()
    if not path.exists():
        raise RuntimeError(
            f"Credentials file not found: {path}. "
            "Run scripts/create_demo_credentials.py first."
        )
    return json.loads(path.read_text(encoding="utf-8"))


def hash_password(password: str) -> str:
    """Hash a password with Argon2 (used by the credentials script)."""
    return _password_hasher.hash(password)


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    # Used so unknown usernames take the same time as wrong passwords.
    return _password_hasher.hash("claimsense-dummy-password")


def _verify_password(password_hash: str, password: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def authenticate_user(username: str, password: str) -> AuthenticatedUser | None:
    """Return the user if the username/password pair is valid, else None.

    Unknown users and wrong passwords are indistinguishable to the caller.
    """
    user = get_user(username)
    password_hash = load_credentials().get(username) if user else None

    if user is None or password_hash is None:
        _verify_password(_dummy_hash(), password)
        return None

    if not _verify_password(password_hash, password):
        return None

    return user


# ---------------------------------------------------------------------------
# JWT tokens
# ---------------------------------------------------------------------------

def get_jwt_secret() -> str:
    secret = os.environ.get(JWT_SECRET_ENV, "")
    if len(secret.encode("utf-8")) < MIN_SECRET_BYTES:
        raise RuntimeError(
            f"{JWT_SECRET_ENV} must be set and at least "
            f"{MIN_SECRET_BYTES} bytes long."
        )
    return secret


def create_access_token(user: AuthenticatedUser) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.user_id,
        # Cognito-shaped group claim (SoW DEC-012), plus the original "group"
        # claim for compatibility. Both are informational only: authorization
        # always re-reads the user's group from the instructor data.
        "cognito:groups": [user.group],
        "group": user.group,
        "iss": JWT_ISSUER,
        "iat": now,
        "exp": now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str | None) -> AuthenticatedUser:
    """Validate a bearer token and return the user from instructor data.

    Raises TokenError with a reason code on any failure.
    """
    if not token:
        raise TokenError("missing_token")

    try:
        payload = jwt.decode(
            token,
            get_jwt_secret(),
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            options={"require": REQUIRED_CLAIMS},
        )
    except jwt.ExpiredSignatureError:
        raise TokenError("token_expired")
    except jwt.InvalidSignatureError:
        raise TokenError("invalid_signature")
    except jwt.InvalidAlgorithmError:
        raise TokenError("invalid_algorithm")
    except jwt.InvalidIssuerError:
        raise TokenError("invalid_issuer")
    except jwt.MissingRequiredClaimError:
        raise TokenError("missing_claim")
    except jwt.InvalidTokenError:
        raise TokenError("invalid_token")

    user = get_user(payload["sub"])
    if user is None:
        raise TokenError("unknown_user")

    return user


# ---------------------------------------------------------------------------
# FastAPI integration
# ---------------------------------------------------------------------------

# auto_error=False so a missing token goes through our own 401 path
# (and can be audited) instead of FastAPI's built-in response.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token", auto_error=False)


def credentials_exception(detail: str = "Could not validate credentials") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    request: Request,
    token: str | None = Depends(oauth2_scheme),
) -> AuthenticatedUser:
    """FastAPI dependency: require a valid bearer token, else HTTP 401."""
    try:
        user = decode_access_token(token)
    except TokenError as error:
        # Kept for the audit logger (Step 5); not sent to the client.
        request.state.auth_failure_reason = error.reason
        if error.reason == "missing_token":
            raise credentials_exception("Not authenticated")
        raise credentials_exception()

    request.state.user = user
    return user
