"""Role-based and claim-level authorization (Milestone 4).

Deterministic only: reads the instructor dataset, never calls agents or MCP.
Every check fails closed: anything unknown or missing is denied.

Two layers, both required:
1. Role: the user's CMS group (from the instructor data) must grant the
   requested permission.
2. Claim: the instructor's per-claim decision claims[].access[user_id]
   must say allowed == True.
"""

import json
from dataclasses import dataclass
from pathlib import Path

from services.data_source import data_file

DATA_FILE = (
    Path(__file__).resolve().parents[1]
    / "data"
    / "instructor"
    / "claimsense_data.json"
)

PERMISSION_REQUEST_RECOMMENDATION = "claims:recommend"

# The four CMS groups in the instructor dataset. All four may request a
# recommendation; which claims they can see is decided per claim below.
ROLE_PERMISSIONS = {
    "adjuster": {PERMISSION_REQUEST_RECOMMENDATION},
    "senior-adjuster": {PERMISSION_REQUEST_RECOMMENDATION},
    "fraud-investigator": {PERMISSION_REQUEST_RECOMMENDATION},
    "total-loss-appraiser": {PERMISSION_REQUEST_RECOMMENDATION},
}


@dataclass(frozen=True)
class AccessDecision:
    allowed: bool
    user_id: str
    claim_id: str
    group: str | None
    reason_code: str  # short code for audit logs
    reason: str       # human-readable; instructor wording where available


def load_data() -> dict:
    # Evaluation runs may substitute a fixture dataset (services/data_source.py).
    return json.loads(data_file(DATA_FILE).read_text(encoding="utf-8"))


def check_claim_access(
    user_id: str,
    claim_id: str,
    permission: str = PERMISSION_REQUEST_RECOMMENDATION,
) -> AccessDecision:
    """Decide whether user_id may perform `permission` on claim_id."""
    data = load_data()

    def decision(allowed, reason_code, reason, group=None):
        return AccessDecision(allowed, user_id, claim_id, group, reason_code, reason)

    # 1. The user must exist in the instructor data.
    user = data.get("users", {}).get(user_id)
    if user is None:
        return decision(False, "unknown_user", "User is not a known ClaimSense user.")

    # 2. The user's group must be a known CMS group with this permission.
    group = user.get("group")
    if group not in ROLE_PERMISSIONS:
        return decision(False, "unknown_group", f"Group '{group}' is not a recognised CMS group.", group)

    if permission not in ROLE_PERMISSIONS[group]:
        return decision(False, "missing_permission", f"Group '{group}' lacks permission '{permission}'.", group)

    # 3. The claim must exist.
    claim = next(
        (c for c in data.get("claims", []) if c.get("claim_id") == claim_id),
        None,
    )
    if claim is None:
        return decision(False, "unknown_claim", "Claim not found.", group)

    # 4. The instructor's per-claim decision for this user must allow access.
    entry = claim.get("access", {}).get(user_id)
    if not isinstance(entry, dict):
        return decision(False, "no_access_rule", "No access rule exists for this user on this claim.", group)

    reason = entry.get("reason") or "No reason recorded."
    if entry.get("allowed") is True:
        return decision(True, "allowed", reason, group)

    return decision(False, "denied_by_claim_rule", reason, group)


# --- Step 5.9: read helpers for the console (no new authorization logic) -------

ROLE_LABELS = {
    "adjuster": "Adjuster",
    "senior-adjuster": "Senior Adjuster",
    "fraud-investigator": "Fraud Investigator (SIU)",
    "total-loss-appraiser": "Total Loss Appraiser",
}


def user_profile(user_id: str) -> dict | None:
    """The user's own display name, group and role label, or None if unknown."""
    user = load_data().get("users", {}).get(user_id)
    if not isinstance(user, dict):
        return None
    group = user.get("group")
    return {"user_id": user_id, "name": user.get("name"), "group": group,
            "role": ROLE_LABELS.get(group, group)}


def accessible_claim_ids(user_id: str, permission: str = PERMISSION_REQUEST_RECOMMENDATION) -> list[str]:
    """Claim ids this user may act on: exactly the claims check_claim_access allows."""
    claim_ids = [c.get("claim_id") for c in load_data().get("claims", []) if c.get("claim_id")]
    return [claim_id for claim_id in claim_ids if check_claim_access(user_id, claim_id, permission).allowed]


def known_user_ids() -> list[str]:
    return sorted(load_data().get("users", {}))
