"""Step 5.3C: OCR text suppression at the MCP server boundary (contract §3.4:
"ocr_text is null unless ocr_status is Completed").

Calls the real get_documents tool (JWT verification + claim RBAC + audit)
over temporary PDFs. Uses the instructor claim with a Pending document; the
PDF texts are synthetic markers. No subprocess, no OpenAI.
"""

import json

import pymupdf
import pytest

import mcp_server.server as server
from services.access_audit import CONTRACT_VERSION
from test_mcp_server_auth import call, mcp_env  # noqa: F401  (fixture re-export)

CLAIM_ID = "CLM-2024-2749"       # has a Pending DAMAGE_PHOTOS document
OTHER_CLAIM_DOC = "DOC-00007"    # belongs to CLM-2024-1873
PENDING_MARKER = "PENDING-OCR-TEXT-MUST-NOT-LEAVE-THE-SERVER"


def write_pdf(path, text):
    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), text)
    pdf.save(path)
    pdf.close()


@pytest.fixture
def pdf_store(tmp_path, monkeypatch):
    data = json.loads(server.DATA_FILE.read_text(encoding="utf-8"))
    claim = next(c for c in data["claims"] if c["claim_id"] == CLAIM_ID)
    folder = tmp_path / CLAIM_ID
    folder.mkdir()
    for record in claim["documents"]:
        marker = PENDING_MARKER if record["ocr_status"] != "Completed" else f"TEXT-OF-{record['document_id']}"
        write_pdf(folder / f"{record['document_id']}_{record['document_type']}.pdf", marker)
    write_pdf(folder / f"{OTHER_CLAIM_DOC}_REPAIR_ESTIMATE.pdf", "STRAY-FILE-FROM-ANOTHER-CLAIM")
    monkeypatch.setattr(server, "DOCUMENT_ROOT", tmp_path)

    opened = []
    real_open = server.pymupdf.open
    monkeypatch.setattr(server.pymupdf, "open", lambda path, *a, **k: opened.append(path.name) or real_open(path, *a, **k))
    return {"claim": claim, "opened": opened}


def reader_for(claim):
    return next(user for user, entry in claim["access"].items() if entry["allowed"])


def outsider_for(claim):
    return next(user for user, entry in claim["access"].items() if not entry["allowed"])


def test_pending_text_is_null_and_never_read(mcp_env, pdf_store):  # noqa: F811
    claim = pdf_store["claim"]
    token = mcp_env["token"](reader_for(claim))
    envelope = call("get_documents", CLAIM_ID, token)
    assert envelope["contract_version"] == CONTRACT_VERSION and envelope["claim_id"] == CLAIM_ID
    documents = envelope["documents"]
    assert envelope["count"] == len(documents)
    assert all("uploaded_by" not in d for d in documents)  # withheld (G-01)

    by_id = {d["document_id"]: d for d in documents}
    inventory = {d["document_id"]: d for d in claim["documents"]}
    assert set(by_id) == set(inventory)  # contract ids, inventory only
    for doc_id, record in inventory.items():
        served = by_id[doc_id]
        assert served["ocr_status"] == record["ocr_status"]
        assert served["document_type"] == record["document_type"]
        if record["ocr_status"] == "Completed":
            assert served["ocr_text_available"] is True
            assert f"TEXT-OF-{doc_id}" in served["content"]
        else:
            assert served["ocr_text_available"] is False
            assert served["content"] is None
    assert any(d["ocr_status"] == "Pending" for d in documents)
    assert PENDING_MARKER not in json.dumps(documents)
    assert not any(name.startswith(tuple(i for i, r in inventory.items() if r["ocr_status"] != "Completed"))
                   for name in pdf_store["opened"])  # the pending PDF is never even opened


def test_files_outside_the_claim_inventory_are_never_served(mcp_env, pdf_store):  # noqa: F811
    token = mcp_env["token"](reader_for(pdf_store["claim"]))
    documents = call("get_documents", CLAIM_ID, token)["documents"]
    assert OTHER_CLAIM_DOC not in {d["document_id"] for d in documents}
    assert "STRAY-FILE" not in json.dumps(documents)


def test_rbac_and_audit_still_apply_to_documents(mcp_env, pdf_store):  # noqa: F811
    claim = pdf_store["claim"]
    denied = call("get_documents", CLAIM_ID, mcp_env["token"](outsider_for(claim)), request_id="r-deny")
    assert isinstance(denied, dict) and denied["error"]["code"] == "FORBIDDEN"
    assert pdf_store["opened"] == []  # no document is read for a denied caller

    call("get_documents", CLAIM_ID, mcp_env["token"](reader_for(claim)), request_id="r-ok")
    records = [(r["tool"], r["request_id"], r["result"]) for r in mcp_env["records"]()]
    assert records == [("get_documents", "r-deny", "denied"), ("get_documents", "r-ok", "allowed")]
    assert PENDING_MARKER not in mcp_env["audit"].read_text()
