"""Load and check evaluation datasets (JSON Lines, one EvalCase per line)."""

import hashlib
import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from claimsense_eval.instructor_labels import INSTRUCTOR_LABELS
from claimsense_eval.schema import EvalCase

PROJECT_ROOT = Path(__file__).resolve().parents[1]
INSTRUCTOR_DATA = PROJECT_ROOT / "data" / "instructor" / "claimsense_data.json"


class DatasetError(ValueError):
    """The dataset is malformed or breaks a labelling rule."""


@dataclass(frozen=True)
class Dataset:
    path: str
    sha256: str
    cases: tuple[EvalCase, ...]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _known_users() -> set[str]:
    return set(json.loads(INSTRUCTOR_DATA.read_text(encoding="utf-8"))["users"])


def check_instructor_label(case: EvalCase) -> None:
    """An instructor case must match SoW Appendix B exactly (never edited)."""
    if case.case_id not in INSTRUCTOR_LABELS:
        raise DatasetError(f"{case.case_id}: not an Appendix B case, so it cannot carry an instructor label")
    claim_id, decision, _gate, net = INSTRUCTOR_LABELS[case.case_id]
    expected = case.expectations
    if case.input.claim_id != claim_id:
        raise DatasetError(f"{case.case_id}: claim must be {claim_id} (Appendix B)")
    if expected.decision != decision:
        raise DatasetError(f"{case.case_id}: instructor label is {decision!r}; it may not be changed")
    actual_net = None if expected.expected_net_payable_usd is None else Decimal(expected.expected_net_payable_usd)
    if (None if net is None else Decimal(net)) != actual_net:
        raise DatasetError(f"{case.case_id}: expected net payable must be the Appendix B figure")


def load_dataset(path) -> Dataset:
    path = Path(path)
    cases, seen = [], set()
    users = _known_users()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = EvalCase.model_validate(json.loads(line))
        except (json.JSONDecodeError, ValidationError) as error:
            raise DatasetError(f"{path.name}:{number}: {error}") from None
        if case.case_id in seen:
            raise DatasetError(f"{path.name}:{number}: duplicate case_id {case.case_id}")
        seen.add(case.case_id)
        if case.input.user not in users:
            raise DatasetError(f"{case.case_id}: unknown user {case.input.user!r} (identity pool only)")
        if case.label.source == "instructor":
            check_instructor_label(case)
        cases.append(case)
    if not cases:
        raise DatasetError(f"{path.name}: no cases")
    return Dataset(str(path), sha256_file(path), tuple(cases))


def verify_manifest(manifest_path) -> dict:
    """Check every dataset file listed in a manifest against its SHA-256."""
    manifest_path = Path(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for name, digest in manifest.get("files", {}).items():
        actual = sha256_file(manifest_path.parent / name)
        if actual != digest:
            raise DatasetError(f"{name}: hash does not match the manifest (dataset changed)")
    return manifest
