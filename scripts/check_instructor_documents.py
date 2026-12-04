"""Fail fast when the instructor's claim PDFs are missing (Step 5.8, ADR-032).

Every document in the instructor inventory (data/instructor/claimsense_data.json)
must have its PDF where the MCP server reads it (mcp_server.server._pdf_paths).
Without them a clean checkout has no readable claim documents: the agents never
run and a live evaluation would be invalid. CI runs this before the offline tests
and before any paid call. Prints counts and document ids only, never content.

Exit codes: 0 = all present, 1 = missing PDFs.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcp_server.server import DOCUMENT_ROOT, _pdf_paths  # noqa: E402

INVENTORY = ROOT / "data" / "instructor" / "claimsense_data.json"


def missing_documents() -> tuple[int, list[str]]:
    data = json.loads(INVENTORY.read_text(encoding="utf-8"))
    documents = [(claim["claim_id"], doc["document_id"])
                 for claim in data["claims"] for doc in claim.get("documents") or []]
    missing = [doc_id for claim_id, doc_id in documents if doc_id not in _pdf_paths(claim_id)]
    return len(documents), missing


def main() -> int:
    total, missing = missing_documents()
    if missing:
        print(f"Missing {len(missing)} of {total} instructor claim PDFs under "
              f"{DOCUMENT_ROOT.relative_to(ROOT)}: {', '.join(missing[:10])}"
              f"{' ...' if len(missing) > 10 else ''}", file=sys.stderr)
        return 1
    print(f"Instructor claim PDFs: {total} of {total} present.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
