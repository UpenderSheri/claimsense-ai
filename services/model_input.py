"""Remove data that must never reach AI models (SoW data handling, DEC-005).

All functions return filtered copies; the original claim and policy records
are never modified, so RBAC, MCP, eligibility and audit logic keep using
the full data.
"""

import re

CLAIM_FIELDS_EXCLUDED = frozenset({"holder", "assigned_adjuster", "access"})
POLICY_FIELDS_EXCLUDED = frozenset({"holder_first", "holder_last"})
DOCUMENT_METADATA_EXCLUDED = frozenset({"uploaded_by"})
HOLDER_PLACEHOLDER = "[POLICYHOLDER]"


def claim_for_model(claim: dict) -> dict:
    """Copy of the claim without holder, adjuster, access and uploader data."""
    safe = {k: v for k, v in claim.items() if k not in CLAIM_FIELDS_EXCLUDED}
    if isinstance(safe.get("documents"), list):
        safe["documents"] = [
            {k: v for k, v in doc.items() if k not in DOCUMENT_METADATA_EXCLUDED}
            if isinstance(doc, dict) else doc
            for doc in safe["documents"]
        ]
    return safe


def policy_for_model(policy: dict) -> dict:
    """Copy of the policy without the holder's name."""
    return {k: v for k, v in policy.items() if k not in POLICY_FIELDS_EXCLUDED}


def redact_holder_names(text: str, claim: dict, policy: dict) -> str:
    """Replace the policyholder's name in free text with a placeholder.

    Case-insensitive, whole words only. The full name is replaced first so
    "Jane Doe" becomes one placeholder rather than two.
    """
    names = {claim.get("holder"), policy.get("holder_first"), policy.get("holder_last")}
    for name in sorted((n.strip() for n in names if n and n.strip()), key=len, reverse=True):
        text = re.sub(rf"\b{re.escape(name)}\b", HOLDER_PLACEHOLDER, text, flags=re.IGNORECASE)
    return text
