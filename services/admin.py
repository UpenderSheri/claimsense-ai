"""Administrator permission (Step 11.5), separate from the claims RBAC.

An administrator may view and change application settings (today: the daily
recommendation limit). It grants NO claim access: claims stay governed by the
CMS groups in services/rbac.py, unchanged.

Administrators are listed in CLAIMSENSE_ADMIN_USERS (comma-separated user
ids). Unset or empty means nobody is an administrator (fail closed). The
deployment sets it to "bob".
"""

import os

ADMIN_USERS_ENV = "CLAIMSENSE_ADMIN_USERS"


def admin_users() -> set[str]:
    raw = os.environ.get(ADMIN_USERS_ENV) or ""
    return {name.strip() for name in raw.split(",") if name.strip()}


def is_admin(user_id: str | None) -> bool:
    return bool(user_id) and user_id in admin_users()
