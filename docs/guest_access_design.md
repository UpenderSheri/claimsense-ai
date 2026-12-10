# Restricted guest access: deferred design

**Status:** design only (Step 5.9). Not implemented. It is to be built only
after the evaluator application works, and only with the project owner's
approval.
**Audience:** the project owner deciding whether and how friends may try the
application.

## Constraints

- **Course materials.** IK confirmed in writing on 2026-12-10 (ADR-034) that
  the instructor-provided synthetic claim and policy data, datasets and
  evaluation cases may be published with the repository. Guests still receive
  only the allowlisted claims, and never other session-pack material.
- **RBAC and audit stay as they are.** Guests are a separate, weaker identity;
  they never reuse an evaluator account.
- **Model spend is bounded per guest.**

## Design

| Aspect | Guest rule |
|---|---|
| Identity | Separate accounts (e.g. `guest1`…), with Argon2 password hashes in the same credentials secret; separate audit identity |
| Group | New group `demo-viewer`, granted only `claims:recommend` |
| Claims | An explicit allowlist of claims the owner approves for sharing. Every other claim returns 403 |
| Documents | **No PDF access.** They are not on the document-viewer list, which is already enforced (`CLAIMSENSE_DOCUMENT_VIEWERS`) |
| Card content | The card summarises instructor document text. Before enabling guests, the owner decides whether cards for the allowlisted claims may be shared. The alternative is project-authored synthetic claims only, which would need a separately approved data path, because the data override is refused outside evaluation mode |
| Cost | A low per-guest daily quota (e.g. 3), plus the global per-user quota |
| Expiry | Short token lifetime; accounts removed after the demo |

## Implementation sketch (when approved)

1. Add the guest users and the `demo-viewer` group to a **separate**
   configuration file, not to the instructor dataset. RBAC then reads it as a
   second, more restrictive source: a guest is allowed only for claims on the
   allowlist.
2. Add tests: no PDF access, 403 outside the allowlist, quota, audit identity,
   and no change for the five evaluator accounts.
3. Ship it through the normal gated CI release.
