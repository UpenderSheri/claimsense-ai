# MCP deployment compatibility after Step 5.3C

**Status:** review finding, 2026-11-25; updated for Step 5.3E (contract v2). Nothing in AWS has been changed.
**Audience:** the team deciding when to redeploy the MCP Lambda, and reviewers
checking that the deployed system matches the code in this repository.

## 1. Summary

**Step 5.3E update:** the contract is now `claimsense-mcp-2.0`, and the client
checks every response (`mcp_client.client.check_contract`). Against the
deployed v1 Lambda the current application **fails closed**: every request
stops with `MCPContractError` before rules or agents run (API: generic 500,
audited as `workflow_exception` / `MCPContractError`). Nothing is processed
silently any more, but the Lambda cannot be used until it is rebuilt and
redeployed. v2 also withholds the holder name, the access map,
`assigned_adjuster` and `uploaded_by` (ADR-017).

The analysis below was made in Step 5.3D, before the check existed. It shows
what the check now prevents.

The MCP server deployed to AWS Lambda on 2026-11-24 (Milestone 4) runs the
**previous** server code. Step 5.3C changed what `get_documents` returns.
Without the Step 5.3E check, the workflow would still have *worked* against the
deployed Lambda (no errors), but two Step 5.3C safety properties would **not**
hold:

| Property | Local stdio server (current code) | Deployed Lambda (old code) |
|---|---|---|
| OCR text only for `Completed` documents (contract §3.4) | Enforced at the server | **Not enforced**: pending text is returned and reaches the agents |
| Contract document ids (`DOC-ddddd`) | Yes | No: file names such as `DOC-00001_FNOL_FORM` |
| Only documents in the claim's inventory are served | Yes | No: every PDF in the claim folder |
| `document_type`, `ocr_status`, `ocr_text_available` fields | Yes | Missing |
| Renewal-premium exception (CLS-PER-006) can be examined | Yes | Never triggers (fails safe: the denial stays) |
| Audit records include `decision`, `specialist_route`, `engine`, `gate_fired` keys | Yes (empty for MCP calls) | Missing (only the SoW AuditRecord fields) |

**Until the redeploy, run the workflow against the local stdio MCP server, not
the Lambda (`CLAIMSENSE_MCP_URL` unset). With the Lambda URL set, every request
is refused.**

## 2. What changed in the server

Files inside the Lambda ZIP that changed since the 2026-11-24 deployment:

- `mcp_server/server.py`: `get_documents` now
  - joins each PDF to the claim's document inventory and serves only inventory documents;
  - returns the contract id (`DOC-00001`) instead of the file name;
  - opens and returns text only when `ocr_status` is `Completed`; otherwise `content` is `null`;
  - adds `document_type`, `ocr_status`, `ocr_text_available`.
- `services/access_audit.py`: four optional fields on every record
  (`decision`, `specialist_route`, `engine`, `gate_fired`), `null` for MCP calls.

Unchanged: JWT verification, claim-level RBAC, the per-call audit record,
`get_claim`, `get_policy(claim_id)`, the HTTP transport and host allowlist.

## 3. Compatibility analysis

Checked by running the current workflow (agents, RAG and MCP mocked) with
document responses shaped like the old server's.

### New local workflow → old deployed Lambda

1. **Pending OCR text reaches the agents (contract violation).** The old
   server returns text for every PDF. The workflow cannot tell a pending
   document from a completed one because `ocr_status` is missing, so it shows
   the text to the Document Reader. Example: CLM-2024-2749 has a pending
   DAMAGE_PHOTOS document; its text appears in the prompt, and with clean
   (mocked) agent outputs the claim is still recommended for approval. The
   business rules still read `ocr_status` from the claim record, so a
   *pending repair estimate* is still flagged for review (CLS-DOC-009); other
   pending documents are not protected.
2. **File-name ids.** Prompts show `DOC-00001_FNOL_FORM`. The output validator
   accepts it (the `DOC-00001` prefix is in the inventory), so this is cosmetic.
3. **Renewal exception never triggers.** The exception check looks up the
   receipt by contract id; with file-name ids it finds nothing, so an
   out-of-period claim stays `deny`. This fails safe (no approval), but the
   W1-F05 behaviour is unavailable.
4. **No crash.** Missing keys are read with `.get()`; no request fails.

### Old client → new server

The Milestone 4 client only forwards the tool results. An old workflow would
print `CONTENT: None` for pending documents and see the new ids. No security
impact.

### Contract versioning (SoW contract §6)

Changing the value format of `document_id`, making the text nullable, the new
envelope and the withheld fields are breaking changes under contract §6.
Step 5.3E bumped the version to `claimsense-mcp-2.0`. v1 and v2 are not run
side by side: the only v1 instance is the outdated Lambda, which the client
now refuses.

## 4. Defence in depth (implemented in Step 5.3E)

The client no longer trusts the server for OCR suppression. It rejects a
response that has no contract version, a different major version, file-name
document ids, a missing `ocr_status`, text for a document that is not
Completed, or any withheld field (holder name, access map, assigned adjuster,
uploader). See RTM G-03 and `tests/test_mcp_contract_v2.py`.

## 5. Rebuild, redeploy and retest

Each step needs separate approval. Nothing here has been run.

1. **Rebuild the Lambda ZIP** (needs the untracked session-pack PDFs locally;
   the allow-list now also includes `services/model_input.py` for server-side
   redaction):
   `python scripts/build_mcp_lambda.py --smoke-python /usr/bin/python3.12`
2. **Plan, then apply** the code update (the script uses
   `update-function-code`, keeps the Function URL, and re-checks the mandatory
   reserved concurrency of 2):
   `python aws/deploy_mcp_lambda.py --target personal` (plan), then the same
   command with `--apply`.
3. **Retest against the Lambda:**
   - the HTTP smoke client (authorized user: claim, policy, documents);
   - `get_documents` returns `contract_version: claimsense-mcp-2.0`, and the
     local client accepts the Lambda (no `MCPContractError`);
   - `get_claim` and `get_policy` contain no holder name, access map,
     assigned adjuster or uploader;
   - a pending document for an authorized claim (for example CLM-2024-2749)
     returns `content: null`, `ocr_text_available: false`, and its PDF text
     never appears in the response;
   - document ids match `^DOC-\d{5}$` and belong to the claim's inventory;
   - AC-5 / AC-6 again: `python aws/collect_evidence.py --target personal --ac5-ac6`
     (the 2026-11-24 evidence was collected against the old code);
   - the log scan for holder names and JWT patterns.
4. **Rebuild the Docker image** (`claimsense-ai:milestone4` locally is stale)
   and let CI rebuild it on the next push.
5. **Update** `README.md` and `aws/DEPLOYMENT.md` with the new evidence date.
