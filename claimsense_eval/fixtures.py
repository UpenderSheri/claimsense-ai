"""Controlled SYNTHETIC fixtures for evaluation runs (Step 5.4B).

A fixture bundle (evals/fixtures/*.json) adds claims, policies and OCR text
to a merged copy of the instructor dataset. The merged copy is written to a
temporary directory and served by the local MCP server through the
evaluation data override (services/data_source.py). Instructor data is
never modified.

Bundle format:
    {"bundle_id": "...", "synthetic": true, "description": "...",
     "claims": [<internal claim record with documents and access>],
     "policies": [<policy record>],
     "document_text": {"DOC-90001": "OCR text ..."}}
"""

import contextlib
import copy
import json
import os
from decimal import Decimal
from pathlib import Path

from services.data_source import DATA_FILE_ENV, DOCUMENT_TEXT_DIR_ENV, EVAL_MODE_ENV

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INSTRUCTOR_DATA = PROJECT_ROOT / "data" / "instructor" / "claimsense_data.json"
FIXTURE_DIR = PROJECT_ROOT / "evals" / "fixtures"


class FixtureError(ValueError):
    """A fixture bundle breaks a fixture rule."""


def contract_allows(group: str, user: str, claim: dict) -> bool:
    """SoW contract §3.2 (cms.get_claim) authorisation rules."""
    if group == "senior-adjuster":
        return True
    if group == "adjuster":
        return claim.get("assigned_adjuster") == user
    if group == "fraud-investigator":
        return Decimal(str(claim["fraud_risk_score"])) >= Decimal("0.50")
    if group == "total-loss-appraiser":
        estimate = Decimal(str(claim.get("repair_estimate_usd") or "0"))
        return claim.get("claim_status") == "Escalated" or estimate * 100 >= Decimal(str(claim["vehicle_acv_usd"])) * 75
    return False


def load_instructor_data() -> dict:
    return json.loads(INSTRUCTOR_DATA.read_text(encoding="utf-8"))


def load_bundle(name_or_path) -> dict:
    path = Path(name_or_path)
    if not path.is_absolute() and not path.exists():
        path = FIXTURE_DIR / path
    bundle = json.loads(path.read_text(encoding="utf-8"))
    validate_bundle(bundle, load_instructor_data())
    return bundle


def validate_bundle(bundle: dict, instructor: dict) -> None:
    name = bundle.get("bundle_id", "<unnamed>")
    if bundle.get("synthetic") is not True:
        raise FixtureError(f"{name}: fixture bundles must be marked \"synthetic\": true")
    taken_claims = {c["claim_id"] for c in instructor["claims"]}
    taken_policies = {p["policy_id"] for p in instructor["policies"]}
    taken_docs = {d["document_id"] for c in instructor["claims"] for d in c.get("documents") or []}
    policies = {p["policy_id"]: p for p in instructor["policies"]}
    for policy in bundle.get("policies", []):
        if policy["policy_id"] in taken_policies:
            raise FixtureError(f"{name}: policy {policy['policy_id']} already exists in the instructor data")
        policies[policy["policy_id"]] = policy
    users = instructor["users"]
    documents = {}
    for claim in bundle.get("claims", []):
        claim_id = claim["claim_id"]
        if claim_id in taken_claims:
            raise FixtureError(f"{name}: claim {claim_id} already exists in the instructor data")
        taken_claims.add(claim_id)
        if claim.get("policy_id") not in policies:
            raise FixtureError(f"{name}: claim {claim_id} references an unknown policy")
        for doc in claim.get("documents") or []:
            if doc["document_id"] in taken_docs or doc.get("claim_id") != claim_id:
                raise FixtureError(f"{name}: document {doc['document_id']} is reused or belongs to another claim")
            taken_docs.add(doc["document_id"])
            documents[doc["document_id"]] = doc
        access = claim.get("access") or {}
        if set(access) != set(users):
            raise FixtureError(f"{name}: claim {claim_id} needs an access entry for every user")
        for user, entry in access.items():
            if entry.get("allowed") is not contract_allows(users[user]["group"], user, claim):
                raise FixtureError(f"{name}: claim {claim_id}: access for {user} disagrees with contract §3.2")
    for doc_id in bundle.get("document_text", {}):
        doc = documents.get(doc_id)
        if doc is None:
            raise FixtureError(f"{name}: OCR text for unknown document {doc_id}")
        if doc.get("ocr_status") != "Completed":
            raise FixtureError(f"{name}: OCR text given for {doc_id}, which is not Completed")


def build_eval_data(bundles: list[dict], workdir) -> tuple[Path, Path]:
    """Write the merged dataset and the OCR text tree; return their paths."""
    workdir = Path(workdir)
    data = copy.deepcopy(load_instructor_data())
    text_dir = workdir / "document_text"
    text_dir.mkdir(parents=True, exist_ok=True)
    for bundle in bundles:
        validate_bundle(bundle, data)
        data["policies"].extend(copy.deepcopy(bundle.get("policies", [])))
        data["claims"].extend(copy.deepcopy(bundle.get("claims", [])))
        owners = {d["document_id"]: c["claim_id"] for c in bundle.get("claims", []) for d in c.get("documents") or []}
        for doc_id, text in bundle.get("document_text", {}).items():
            folder = text_dir / owners[doc_id]
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{doc_id}.txt").write_text(text, encoding="utf-8")
    data_file = workdir / "eval_data.json"
    data_file.write_text(json.dumps(data), encoding="utf-8")
    return data_file, text_dir


@contextlib.contextmanager
def environment(values: dict):
    """Set environment variables for the run and restore them afterwards."""
    saved = {key: os.environ.get(key) for key in values}
    try:
        for key, value in values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = str(value)
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def eval_data_environment(data_file: Path, text_dir: Path) -> dict:
    return {EVAL_MODE_ENV: "1", DATA_FILE_ENV: data_file, DOCUMENT_TEXT_DIR_ENV: text_dir}
