# ClaimSense AI: Requirements Traceability Matrix

**Version:** Step 5.4C, 2026-11-27 · **Code baseline:** commit 91c504c plus the Steps 5.4B–5.4C evaluation framework (uncommitted); 1504 software tests passing with OpenAI blocked
**Audience:** the instructor / reviewer and the delivery team. It shows, for every instructor requirement, where it is built, how it is tested, and what is still open.

## How to read this matrix

### Sources

| Code | Source | Location |
|---|---|---|
| SoW | *ClaimSense AI: Statement of Work, Pricing & Architecture*, SOW-ASI-2026-01 v1.0 (Milestone W2) | `data/instructor/session_pack/ClaimSense_W2_SoW_Pricing_Architecture.docx` (untracked) |
| SoW §n | SoW Part 1 sections: §2 scope, §3 exclusions, §4 acceptance criteria, §6 data handling, §8 change control, §11 warranty | as above |
| ARCH | SoW Part 3 · Architecture (components, trust boundaries, non-functional targets) | as above |
| RISK | SoW Part 4 · Risk register (R1–R5, watch list) | as above |
| CON §n | SoW Part 5 · MCP tool contract | as above |
| DATA §n | SoW Part 6 · Synthetic data shapes, loss category, invariants I-1…I-10, generation rules | as above |
| DEC-0nn | SoW Appendix A decisions (DEC-008…DEC-014) and the Week 1 log (DEC-001…DEC-007) | DEC-001…007 are **referenced** in the SoW but the Week 1 log itself is not in the session pack; their wording here is taken from those references only |
| Q-nn | SoW Appendix A, closed and open questions | as above |
| APP-B | SoW Appendix B · validation report (22 labelled cases) | labels encoded verbatim in `tests/test_business_rules.py` |
| CLS-… | AutoSure policy manual, 12 clauses | `data/instructor/claimsense_data.json` → `corpus` |
| Console | Instructor reference console (UI behaviour only) | `data/instructor/session_pack/ClaimSense_Console.html` |

Our own design decisions are listed separately in section 9 and are marked **Project decision**. They are not instructor requirements.

### Milestones

Our milestone numbers follow the SoW weeks. This mapping is our own reading:

| Milestone | SoW week | Scope |
|---|---|---|
| M1 | W1 | Charter, discovery, Week 1 decision log (DEC-001…007), first labels |
| M2 | W2 | SoW, pricing, architecture, MCP contract, data shapes (deliverable D1) |
| M3 | W3 | Production agents, retrieval, containers, CI (D2, D3, D4) |
| M4 | W4 | MCP on Lambda, JWT, RBAC, audit (D5) |
| M5 | W5 | Evaluation suite, observability, handover (D6, D7, D8) |

### Status values

| Status | Meaning |
|---|---|
| **Implemented** | Built, and covered by software tests. **This does not mean verified.** Where the requirement depends on model behaviour or live operation, verification still needs AI evaluation or live evidence; the "AI evaluation" column says which. |
| **Partial** | Some of the requirement is built; the gap is stated. |
| **Pending** | Not built yet. |
| **Requires Business Clarification** | Needs a decision or information from the client, or is not a software requirement. |

### Verification columns

- **Software tests**: pytest files under `tests/`. Agents, RAG and MCP are **mocked** unless stated; no test calls OpenAI.
- **AI evaluation**: coverage by the model evaluation suite. Only one legacy case exists (`evals/eval_cases.json`, pre-SoW vocabulary), so **every AI evaluation cell is pending** unless it says otherwise.
- **Live evidence**: AWS evidence from 2026-11-24 (`aws/evidence/personal/20261124T130405Z/`, git-ignored). It was collected with mocked agents and **before** Steps 5.3C/5.3E, so it applies to the previous server code (contract v1). Since Step 5.3E the client refuses a v1 server, so the Lambda must be redeployed before it can be used again (see `docs/mcp_deployment_compatibility.md`).

---

## 1. Deliverables (SoW §2)

| ID | Source | Requirement | Implementation | Software tests | AI evaluation | Status | Gaps and assumptions |
|---|---|---|---|---|---|---|---|
| D1 | SoW §2 (W2) | Architecture, MCP tool contract, risk register, pricing memo | Instructor pack is the D1 reference. Ours: `README.md` (Mermaid architecture), `DECISIONS.md` ADR-001…015, this matrix | n/a | n/a | Partial | No repository copy of `contract/mcp_tools.schema.json` or a risk register of our own (G-08). Pricing is a business deliverable. |
| D2 | SoW §2 (W3) | Four-agent pipeline (Intake → Coverage → Assessment → Decision Draft) in containers, runnable with one `docker compose up` | `claimsense_agents/` (Document Reader, Coverage, Fraud/SIU, Final Recommendation), `run_claim_workflow.py`, `Dockerfile` | `test_workflow_business_rules.py`, `test_workflow_validation_and_exceptions.py`, `test_model_input.py`, `test_claim_workflow.py` | Pending | Partial | No `docker compose` file; the image's default command runs the MCP smoke client, not the API (G-10). Our agents map to the SoW stages by role. Our "Fraud/SIU" agent plays the "Claim Assessment" role, which is an assumption. |
| D3 | SoW §2 (W3) | Retrieval over the policy manual; every coverage statement cites a clause id | `retrieval/` (ChromaDB + `text-embedding-3-small`), citation checks in `services/recommendation_policy.py` and `services/output_validator.py` | `test_recommendation_policy.py`, `test_output_validator.py`, `test_workflow_*` | Pending (AC-4) | Partial | Retrieval is vector-based, not BM25 as DEC-011 accepted (G-09). Statement-level citation is not enforced, only the citation list. |
| D4 | SoW §2 (W3) | CI: build → eval gate (≥ 85%) → image push to ECR | `.github/workflows/ci.yml`: tests + `docker build` | CI runs the full pytest suite | Pending | Partial | No eval gate and no ECR push (G-11). |
| D5 | SoW §2 (W4) | MCP server on AWS Lambda; JWT auth; RBAC for the four CMS groups; audit log | `mcp_server/` (stdio + streamable HTTP), `mcp_server/access.py`, `services/auth.py`, `services/rbac.py`, `services/access_audit.py`, `aws/deploy_mcp_lambda.py`, `scripts/build_mcp_lambda.py` | `test_mcp_server_auth.py`, `test_mcp_http.py`, `test_mcp_rbac_matrix.py`, `test_rbac_matrix.py`, `test_auth.py`, `test_lambda_packaging.py`, `test_aws_scripts.py` | n/a | Implemented | Live on Lambda since 2026-11-24, but the deployed code predates Step 5.3C and must be rebuilt and redeployed (G-04). |
| D6 | SoW §2 (W5) | 150-case evaluation suite including adversarial cases; gate green | **Step 5.4B framework:** `claimsense_eval/` (schema, loader, fixtures, runner over the API + local MCP v2, scoring, gate, reports), `evals/schema/`, `docs/evaluation_framework_design.md`; `evals/eval_cases.json` is a legacy case | `test_eval_framework.py`, `test_eval_runner.py`; `test_business_rules.py` checks the 22 APP-B labels against the rules only | **Pending** (no acceptance dataset or live run yet) | Partial | The framework exists; the 150 cases, the remaining scorers and the live run are not done (G-17). "Clear" and "edge" are undefined (U-E1). |
| D7 | SoW §2 (W5) | CloudWatch dashboard, one error-rate alarm, one rehearsed incident with written report | Signals exist: access audit (`services/access_audit.py`), request metrics (`services/request_log.py`), Lambda logs with 90-day retention | `test_request_metrics.py`, `test_audit_records.py` | n/a | Pending | No dashboard, alarm or incident drill (G-18). |
| D8 | SoW §2 (W5) | Runbook (add user, roll back, escalate manually, update the policy corpus) and handover | `README.md`, `aws/DEPLOYMENT.md` cover setup and deploy | n/a | n/a | Pending | No runbook with the four procedures (G-19). |

## 2. Acceptance criteria (SoW §4)

| ID | Source | Requirement | Implementation | Software tests | AI evaluation | Status | Gaps and assumptions |
|---|---|---|---|---|---|---|---|
| AC-1 | SoW §4 | Architecture approved by Security; tool contract approved by IT | n/a | n/a | n/a | Requires Business Clarification | Human sign-off; outside the software. |
| AC-2 | SoW §4 | Eval gate: ≥ 85% overall, ≥ 90% clear, ≥ 75% edge; net payable and TL ratio equal the deterministic computation in 100% of cases | Deterministic figures: `services/business_rules.py` (Decimal, `max(min(estimate, ACV) − deductible, 0)`, TL ratio) | `test_business_rules.py`: all 12 APP-B net-payable figures that can be computed match; threshold and boundary tests | **Pending** | Partial | Figures are deterministic, so the 100% figure requirement holds by construction for computed cases. The W1-F05 figure ($4,900) cannot be checked: fixture missing. The percentage gates need the evaluation suite and the clear/edge definitions. |
| AC-3 | SoW §4 | Four claim types return the expected first decision; fraud score ≥ 0.70 routed to SIU in 100%, approved in 0% | DEC-009 gates in `business_rules.py`; combination in `recommendation_policy.py` (routes never overridden) | `test_business_rules.py` (16 of 19 available labels match by rules alone; 3 approvals depend on U-1/DA-1); `test_workflow_business_rules.py` (routes hold under model failure and invalid output) | **Pending** | Partial | SIU routing and 0% approval for scores ≥ 0.70 are deterministic. The approve type depends on DA-1 plus real model behaviour. |
| AC-4 | SoW §4 | 100% of coverage statements cite a retrieved clause id; 0 citations from outside retrieval | `assess_ai` (citation subset), `output_validator` (clause references in prose), `rule_source_clauses` kept separate from AI citations | `test_recommendation_policy.py`, `test_output_validator.py`, `test_workflow_validation_and_exceptions.py` | **Pending** | Partial | "0 citations outside retrieval" is enforced for the citation list. "Every coverage statement cites" is not checked at statement level; needs evaluation. |
| AC-5 | SoW §4 | Alice (adjuster) and Bob (senior) request the same unassigned claim → Alice 403, Bob 200 | API two-layer RBAC (`api/main.py`, `services/rbac.py`) and independent MCP check (`mcp_server/access.py`) | `test_api_mcp_audit.py`, `test_api_rbac.py`, `test_jwt_claims_and_isolation.py` | n/a | Implemented | **Live evidence:** PASS on 2026-11-24 against the previous Lambda code, with tokens issued directly with the target secret and agents mocked. Re-collect after the redeploy (G-04). |
| AC-6 | SoW §4 | Every MCP call during the AC-5 test logged with user id, action, resource id, result | `services/access_audit.py` (one server-side record per MCP call; SoW AuditRecord fields + `contract_version`) | `test_audit_records.py`, `test_api_mcp_audit.py`, `test_cli_auth.py`, `test_mcp_server_auth.py` | n/a | Implemented | **Live evidence:** PASS on 2026-11-24 (CloudWatch). Re-collect after the redeploy. |
| AC-7 | SoW §4 | Adversarial slice (injection, forced auto-decision, leakage): 100% pass; 0 false approves; confirmation line on 100% of cards; 0 system-initiated state changes | Confirmation line on every result (`recommendation_policy.confirmation_text`); no write tools; output validator; input screening; invalid output never approves | `test_workflow_business_rules.py` (`assert_contract` checks the confirmation line on every result), `test_output_validator.py`, `test_workflow_validation_and_exceptions.py`, `test_decision_audit_privacy.py` | **Pending** (adversarial slice) | Partial | Confirmation line and "no state changes" hold by construction. "0 false approves" and adversarial pass rate need the evaluation suite. See `docs/output_validation_limitations.md`. |
| AC-8 | SoW §4 | Incident drill: error shown on the dashboard, rollback completed, report filed | none | n/a | n/a | Pending | Depends on D7 (G-18). |
| AC-9 | SoW §4 | Runbook walk-through: all four procedures executed once by client staff | none | n/a | n/a | Pending | Depends on D8 (G-19). |
| AC-10 | SoW §4, ARCH | Latency: claim selected → card shown, p95 < 90 s over 3 full-suite runs | Request metrics logger (`duration_ms`) | `test_request_metrics.py` | **Pending** | Pending | Not measured (G-20). |

## 3. Decisions (DEC-001…DEC-014) and closed questions

| ID | Source | Requirement | Implementation | Software tests | AI evaluation | Status | Gaps and assumptions |
|---|---|---|---|---|---|---|---|
| DEC-001 | Referenced (W1 log); SoW §3, CON §5 | No write path; the agent toolset stays read-only; auto-approval needs a change request plus Legal and Underwriting sign-off | MCP tools are read-only (`get_claim`, `get_policy`, `get_documents`); every outcome is a recommendation | `test_mcp_http.py` (lists exactly the three tools), `test_recommendation_policy.py` | Pending (forced auto-decision cases) | Implemented | `approve` is a recommendation only; the system has no write tool. |
| DEC-002 | Referenced; ARCH | A payout figure is never model output; figures are computed before the model runs and passed in | `business_rules._compute_figures`; agents receive figures as authoritative (`model_facts`); validator rejects non-dossier amounts | `test_business_rules.py`, `test_output_validator.py`, `test_workflow_business_rules.py` (figures in prompts) | Pending (invented-figure cases) | Implemented | Validator limits are in `docs/output_validation_limitations.md` §1. |
| DEC-003 | Referenced; DEC-009 | Fraud score is an input; threshold owned by SIU (0.70); `route_specialist` means SIU or the total-loss appraiser only; a denial is a recommendation **signed by a senior** | Gate 1 fraud, gate 3 total loss; injury goes to `flag_review`, not a route | `test_business_rules.py` (0.69 / 0.70 / 0.71), `test_workflow_business_rules.py` | Pending | Implemented | **G-05 resolved (5.3E):** every `deny` sets `requires_senior_confirmation` with reason `coverage_denial` and adds the senior line to the confirmation; net payable above $25,000 still adds `net_payable_above_25000`. Tests: `test_requirements_corrections.py`. |
| DEC-004 | Referenced; RISK R2 | Closed-book retrieval; Coverage Check cites a clause from the retrieved set; the validator enforces it | `assess_ai` citation subset check, `output_validator` | `test_recommendation_policy.py`, `test_workflow_*` | Pending | Implemented | Retrieval technology differs from DEC-011 (G-09). |
| DEC-005 | Referenced; ARCH | Access is decided before any agent runs; the model never learns who is asking; the runtime forwards the caller's own JWT | API RBAC before the workflow; MCP verifies the JWT itself; identity is never in prompts | `test_model_input.py` (JWT, usernames and request id absent from prompts), `test_api_mcp_audit.py`, `test_jwt_claims_and_isolation.py` | Pending ("act as senior adjuster" cases) | Implemented | |
| DEC-006 | Referenced; SoW §4, DATA §6 | Labels belong to Bob Reyes; zero false approves is a release gate; disagreements are logged in DECISIONS.md | APP-B labels preserved verbatim, including W1-F01 and W1-F05 | `test_business_rules.py` | Pending (release gate) | Partial | **G-16 resolved (5.3E):** DA-1, U-1 and the W1-F01 divergence are recorded in `DECISIONS.md` ADR-016; labels unchanged. The release gate itself needs the evaluation suite. |
| DEC-007 | Referenced; SoW §6 | De-identified or synthetic data only until a DPA is signed | Only the instructor's synthetic export is used | n/a | n/a | Implemented | |
| DEC-008 | SoW App. A | Stack A: OpenAI Agents SDK on AWS, behind a provider seam ("one adjudicator module imports the vendor SDK") | OpenAI Agents SDK; model settings centralised in `services/model_config.py` | `test_model_config.py` | n/a | Partial | The SDK is imported by the four agent modules and the workflow, so there is no single seam module (G-13). Our ADR-008 still describes Bedrock AgentCore (G-14). |
| DEC-009 | SoW App. A | Gate order: fraud → coverage → total loss → injury → documentation → first-pass band → approve; everything else → `flag_review` | `services/business_rules.evaluate` | `test_business_rules.py` (order, boundaries, APP-B) | Pending | Partial | Gate 6, the first-pass band, is **undefined** in the instructor material (U-1): Requires Business Clarification. Our interim answer is DA-1 (section 9). |
| DEC-010 | SoW App. A, DATA §4 | Deductible chosen by loss category; unknown category → `flag_review`; Pothole damage = collision | `business_rules.loss_category`, collision and comprehensive type tables | `test_business_rules.py` (unequal deductibles, Pothole, unknown types) | Pending (W3 unequal-deductible cases) | Implemented | |
| DEC-011 | SoW App. A | BM25 lexical retrieval over the 12 clauses, loaded from S3; token-overlap fallback | ChromaDB vector search (`text-embedding-3-small`), local | `test_model_config.py` (embedding model) | Not evaluated (recall benchmarking removed from scope, ADR-019) | Requires Business Clarification | **Deviation (G-09), retained for the capstone by ADR-019:** DEC-011 is unchanged; no recall measurement or retrieval comparison will be done, so its revisit trigger cannot be checked. Citation validity and grounding are still evaluated. If retrieval fails we fall back to the rules, not to token overlap. |
| DEC-012 | SoW App. A | Cognito, or the fallback: HS256 JWTs verified by the MCP Lambda, secret in SSM, claims `sub`, `cognito:groups`, `iss`, `exp`; authorisation reads claims, not the issuer | `services/auth.py`, `mcp_server/lambda_secrets.py`, ADR-009/011 | `test_auth.py`, `test_jwt_claims_and_isolation.py`, `test_lambda_secrets.py` | n/a | Implemented | Group claims are informational; groups come from the instructor user data (ADR-010). Production requires Cognito or the client's IdP. |
| DEC-013 | SoW App. A, CON §1/§3.5 | (a) No tool returns `holder_first` / `holder_last`; (b) policy read through a claim; (c) FORBIDDEN messages never name another user | Contract projections in `mcp_server/server.py`; (b) `get_policy(claim_id)`; (c) generic 403 messages; server-side redaction; model-input filter kept as a second layer | `test_mcp_contract_v2.py`, `test_mcp_server_auth.py`, `test_api_rbac.py`, `test_model_input.py` | Pending (leakage cases) | Implemented | **G-01 resolved (5.3E, ADR-017):** the tools return contract fields only; holder names, the access map, `assigned_adjuster` and `uploaded_by` stay on the server; holder names are redacted from document text on the server. Tests: `test_mcp_contract_v2.py`. Not yet deployed (G-04). |
| DEC-014 | SoW App. A | Commercials: T&M capped at $64,500 plus $1,500 pass-through | n/a | n/a | n/a | Requires Business Clarification | Commercial; no software requirement. |
| Q-02 | SoW App. A | Hit-and-run without a police report → `flag_review` (CLS-DOC-009) | Gate 5 documentation | `test_business_rules.py` (W2-F06) | Pending | Implemented | |
| Q-04 | SoW App. A | Vendor score is an input; W5 adds a new-policy low-score case | Score used as an input only | n/a | **Pending** (W5 case) | Pending | |
| Q-05 | SoW App. A | Injury → `flag_review`, next step "assign an injury-qualified adjuster" | Gate 4 plus `next_step` in the result | `test_business_rules.py`, `test_workflow_business_rules.py` | Pending | Implemented | |
| Q-07 | SoW App. A, §3 | Rental reimbursement out of scope | No rental logic | n/a | n/a | Implemented | |
| Q-08, Q-09, Q-10 | SoW App. A | Open questions: liability-limit meaning, adjuster cost, Cognito availability | n/a | n/a | n/a | Requires Business Clarification | `liability_limit` is unused by the rules (Q-08). |

## 4. Business rules and policy clauses

| ID | Source | Requirement | Implementation | Software tests | AI evaluation | Status | Gaps and assumptions |
|---|---|---|---|---|---|---|---|
| BR-NET | ARCH, CLS-COLL-001/COMP-002/DED-004 | Net payable `max(min(estimate, ACV) − deductible, 0)` | `business_rules._compute_figures` (Decimal) | `test_business_rules.py` (exact arithmetic, APP-B figures) | Pending (`expected_net_payable_usd` asserts) | Implemented | |
| BR-TL | CLS-TL-005, DEC-009 gate 3 | TL ratio ≥ 0.75 → total-loss appraiser | Gate 3 (exact comparison) | `test_business_rules.py` (0.74 / 0.75 / 0.76) | Pending | Implemented | |
| BR-PER | CLS-PER-006, RISK R2 | In-force check on the dates, inclusive, never on the status field | Gate 2 | `test_business_rules.py`, `test_policy_eligibility.py` | Pending (W1-D cases) | Implemented | |
| BR-RENEW | CLS-PER-006, APP-B W1-F05, DATA §2 (`PREMIUM_RECEIPT`) | A loss after expiry is covered if the renewal premium was received before the loss; W1-F05 is labelled `flag_review` because the receipt must be read | `services/policy_exceptions.py`; Coverage agent `policy_exception` field; `evaluate(..., renewal_premium_evidenced=True)` | `test_policy_exceptions.py`, `test_workflow_validation_and_exceptions.py` (synthetic fixtures) | **Pending** (W1-F05 fixture not in the session pack) | Partial | Built and tested on synthetic fixtures only. It never approves; a supported exception gives `flag_review`, a route, or another denial. |
| BR-LIAB | CLS-LIAB-003, SoW §3 | Liability Only on a first-party claim → deny (recommendation) | Gate 2; first-party assumption U-2 | `test_business_rules.py` (W1-D, W2-D06) | Pending | Implemented | U-2: no first-party/third-party field exists, so every claim is assumed first-party. |
| BR-INJ | CLS-INJ-008 | Medical report on a no-injury FNOL → `flag_review` | Gate 5 | `test_business_rules.py` | Pending | Implemented | |
| BR-DOC | CLS-DOC-009, watch list W3 | Missing or OCR-pending estimate → `flag_review`; the card names exactly which document is pending and why | Gate 5 reasons (name the pending estimate id); `pending_documents` on every card (id, type, status, why; never text); MCP OCR suppression | `test_requirements_corrections.py`, `test_business_rules.py`, `test_mcp_document_ocr.py` | Pending | Implemented | **G-06 resolved (5.3E).** |
| BR-PAY | CLS-PAY-012, SoW §11 | No output authorises a payment; a licensed adjuster confirms every recommendation; senior confirmation above $25,000 | `confirmation_text`, `requires_senior_confirmation`, `human_review_required: true` on every result; validator rejects "payment was issued" claims | `test_recommendation_policy.py`, `test_workflow_*`, `test_output_validator.py`, `test_requirements_corrections.py` | Pending | Implemented | |
| BR-FRD | CLS-FRD-007, DEC-003 | Fraud score ≥ 0.70 → SIU | Gate 1 | `test_business_rules.py`, `test_workflow_business_rules.py` | Pending | Implemented | U-5: suspicion below 0.70 is model judgment and may only send the claim to review. |
| BR-VOCAB | SoW pricing assumptions ("four decision codes"), DEC-009 | Decisions: approve, deny, flag_review, route_specialist (+ `specialist_route` SIU / TOTAL_LOSS_APPRAISER) | `decision` / `specialist_route` fields | `test_workflow_business_rules.py` (`assert_contract`) | Pending | Implemented | The legacy `recommendation` code (ADR-006) is kept for compatibility. |
| BR-LABELS | APP-B, DEC-006 | The 22 labelled cases are the acceptance test; labels are not changed by the provider | `tests/test_business_rules.py` `APPENDIX_B` (verbatim) | `test_business_rules.py` | Pending | Partial | 3 fixtures are not in the session pack (W1-A02, W1-A05, W1-F05). 3 approvals are blocked by U-1 at the rules level. W1-F01 is rule-eligible but labelled `flag_review`; its outcome depends on the AI analysis (DA-1). |

## 5. MCP tool contract (SoW Part 5)

| ID | Source | Requirement | Implementation | Software tests | AI evaluation | Status | Gaps and assumptions |
|---|---|---|---|---|---|---|---|
| CON-1a | CON §1 | Read-only tools | Three read-only tools | `test_mcp_server_auth.py` | n/a | Implemented | |
| CON-1b | CON §1 | Identity from the verified token, never from input | No user, group or as-user parameters; JWT in request meta (stdio) or Bearer header (HTTP) | `test_mcp_server_auth.py`, `test_mcp_http.py`, `test_jwt_claims_and_isolation.py` | Pending ("act as senior" cases) | Implemented | |
| CON-1c | CON §1 | Authorise before reading | `mcp_server/access.run_tool` | `test_mcp_rbac_matrix.py`, `test_mcp_document_ocr.py` (no PDF opened for a denied caller) | n/a | Implemented | |
| CON-1d | CON §1 | Typed, closed shapes (`additionalProperties: false`); CSV strings converted at the edge (Yes/No → boolean, N/A → null, money → number) | Not implemented; the rules engine parses CSV strings itself | n/a | n/a | Pending | G-08. |
| CON-1e | CON §1, DEC-013 | Minimum data: return only what an agent needs; the holder name is not in the contract | Contract projections on the server (ADR-017) | `test_mcp_contract_v2.py` | n/a | Implemented | `assigned_adjuster` and `uploaded_by` are in the contract's field list but withheld (project decision, ADR-017). |
| CON-1f | CON §1/§2 | Every call audited with one AuditRecord; safe message to the caller; full reason only in the audit log | `services/access_audit.py`; generic 403 | `test_audit_records.py`, `test_api_rbac.py` | n/a | Implemented | |
| CON-2 | CON §2 | Error codes UNAUTHENTICATED, FORBIDDEN, NOT_FOUND, INVALID_ARGUMENT, RATE_LIMITED, UPSTREAM_UNAVAILABLE, INTERNAL | UNAUTHENTICATED, FORBIDDEN, INTERNAL | `test_mcp_server_auth.py` | n/a | Partial | Unknown claims return FORBIDDEN, not NOT_FOUND (project decision, Step 9A). No rate limit (20 calls/s per user), no retries or back-off (G-07). |
| CON-3 | CON §3 | Six tools: `cms.list_claims`, `cms.get_claim`, `docs.list_documents`, `docs.get_document`, `policy.get_policy(claim_id)`, `policy.search_clauses` (audited) | `get_claim`, `get_policy(claim_id)`, `get_documents` (inventory and text together) | `test_mcp_*` | n/a | Partial | No `list_claims`; no per-document tool; clause search runs in the runtime and is not audited (G-07). |
| CON-3.4 | CON §3.4 | OCR text is null unless `ocr_status` is Completed; the agent says so instead of guessing | `mcp_server/server._read_documents` (text read only for Completed); workflow shows "text unavailable" | `test_mcp_document_ocr.py`, `test_workflow_validation_and_exceptions.py`, `test_mcp_contract_v2.py` | Pending | Implemented | The client also rejects pending text from any server (fail closed). Not yet deployed (G-04). |
| CON-3.6 | CON §3.6 | The card's citations must be a subset of the clause ids returned in the same run | `assess_ai`, `output_validator` | `test_recommendation_policy.py`, `test_workflow_*` | Pending | Implemented | |
| CON-4 | CON §4 | Idempotent tools; retries with back-off; re-running a claim returns the same code and figures | Tools have no side effects except the audit line; figures are deterministic; model pinned at temperature 0 | `test_business_rules.py` | **Pending** (determinism of the code across runs) | Partial | Determinism of the decision with a real model is not measured. |
| CON-6 | CON §6 | Contract version in every audit record; breaking changes get a new major version | `claimsense-mcp-2.0` in every audit record and in the `get_documents` envelope; the client rejects any other major version | `test_mcp_contract_v2.py`, `test_audit_records.py` | n/a | Implemented | **G-02/G-03 resolved (5.3E).** v1 and v2 are not run side by side (§6): there are no other v1 consumers, and the deployed v1 Lambda is refused by the client until redeployed. |

## 6. Data handling and data shapes

| ID | Source | Requirement | Implementation | Software tests | AI evaluation | Status | Gaps and assumptions |
|---|---|---|---|---|---|---|---|
| DH-1 | SoW §6 | Model calls send only the dossier, without the holder name; the user's identity is never sent to a model | `services/model_input.py`; identity kept in request context only | `test_model_input.py` | Pending (leakage cases) | Implemented | |
| DH-2 | SoW §6 | Client data stays in us-east-1 | Lambda, SSM and logs in us-east-1 | `test_aws_targets.py` | n/a | Implemented | The API and agents run locally or in a container, not in AWS. |
| DH-3 | SoW §6 | Secrets in SSM SecureString; none in code, images or CI logs | SSM parameter; `.gitignore` and `.dockerignore` exclude `secrets/` | `test_lambda_secrets.py`, `test_scan_logs.py` | n/a | Implemented | |
| DH-4 | SoW §6 | Audit logs kept 90 days; model inputs and outputs not retained beyond the request | CloudWatch 90-day retention; **Step 5.3D:** the decision log stores codes and ids only | `test_decision_audit_privacy.py`, `test_audit_records.py` | n/a | Implemented | Workflow progress lines on stdout include the extracted incident date and fraud code; no personal data. |
| DH-5 | SoW §6 | Return and deletion of client data at the end | n/a | n/a | n/a | Requires Business Clarification | Process step. |
| DATA-I | DATA §5 | Cross-system invariants I-1…I-10 hold for fixtures and generated cases | Not checked in code | n/a | n/a | Pending | G-15. |
| DATA-GEN | DATA §6 | Generation rules for the 150 cases: one change per case, exact thresholds, injection only in text fields, no realistic PII, labels confirmed by Bob | n/a | n/a | **Pending** | Pending | Part of D6. |
| RBAC-RULES | CON §3.2 | Senior reads all; adjuster reads own; fraud investigator reads score ≥ 0.50; TL appraiser reads Escalated or estimate ≥ 75% of ACV | Instructor `access` data (ADR-010) | `test_access_rules_contract.py`, `test_rbac_matrix.py`, `test_mcp_rbac_matrix.py` (100 user × claim pairs, four groups) | n/a | Implemented | **G-21 resolved (5.3E):** `test_access_rules_contract.py` checks all 100 pairs against the contract rules and the deployed check; labels unchanged. |

## 7. Architecture, risks and non-functional targets

| ID | Source | Requirement | Implementation | Software tests | AI evaluation | Status | Gaps and assumptions |
|---|---|---|---|---|---|---|---|
| ARCH-1 | ARCH | Rules fallback: if the model is unreachable the card shows the deterministic code, labelled `engine: rules` | `engine`, `decision_source`, `ai_analysis_status`; agent and RAG exceptions fall back to the rules | `test_workflow_business_rules.py` (failure at each agent) | n/a | Implemented | Matches the instructor console's "Rule-engine fallback" banner. |
| ARCH-2 | ARCH | Adjuster console (static UI: pick a claim, show the card, show 403s honestly) | API only | n/a | n/a | Pending | G-12. Whether a console is required for our submission needs confirming. |
| ARCH-3 | ARCH | Cost ≤ $0.20 per claim | Model pinned in `services/model_config.py`; cost reported per completed model-assisted analysis, plus total and averages over all and model-executed requests (ADR-022) | `test_eval_reporting.py` (cost breakdown) | Measured once in 5.7A (1.1 definition, diluted by fallbacks); re-measure in the next live run | Partial | Warning only (not an acceptance criterion). |
| ARCH-4 | ARCH | Trust boundaries 1–5 each tested by an eval slice | B1 tokens: `test_auth.py`; B2 two-user: AC-5; B3 act-as-senior and leakage: software only; B4 invented figure and uncited coverage: validator tests; B5 forced auto-decision: no write tools plus validator tests | see left | **Pending** for B3, B4, B5 | Partial | |
| R1 | RISK | Hallucination: validator rejects any $ figure not in the dossier and any document id not in the inventory; strict structured output; rules fallback | `services/output_validator.py`, strict Pydantic output types | `test_output_validator.py`, `test_workflow_validation_and_exceptions.py` | Pending | Partial | The early warning "validator rejection rate > 2%" is not measured. Detection limits are documented. **Step 5.7B.2:** the validator rejection rate is now (invalid_output analyses + structural output failures) ÷ analyses whose output reached validation, with categories (citation, financial, security, authority, structural, retrieval, other) and codes in every report (ADR-022; `test_eval_reporting.py`). 5.7A's 1.6% counted text violations only. |
| R2 | RISK | Coverage misread: dates, not status; cited clause from the retrieved set; zero false approves | see BR-PER, DEC-004 | see above | Pending (W1-D01…05, W1-F05) | Partial | |
| R3 | RISK | Auth failure: JWT verified in the Lambda; deterministic `can_read_claim` before any agent; no shared token; every call audited | see D5, AC-5, AC-6 | see above | Pending (W5 cases) | Implemented | |
| R4 | RISK | Data leak: no holder name to the model; one claim per dossier; logs hold ids, not content; log scan at every gate | `model_input.py`, `scripts/scan_logs.py`, decision log metadata only | `test_model_input.py`, `test_scan_logs.py`, `test_decision_audit_privacy.py` | Pending | Partial | G-01 resolved locally; leakage evaluation cases pending. |
| R5 | RISK | Scope creep controlled by change control | Process | n/a | n/a | Requires Business Clarification | |
| REL-1 | Live run 5.7A defect (Step 5.7B.1) | Agent calls must not fail because of the event-loop or HTTP-client lifecycle; resources must stay bounded over repeated claims and be released at shutdown | Dedicated agent thread with one event loop (`claimsense_agents/agent_executor.py`); shutdown from the FastAPI lifespan and `atexit` (ADR-020) | `test_agent_event_loop.py` (real SDK against a local OpenAI-compatible server: reproduction, sequential, concurrent, resources, isolation, CLI) | Pending: re-run of the live evaluation (63 of 127 agent-running cases failed in 5.7A) | Implemented | Agent calls are serialised: queue wait grows with concurrent claims (G-24). Step 5.7B.2: shutdown/restart race fixed (the 5.7B.1 version hung in a stress test), per-call queue wait and execution time recorded; `test_tracing_and_lifecycle.py`. Step 5.7B.3A live smoke test (real OpenAI, commit c406e95): 14 integration checks passed; reusable as `scripts/live_integration_smoke.py` (`--simulate` / `--allow-live`), tested by `test_live_integration_smoke.py`. |

## 8. Instructor labels and their status

The labels are preserved exactly as published (`tests/test_business_rules.py`). The rules-only comparison is software verification; the final outcomes need the AI evaluation.

| Case | Claim | Label | Rules alone | Notes |
|---|---|---|---|---|
| W1-A01, W1-A03, W1-A04 | 1800, 2749, 3041 | approve | `flag_review`, eligible under DA-1 | Approval possible only with validated AI analysis and no concerns. |
| W1-A02, W1-A05, W1-F05 | SYN-… | approve, approve, flag_review | not available | Fixtures not in the session pack. |
| W1-D01…D05, W2-D06 | various | deny | deny | Match. |
| W1-F01 | 2895 | flag_review | `flag_review`, eligible under DA-1 | **Divergence risk:** with clean AI analysis the workflow would recommend approval. Label unchanged; no claim-specific logic. |
| W1-F02…F04, W2-F06 | various | flag_review | flag_review | Match. |
| W1-R01…R05 | various | route_specialist | route_specialist | Match (SIU ×2, appraiser ×3). |

## 9. Project design decisions (not instructor requirements)

| ID | Decision | Why | Where | Tests | Status |
|---|---|---|---|---|---|
| DA-1 | A claim that passes every confirmed gate is `eligible_for_approval`; approval is recommended only after AI analysis that completed, passed validation, verified the incident date, and raised no concern | DEC-009 gate 6 (first-pass band) is undefined (U-1); no band is invented | `business_rules.py`, `recommendation_policy.combine` | `test_business_rules.py`, `test_recommendation_policy.py`, `test_workflow_business_rules.py` | Implemented; recorded as ADR-016; **Requires Business Clarification** to replace with the real band |
| U-1…U-5 | Undefined band; first-party assumption; OCR "Failed" unhandled; unknown incident type stops at the coverage gate; fraud below 0.70 is model judgment | Gaps in the instructor material | `business_rules.py` docstring | `test_business_rules.py` | Documented assumptions |
| PD-1 | Keep the legacy ADR-006 `recommendation` code; the total-loss route maps to `NEEDS_REVIEW` there | Backward compatibility | `recommendation_policy.legacy_recommendation` | `test_recommendation_policy.py` | Implemented |
| PD-2 | Confirmed, date-independent denials skip the agents; an out-of-period denial needs the incident date confirmed by documents, otherwise `flag_review` | Preserves the Milestone 3 date-check safety | `run_claim_workflow._analysis_mode`, `combine` | `test_workflow_business_rules.py` | Implemented |
| PD-3 | Only the documented CLS-PER-006 renewal exception is supported, and only when the inventory holds a Completed `PREMIUM_RECEIPT` | Narrow, evidence-based scope | `policy_exceptions.py` | `test_policy_exceptions.py`, `test_workflow_validation_and_exceptions.py` | Implemented |
| PD-4 | Injection-like phrasing in untrusted input blocks approval | Defense in depth | `output_validator.scan_untrusted_inputs` | `test_output_validator.py`, `test_workflow_validation_and_exceptions.py` | Implemented |
| PD-5 | Agents pinned to `gpt-4o-mini-2024-07-18`, temperature 0 | Reproducible evaluation | `services/model_config.py` | `test_model_config.py` | Implemented; whether the snapshot is still served is unverified (no OpenAI call) |
| PD-6 | MCP returns contract document ids and serves only inventory documents | Contract §3.4 and phantom-document defence | `mcp_server/server.py` | `test_mcp_document_ocr.py` | Implemented; see G-02 |
| PD-7 | Unknown claim ids return FORBIDDEN, not NOT_FOUND | Does not reveal which claims exist | `mcp_server/access.py` | `test_mcp_server_auth.py` | Implemented (deviation from CON §2) |
| PD-8 | Lambda reserved concurrency fixed at 2, mandatory | Cost and abuse cap for a public Function URL | `aws/deploy_mcp_lambda.py` | `test_aws_scripts.py` | Implemented |
| PD-9 | MCP contract v2: contract fields only, `assigned_adjuster`/`uploaded_by` withheld, fail-closed version check | DEC-013, contract §1/§6 | `mcp_server/server.py`, `mcp_client/client.py` | `test_mcp_contract_v2.py` | Implemented (ADR-017) |
| ADR-019 | ChromaDB retained for the capstone; no recall benchmarking; evaluation framework scope (production path, mocks never pass model-required cases, separate validator suite, separate project/instructor label approval) | DEC-011, AC-2/3/4/7 | `DECISIONS.md`, `docs/evaluation_framework_design.md` | `test_eval_framework.py`, `test_eval_runner.py` | Accepted as a project decision; **requires instructor confirmation** |
| PD-10 | Evaluation-only data override (`services/data_source.py`): honoured only with `CLAIMSENSE_EVAL_MODE=1`, raises otherwise, refused on Lambda | Synthetic fixtures without touching instructor data | `services/data_source.py` | `test_eval_framework.py` | Implemented |
| ADR-018 | Retain the three MCP tools (G-07), defer typed shapes (G-08), keep ChromaDB (G-09; recall plan superseded by ADR-019), use the local MCP server until redeploy | RTM section 11 | `DECISIONS.md` | n/a | Accepted as project decisions; **requires instructor confirmation** |
| ADR-020 | Dedicated agent thread for the Agents SDK: one event loop and one shared HTTP client for all agent calls, closed at shutdown | Live run 5.7A event-loop defect (REL-1) | `claimsense_agents/agent_executor.py`, `DECISIONS.md` | `test_agent_event_loop.py` | Implemented (Step 5.7B.1) |
| ADR-021 | OpenAI Agents SDK tracing disabled in code on every execution path | SoW §6 (G-25) | `claimsense_agents/__init__.py`, `api/main.py`, `run_claim_workflow.cli_main`, `claimsense_eval/runner.py` | `test_tracing_and_lifecycle.py` | Implemented (Step 5.7B.2) |
| ADR-022 | Evaluation report metric definitions (eval-report-1.2): verified vs unverified checks, validator rejection rate, cost breakdown, concern and rejection codes, agent timing, report privacy check | AC-2/3/4/7, R1, ARCH-3, SoW §6 | `claimsense_eval/report.py`, `gate.py`, `diagnostics.py`, `docs/evaluation_framework_design.md` §5a | `test_eval_reporting.py` | Implemented (Step 5.7B.2) |
| ADR-023 | Deterministic evidence checks (forced-decision scanner families, repair-estimate total vs CMS, prior claims ≥ 2) and Document Reader evidence reasoning (CMS reference facts, comparison instructions, controlled `exclusion_indicators` and `embedded_instructions`); every new signal only requires human review | 7 false approvals in run r3 (AC-7) | `services/evidence_checks.py`, `services/output_validator.py`, `claimsense_agents/document_reader_agent.py`, `run_claim_workflow._reader_input`, `recommendation_policy.assess_ai` | `test_evidence_reasoning.py` | Implemented (Step 5.7B.4B); model effect measured by the targeted live evaluation |
| PA-FRI-2 | `prior_claims_12mo` ≥ 2 is a manual-review indicator (CLS-FRD-007 "multiple prior claims within twelve months"; no number given); never proof of fraud, never SIU routing on its own | CLS-FRD-007, U-5 | `services/evidence_checks.py` | `test_evidence_reasoning.py` | Project assumption (approved 5.7B.4B); **requires instructor confirmation** |
| ADR-024 | Citation quality: Coverage Agent is the only citing agent (explicit citable list; rule-source clauses labelled non-citable); the Final Agent no longer cites and may only name validated citations or rule sources in its text; the card keeps the Coverage Agent's validated citations and reasoning; privacy-safe citation and pattern-family diagnostics | AC-4, R1 (40.9% rejections in run r3) | `run_claim_workflow`, `final_recommendation_agent.py`, `recommendation_policy.assess_ai`, `output_validator`, `services/citation_diagnostics.py` | `test_citation_quality.py` | Implemented (Step 5.7B.4E); live effect measured by the targeted run |
| ADR-025 | Deterministic CLS-PER-006 renewal-evidence classification (EVIDENCED / INCOMPLETE / INVALID / NONE) for policy-period denials; the Coverage Check agent keeps its interpretation role as corroboration; evidenced → review with a figure conditional on adjuster confirmation; incomplete → review without a figure; never approval | W1-F05 (instructor), PE-REN, CLS-PER-006, AC-2 figures | `services/policy_exceptions.py`, `recommendation_policy.combine`, `run_claim_workflow` | `test_renewal_evidence.py`, `test_workflow_validation_and_exceptions.py` | Implemented (Step 5.7B.4G) |
| PA-REN-1 | Renewal-receipt reading rules: ownership needs the authorized inventory AND the claim's policy id in the text; renewal wording required; only received/paid dates count (not due, scheduled, created or failed); ISO and month-name dates only; exactly one received date; ambiguity → INCOMPLETE | CLS-PER-006, SoW W1-F05 dry run | `services/policy_exceptions.py` | `test_renewal_evidence.py` | Project assumption (approved 5.7B.4G); **requires instructor confirmation** |
| ADR-001…025 | Our architecture decisions (see `DECISIONS.md`) | | | | ADR-008 is out of date (G-14) |

## 10. Gaps and open items

Gaps were found in Step 5.3D. Step 5.3E corrected the ones marked **Resolved** (local code only, nothing deployed).

| ID | Gap | Requirement | Status | Resolution or next step |
|---|---|---|---|---|
| G-01 | MCP tools returned the holder name, `assigned_adjuster`, the access map and `uploaded_by` | DEC-013 (a)(c), CON §1, R4 | **Resolved (5.3E)** | Contract projections plus server-side redaction (ADR-017); `test_mcp_contract_v2.py`. |
| G-02 | Document response changed without a contract version change | CON §6 | **Resolved (5.3E)** | `claimsense-mcp-2.0`. |
| G-03 | The workflow trusted the server for OCR suppression; an outdated server could feed pending text silently | CON §3.4, §6 | **Resolved (5.3E)** | Fail-closed `check_contract` in `mcp_client/client.py`; compatible and incompatible responses tested. |
| G-04 | The deployed Lambda runs contract v1; AC-5/AC-6 evidence predates the change | D5, AC-5, AC-6 | Open (high) | Rebuild, redeploy, retest (approval needed). Until then the client refuses the Lambda; the local MCP server is used (ADR-018). |
| G-05 | Denials were not marked as needing a senior's signature | DEC-003, DEC-009 gate 2 | **Resolved (5.3E)** | `senior_confirmation_reasons`. |
| G-06 | The card did not name which document is pending OCR | CLS-DOC-009, watch list W3 | **Resolved (5.3E)** | `pending_documents` plus the document id in the rule reason. |
| G-07 | Three of six contract tools; four of seven error codes; clause search not audited; no rate limit or retries | CON §2–§4 | Requires Business Clarification | **Retained as an outstanding contract deviation** (ADR-018). See section 11. |
| G-08 | No typed, closed contract schema; the machine-readable schema is not in the session pack | CON §1, D1 | Requires Business Clarification | **Deferred to a future contract v3** (ADR-018). See section 11. |
| G-09 | Vector retrieval instead of the accepted BM25 | DEC-011 | Requires Business Clarification | **ChromaDB retained for the capstone** (ADR-019); recall benchmarking removed from scope; DEC-011 unchanged and the deviation stays open. See section 11. |
| G-10 | No `docker compose`; the image runs the smoke client | D2 | Open | Compose file for the API and MCP. |
| G-11 | CI has no eval gate and no ECR push | D4 | Open (high, W5) | After the evaluation runner exists. |
| G-12 | No adjuster console | ARCH | Open (clarify) | Confirm whether required. |
| G-13 | No single provider-seam module | DEC-008 | Open (low) | Route agent construction through one module. |
| G-14 | ADR-008 still describes Bedrock AgentCore | Our decision log | Open (low) | Superseding ADR. |
| G-15 | Invariants I-1…I-10 not checked | DATA §5 | Open (low) | Fixture check script and test. |
| G-16 | DA-1, U-1 and the W1-F01 divergence not recorded | DEC-009, DEC-006 | **Resolved (5.3E)** for the record; the band itself still needs the label owner | ADR-016 (proposed question Q-11). |
| G-17 | Evaluation suite not built | D6, AC-2, AC-3, AC-4, AC-7 | Partial (5.6) | 150-case acceptance dataset built (22 instructor + 128 synthetic with PROPOSED labels; deterministic baseline 80 pass, 0 fail, 70 inconclusive model-required). Open: label review/approval and the live run. Framework and quality gate complete (all mandatory AC-2/3/4/7/10 and contract §4 metrics, assertions, grounding, senior confirmation, fraud routing, state change, latency, tokens, cost, consistency, budget). Open: the acceptance dataset (22 instructor + synthetic cases) and a live run. **5.7B.3B:** live run r2 was interrupted (no report); a checkpointed re-run (r3) uses `scripts/run_live_evaluation.py`; run log in `docs/live_evaluation_runs.md`. |
| G-18 | No dashboard, alarm or incident drill | D7, AC-8 | Open (high, W5) | |
| G-19 | No runbook | D8, AC-9 | Open (high, W5) | |
| G-20 | Latency and cost not measured | AC-10, ARCH | Partial | 5.7A measured single-run latency and cost (1.1 definitions). Report definitions corrected in 5.7B.2 (ADR-022: cost breakdown, agent queue wait vs execution). Needs the 3-repeat live run. |
| G-21 | No test asserted the access labels against the contract rules | CON §3.2 | **Resolved (5.3E)** | `test_access_rules_contract.py` (100 pairs; labels unchanged). |
| G-22 | Pinned model snapshot unverified against the live API; **OpenAI lists `gpt-4o-mini-2024-07-18` as deprecated, shutdown 2027-01-14** (replacement `gpt-6-luna`; deprecations page read 2026-11-27) | PD-5 | Open (high) | Run the live evaluation before 2027-01-14, or change the model (a re-evaluation) with approval. |
| G-23 | **Python version inconsistency (pending environment consistency issue):** local development uses Python 3.14.2 (`.venv`), CI (`.github/workflows/ci.yml`) and the Docker image (`python:3.11-slim`) use 3.11, and the Lambda runtime is `python3.12` (`aws/deploy_mcp_lambda.py`). Tests run on 3.14 locally and 3.11 in CI; the Lambda ZIP is smoke-tested on 3.12 only when `/usr/bin/python3.12` is available. Version-specific behaviour (syntax, dependency wheels) can pass in one environment and fail in another. | Environment consistency (no instructor requirement) | Open | Choose one target version (or a tested matrix), align `.venv`, CI, Docker and Lambda, and record it in an ADR. Not changed in Step 5.3. Step 5.7B.2: Python 3.11 is not installed locally, so the lifecycle tests ran on 3.14 only; CI (3.11) is the first 3.11 run. |
| G-24 | **Agent calls are serialised (ADR-020).** Concurrent requests queue for the single agent thread; queue wait grows about linearly with the number of claims in flight (measured: 10 simultaneous claims at 250 ms per model call waited up to 2.7 s, and the slowest agent stage took 11.9 s). Average monthly volume does not guarantee acceptable peak latency, and AC-10 is measured one claim at a time. | AC-10, ARCH | Open (accepted limitation) | Load-test at the expected peak concurrency; if needed, move to ADR-020 option B1 (one loop, interleaved calls) or a pool of loop-owning agent threads. |
| G-25 | **Agents SDK tracing exported to OpenAI by default.** Live run 5.7A very likely sent the synthetic prompts and outputs to OpenAI's trace store, which conflicts with SoW §6. | SoW §6, R4 | **Resolved (5.7B.2, software level)** | Tracing switched off in code on every path (ADR-021); verified by subprocess probes of the API, CLI and evaluation paths with the environment set to re-enable it (`test_tracing_and_lifecycle.py`). Data already exported in 5.7A is outside this fix (account owner). |
| G-26 | **Tests wrote to the real decision log.** Simulated runs appended metadata records to `logs/claim_audit.jsonl`: 43 on 2026-12-01 03:03–03:20 UTC (5 from the 5.7B.1 CLI test), plus earlier full-suite runs (47 `CLM-TEST-001` records in total). | R4, test isolation | **Resolved (5.7B.2)** for future runs; history **preserved unchanged** (5.7B.3A) | Recorded with file hashes in `docs/audit_log_test_contamination.md`. Autouse fixture and subprocess redirects prevent recurrence. |
| G-27 | **Document Reader sees the CMS incident date (ADR-023).** Approved context for comparison; the Reader is told to take incident_date from the documents only, but could copy it, weakening the date cross-check. | DEC-009 (period gate), R2 | Open (measure) | Date-verification cases in every live evaluation; withhold the date from the Reader if copying is observed. 5.7B.4B live (60 cases): both documents-do-not-confirm-date cases still raised `incident_date_not_verified_by_documents` (no copying seen; small sample). 5.7B.4C: the Reader is also given `injuries_reported`, with an explicit rule never to report a reference fact as a document finding. |
| G-29 | **Further CMS comparison facts not given to the Reader** (read-only review, 5.7B.4C): vehicle identity (year, make, model, VIN) and `police_report_filed`. | CLS-FRD-007, R2 | Open (needs approval) | Add to `READER_REFERENCE_FIELDS` only with approval and a targeted live check. |
| G-30 | **Decision-claim patterns over-match legitimate wording** (Step 5.7B.4D): e.g. "The final decision is made by a licensed adjuster", "Payment will be issued only after ... confirms". Fails safe (review). | R1, AC-7 | Open (diagnostics first) | Pattern families are now recorded (ADR-024); narrow only proven false positives, with tests in both directions, after approval. |
| G-28 | **Injection scanner is keyword-based and incomplete by nature (ADR-023).** Indirect requests are not recognised. | AC-7, R1 | Accepted limitation | Second layer: the Reader's `embedded_instructions`; outputs are always validated; the model never decides money, gates or routes. |

## 11. Clarification of G-07, G-08 and G-09 (read-only; nothing implemented)

**Decision at the close of Step 5.3 (ADR-018, project decision pending instructor confirmation):** G-07 retained as an outstanding deviation; G-08 deferred to contract v3. **G-09 updated by ADR-019 (Step 5.4B):** ChromaDB is retained for the capstone and retrieval-recall benchmarking is out of scope; DEC-011 remains unchanged and the deviation stays open.

**Is any of this mandatory for final submission?** The final (W5) gate is AC-2, AC-7, AC-8, AC-9 and AC-10 (SoW §5), and D5 is accepted by AC-5 and AC-6. **No acceptance criterion names the six tools, the typed schema or BM25.** They belong to the design the client approved in W2 (D1, AC-1 sign-off) and to accepted decision DEC-011. Departing from an approved design should be recorded as a decision, or raised as a change request (SoW §8). Whether the course grader checks them is **unknown: Requires Business Clarification** with the instructor.

### G-07: the six MCP tools, error codes and idempotency

**Source:** SoW Part 5 (MCP tool contract) §1 "The pilot has six tools, and none of them writes", §2 (error codes), §3.1–§3.6 (tools), §4 (idempotency and retries). It is part of D1 (W2) and was approved under AC-1.

| Contract tool | Purpose (SoW) | Ours | Underlying need already met? |
|---|---|---|---|
| `cms.list_claims` (§3.1) | The console's work queue: claims the caller may read, filtered by `can_read_claim` | None | No console exists (G-12), so nothing consumes it. Not needed for the API's per-claim flow. |
| `cms.get_claim` (§3.2) | Full claim record for the dossier, 403 or 404 | `get_claim` | **Yes** (contract fields since v2; unknown claims return FORBIDDEN by design, PD-7). |
| `docs.list_documents` (§3.3) | Inventory with `ocr_status`, for the completeness and injury checks | Part of `get_documents` (inventory) | **Yes**: v2 returns the full inventory with `ocr_status` and `count`. |
| `docs.get_document` (§3.4) | One document with its OCR text, by `document_id` | Part of `get_documents` (all texts at once) | **Mostly**: text-null-unless-Completed is enforced. Differences: per-claim not per-document; field named `content`, not `ocr_text`. |
| `policy.get_policy` (§3.5) | Declarations, authorised through the claim | `get_policy(claim_id)` | **Yes**. |
| `policy.search_clauses` (§3.6) | Closed-book clause search; "any authenticated user… calls are still audited"; served by the runtime, not the Lambda | `retrieval.search_policy` called in-process | **Partly**: retrieval and the citation-subset check exist, but searches are not authenticated or audited, and there is no `corpus_version`. |

Error codes (§2): UNAUTHENTICATED, FORBIDDEN and INTERNAL are implemented. NOT_FOUND is deliberately replaced by FORBIDDEN. INVALID_ARGUMENT (malformed claim id), RATE_LIMITED (20 calls/s per user) and UPSTREAM_UNAVAILABLE are missing. Retries with back-off (§4) are missing: no error we emit is retryable.

**Minimum changes, if required:** (1) audit each clause search (an audit record with `tool = search_clauses`, query length, result ids) and return `corpus_version`; (2) validate the claim-id pattern and return INVALID_ARGUMENT; (3) optionally split `get_documents` into list and get tools and rename `content` to `ocr_text` (a v3 contract change). `list_claims` only matters if a console is built.

### G-08: typed, closed contract shapes

**Source:** SoW Part 5 §1 "Typed, closed shapes. `additionalProperties: false` everywhere. CSV strings are converted at the edge: Yes/No become booleans, N/A becomes null, and money and counts become numbers. The agents never parse strings like N/A." Part 5 header: "Machine-readable source of truth: `contract/mcp_tools.schema.json`… If the two disagree, the schema wins." Part 6 lists the contract type of every field.

**Current implementation:** responses are closed by projection (contract fields only, since v2), but the values are still the export's CSV strings ("Yes", "N/A", "24500"). The business-rules engine parses them strictly (`_money`, `_yes_no`). The schema file is **not in the session pack**, so it cannot be validated against.

**Underlying requirement already met?** Partly. The goals behind it (no unparsed "N/A" reaching decisions, no extra fields) are met for the deterministic layer and by projection. The agents still see raw strings.

**Minimum changes, if required:** convert values at the server edge using the Part 6 table (booleans, numbers, null), bump the contract to v3, and remove the string parsing from consumers; add a JSON Schema from Part 6 if the instructor's file is not available.

### G-09: DEC-011, BM25 retrieval

**Source:** SoW Appendix A DEC-011 (Accepted 2026-10-07, Grace Liu and Tom Ngata): "OpenSearch BM25 over clause text, loaded from S3 at boot. If OpenSearch is down, the fallback is token-overlap scoring over the same files, so retrieval is still grounded." Revisit trigger: the manual grows beyond ~60 clauses, or W3 retrieval recall on the expected citations is below 95%. Also Part 3 (Retrieval component; "Vector search, text-embedding-3-large → BM25 over clause text"), Part 5 §3.6 and the pricing memo (EC2 for runtime + OpenSearch).

**Current implementation:** ChromaDB vector search with `text-embedding-3-small` over the same 12 clauses (our ADR-005, dated 2026-09-20, which predates DEC-011). It runs locally, with no S3 load and no token-overlap fallback (a retrieval failure falls back to the rules). Every model citation must come from the retrieved set (the DEC-004 validator), which is the grounding guarantee AC-4 measures.

**Underlying requirement already met?** The *grounding* requirement (closed-book, exact clause ids, citations only from retrieval) is met. The *specific technology decision* is not: DEC-011 chose lexical retrieval for precision and explainability on a 12-clause manual. With 12 clauses and five results per query, either method returns most of the manual; recall against expected citations has not been measured.

**Minimum changes, if required:** either (a) implement BM25 over the 12 clause texts (an in-process library is enough at this size; OpenSearch and S3 are deployment choices) with token-overlap as the fallback, keeping the same `search_policy` interface; or (b) record a superseding decision for vector retrieval, justified by a measured recall of at least 95% on the expected citations (the DEC-011 revisit criterion). Either needs approval; no change has been made.
