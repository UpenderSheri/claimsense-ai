# DECISIONS.md — ClaimSense AI

Architectural decision log for ClaimSense AI. This file records important
architecture and trust-boundary decisions, why they were made, and their
consequences.

---

## ADR-001 — Deterministic Policy-Period Eligibility

**Date:** September 20, 2026  
**Status:** Accepted

### Context

Claim-system policy status may be stale or conflict with authoritative
policy dates.

### Decision

ClaimSense will determine policy-period eligibility using deterministic
code that compares the policy effective date, expiration date, and loss
date.

The model may interpret applicable policy language using that computed
fact, but it will not calculate policy-period eligibility.

### Rationale

Date eligibility is an exact, deterministic operation. Keeping it in code
provides consistent and reproducible results and prevents model judgment
from overriding authoritative date facts.

### Consequences

ClaimSense must retrieve authoritative policy dates and treat the
deterministic eligibility result as an input to downstream model reasoning.

Conflicting status fields are surfaced rather than trusted over the date
calculation.



---

## ADR-002 — Access Control Before Claim Retrieval and Agent Execution

**Date:** September 20, 2026  
**Status:** Accepted

### Context

ClaimSense processes claim, policy, and document information that must only be available to authorized users.

If claim data is retrieved before authorization is verified, an unauthorized user could potentially expose claim information to the application, retrieval layer, logs, or AI agents.

Prompt instructions are not a security boundary and must not be used to enforce access control.

### Decision

ClaimSense will perform authentication and claim-level authorization before retrieving protected claim data or invoking any AI agent.

The required sequence is:

Authentication → Authorization → Claim Retrieval → Deterministic Processing → Agent Execution.

If authorization fails, ClaimSense will return no protected claim information and no agent will execute for that claim.

Both granted and denied access attempts will be recorded in the audit trail.

### Rationale

Authorization is an exact security control and belongs in deterministic application code rather than model reasoning.

Placing the access-control boundary before data retrieval and agent execution reduces the risk of unauthorized or cross-record data exposure and makes the security behavior independently testable and auditable.

### Consequences

- AI agents never decide whether a user is authorized.
- Unauthorized requests cannot reach the claim-processing agents.
- Protected claim data is not supplied to the model before authorization succeeds.
- Cross-record access must be explicitly tested.
- Authorization decisions and denied requests must be auditable.



---

## ADR-003 — Human Confirmation of Claim Outcomes

**Date:** September 20, 2026  
**Status:** Accepted

### Context

ClaimSense is intended to reduce the time required for an adjuster's first-pass claim assessment by producing recommendations, reasoning, and supporting evidence.

However, insurance claim outcomes are consequential business decisions. Model recommendations may be incomplete, uncertain, or incorrect because of missing evidence, conflicting information, or model error.

The system therefore must distinguish between an AI recommendation and the authoritative claim outcome.

### Decision

ClaimSense will operate as an adjuster copilot rather than an autonomous claim adjudicator.

The system may analyze evidence and recommend an outcome, but a licensed claims adjuster must confirm the final claim decision.

ClaimSense will not autonomously approve or deny a claim.

Any write back to the Claims Management system will occur only after human confirmation and will use deterministic validation, authorization, audit logging, and idempotency controls.

### Rationale

Human confirmation preserves accountability for consequential claim decisions while still allowing AI to accelerate evidence gathering, analysis, and first-pass assessment.

This design also provides a clear boundary between model judgment and business authority.

### Consequences

- Model output is a recommendation, not the final claim decision.
- A licensed adjuster remains accountable for the outcome.
- Automatic approval or denial is outside the current project scope.
- Human confirmation must be captured in the workflow and audit trail.
- Downstream claim-system writes occur only after confirmation.
- Missing or uncertain evidence should result in review or escalation rather than an autonomous decision.



---

## ADR-004 — Evidence-Grounded Model Judgment for Fraud/SIU Routing

**Date:** September 20, 2026  
**Status:** Accepted

### Context

Fraud or Special Investigation Unit (SIU) routing cannot always be determined reliably from a single numeric threshold or simple rule.

Potential fraud indicators may depend on relationships among claim narratives, documents, claim history, inconsistencies, and other evidence.

At the same time, model-generated fraud recommendations must be explainable and traceable to the evidence available for the claim.

### Decision

ClaimSense will use model judgment for Fraud/SIU routing when contextual interpretation is required.

The Fraud Agent will evaluate only the claim information and evidence supplied to it and will produce a structured recommendation with supporting reasoning and evidence references.

The model must not invent evidence or treat unsupported suspicion as fact.

Deterministic code will continue to control exact calculations, access control, validation, and workflow boundaries.

When the available evidence is insufficient or conflicting, the system will represent uncertainty and escalate for human review rather than force a fraud determination.

### Rationale

Fraud assessment is a judgment-oriented task that can require interpretation across multiple pieces of evidence.

Using model reasoning allows ClaimSense to identify contextual relationships that a simple threshold-based rule may miss, while evidence grounding, structured outputs, deterministic validation, and human review provide controls around that judgment.

### Consequences

- Fraud/SIU recommendations must be supported by available claim evidence.
- The model cannot create evidence that was not supplied to it.
- Evidence references must be traceable to their source.
- Missing or conflicting evidence results in uncertainty or escalation.
- Deterministic security and validation controls remain outside the model.
- Fraud routing performance will be evaluated using both recall and precision.


---

## ADR-005 — Closed-Book Policy Retrieval with Mandatory Clause Citations

**Date:** September 20, 2026  
**Status:** Accepted

### Context

Coverage recommendations require interpretation of policy language, but the model must not rely on unsupported general insurance knowledge or invent policy provisions.

ClaimSense therefore needs a controlled mechanism for supplying the model with policy evidence that belongs to the specific policy and policy version associated with the claim.

Semantic retrieval alone is not sufficient because retrieving a semantically similar clause from the wrong policy or policy version could produce an incorrect recommendation.

Model-generated citations must also be verifiable against the evidence actually retrieved for the claim.

### Decision

ClaimSense will use closed-book retrieval over the approved policy corpus.

Deterministic code will first constrain retrieval to the claim's authoritative policy ID and policy version.

Semantic retrieval will then search only within that valid policy boundary to identify relevant policy clauses.

Retrieved evidence will include traceable metadata such as:

- policy ID
- policy version
- clause ID
- clause text

Agents may reason only from the deterministic facts and retrieved evidence supplied to them.

Any policy clause cited by an agent must exist in the retrieved evidence set. Citation IDs will be validated deterministically after model execution.

If required policy evidence cannot be retrieved or citations cannot be validated, the system will represent uncertainty or escalate for human review rather than invent supporting evidence.

### Rationale

This design combines deterministic scoping with semantic retrieval.

Deterministic filtering prevents evidence from another policy or policy version from entering the model's reasoning context, while semantic retrieval allows relevant clauses to be located without relying only on exact keyword matching.

Mandatory citation validation makes model recommendations traceable to actual policy evidence and reduces unsupported or hallucinated policy reasoning.

### Consequences

- Policy ID and policy version must be established before semantic retrieval.
- Retrieval must be scoped to the authorized policy/version boundary.
- Retrieved clauses must retain stable clause IDs and source metadata.
- Agent citations must be a subset of the clauses actually retrieved.
- Invalid or unsupported citations cannot be accepted as successful output.
- Missing or insufficient evidence results in uncertainty or escalation.
- Policy-corpus ingestion and runtime retrieval remain separate processes.


---

## ADR-006 — Controlled Four-Code Claim Recommendation Vocabulary

**Date:** September 20, 2026  
**Status:** Accepted

### Context

ClaimSense uses multiple AI agents to analyze claim evidence and produce recommendations.

Without a controlled output vocabulary, different agents or model executions could express equivalent outcomes using inconsistent language such as "approve," "covered," "proceed," "refer," "investigate," or "needs more information."

That inconsistency would make downstream workflow processing, evaluation, auditing, reporting, and integration with the Claims Management system unreliable.

The system therefore requires a small, explicit set of business-level recommendation outcomes.

### Decision

ClaimSense will normalize claim recommendations into four controlled outcome categories:

1. **COVERAGE_SUPPORTED** — available facts and policy evidence support proceeding with the claim.

2. **COVERAGE_ISSUE** — available facts and policy evidence establish a material coverage problem or support a denial recommendation.

3. **REFER_FRAUD_SIU** — available evidence supports referral to Fraud/Special Investigations Unit for additional investigation.

4. **NEEDS_REVIEW** — evidence is missing, conflicting, insufficient, or otherwise requires additional licensed-adjuster review.

Agents will return structured typed outputs rather than unrestricted free-text decision labels.

Reasoning, evidence references, citations, and uncertainty may accompany the recommendation, but they do not replace the controlled outcome code.

The Recommendation Agent may synthesize specialist-agent findings, but it must produce one of the approved outcome categories and must not create a new decision category.

These values represent recommendations to the licensed adjuster. They are not autonomous final claim adjudications.

### Rationale

A controlled vocabulary creates a stable contract between AI reasoning and deterministic workflow processing.

It allows ClaimSense to evaluate recommendations consistently, route cases predictably, measure performance by outcome category, and integrate model output with downstream systems without depending on variable natural-language responses.

Separating the structured recommendation code from explanatory reasoning also allows the model to provide detailed context while keeping workflow behavior deterministic.

### Consequences

- Agent output schemas must restrict recommendation values to approved categories.
- Free-text reasoning cannot introduce a new business outcome.
- Evaluation cases must define expected outcomes using the same controlled vocabulary.
- Downstream routing must operate on structured outcome codes rather than parsing model-generated prose.
- Missing or conflicting evidence maps to NEEDS_REVIEW rather than forcing a coverage or fraud decision.
- REFER_FRAUD_SIU represents a referral recommendation, not a finding that fraud occurred.
- COVERAGE_ISSUE represents a coverage recommendation and still requires licensed-adjuster confirmation.
- Changes to the four-code vocabulary require an explicit architecture and contract change.


---

## ADR-007 — Evaluation Suite as Acceptance and Deployment Gate

**Date:** September 20, 2026  
**Status:** Accepted

### Context

ClaimSense contains model-based judgment components whose outputs can vary even when the surrounding application code has not changed.

Traditional unit tests alone cannot establish whether the complete AI workflow continues to make acceptable coverage, fraud-routing, evidence-grounding, and uncertainty decisions.

Changes to prompts, models, retrieval behavior, policy data, agent orchestration, or application code could improve one scenario while degrading another.

ClaimSense therefore requires a reproducible evaluation suite that represents the business behaviors and trust boundaries expected from the system.

### Decision

ClaimSense will use a version-controlled evaluation dataset as a formal acceptance test for the AI workflow.

The initial Milestone 1 evaluation set contains 20 representative cases covering the four expected claim outcomes and includes normal, edge, and adversarial scenarios.

The evaluation suite will expand to approximately 150 cases by final handover and will include scenarios such as:

- normal coverage decisions
- coverage issues
- Fraud/SIU referrals
- missing or conflicting evidence
- prompt-injection attempts
- cross-record and cross-claim access attempts
- unsupported citation behavior
- forced autonomous-decision attempts
- uncertainty and escalation behavior

Evaluation ground truth will remain separate from runtime operational claim data.

Expected outcomes from the evaluation dataset must never be supplied to agents as input during normal claim processing.

Evaluation results will be reproducible and measured against defined acceptance criteria.

The CI/CD process will execute the required evaluation suite before deployment artifacts are promoted. A failing required evaluation gate will block deployment until the failure is analyzed, remediated, and successfully re-evaluated.

### Rationale

AI systems require behavioral testing in addition to deterministic software tests.

A version-controlled evaluation suite provides evidence that changes to models, prompts, retrieval, orchestration, or application code have not silently degraded critical business behavior.

Keeping evaluation ground truth separate from runtime data prevents the system from receiving the expected answer as part of its decision context.

Making evaluation a deployment gate converts evaluation from an informal demonstration into an engineering control.

### Consequences

- Evaluation cases and expected outcomes must be version controlled.
- Runtime agents must not have access to evaluation answer keys.
- Evaluation coverage must include normal, edge, failure, security, and adversarial scenarios.
- Model, prompt, retrieval, and orchestration changes require re-evaluation.
- Required evaluation failures block deployment promotion.
- Evaluation results must be reproducible and available as project evidence.
- The suite will grow from the initial 20 cases to approximately 150 cases for final acceptance.
- Deterministic unit tests remain necessary but do not replace end-to-end AI evaluations.

---

## ADR-008 — OpenAI Agents SDK + AWS Bedrock AgentCore Deployment Architecture

**Date:** September 20, 2026  
**Status:** Accepted

### Context

ClaimSense requires a production-oriented architecture for implementing multiple specialized AI agents, structured outputs, deterministic controls, retrieval, observability, evaluation, and eventual cloud deployment.

The project needs an agent framework that supports explicit agent responsibilities and typed outputs while allowing deterministic application code to remain outside the model.

The deployment architecture must also provide a path from local development to a containerized, observable, secure, and recoverable cloud environment.

The selected project technology stack is OpenAI + AWS Bedrock AgentCore, consistent with the capstone technology-stack guidance.

### Decision

ClaimSense will use the OpenAI Agents SDK as the primary framework for model-based agent execution and orchestration.

Specialized agents will have explicit responsibilities, instructions, and typed output contracts. Model-based judgment will remain separated from deterministic application controls such as authorization, date and monetary calculations, validation, citation verification, workflow state, and idempotent writes.

OpenAI models will provide the model reasoning capability used by the agents.

ClaimSense will use retrieval over the approved policy corpus to provide evidence to agents. The current implementation uses ChromaDB for vector retrieval. Retrieval infrastructure may be replaced or adapted for the target cloud environment without changing the agent contracts or trust boundaries.

AWS is the selected target cloud platform for the capstone deployment architecture.

AWS Bedrock AgentCore will be the target AWS agent-runtime and operational platform where appropriate for deploying and operating the ClaimSense agent system. AgentCore will be introduced as the project moves from local development into AWS-based deployment and operations.

The application will be designed for containerized execution and will use AWS services, including Bedrock AgentCore and other appropriate AWS services, for application/agent hosting, operational monitoring, logging, alarms, and recovery.

Development may occur locally or in GitHub Codespaces, but deployment-specific configuration, credentials, and secrets will remain external to application source code.

The architecture will preserve the same trust boundaries across development and deployment environments:

- authorization before claim data retrieval or agent execution
- deterministic processing for exact facts and security controls
- model reasoning only within supplied evidence boundaries
- structured and validated agent outputs
- licensed-adjuster confirmation before final claim action
- auditable execution and operational evidence

### Rationale

The OpenAI Agents SDK provides a structured mechanism for implementing specialized agents with explicit instructions and typed outputs while allowing ClaimSense to keep deterministic controls in normal application code.

This separation supports the project's deterministic-spine architecture and makes model behavior easier to validate, evaluate, and audit.

AWS Bedrock AgentCore provides a target AWS environment for deploying and operating agent-based workloads as ClaimSense progresses from local development toward cloud execution.

Using OpenAI for model-based agent reasoning while using AWS Bedrock AgentCore and AWS infrastructure for deployment and operations preserves separation between the agent implementation, deterministic business controls, retrieval, and operational infrastructure.

Keeping retrieval, agent contracts, deterministic controls, and deployment infrastructure loosely coupled allows individual implementation technologies to evolve without changing ClaimSense's core trust boundaries.

### Consequences

- Agent implementations will use the OpenAI Agents SDK and typed output contracts.
- OpenAI models will provide model reasoning for the ClaimSense agents.
- AWS Bedrock AgentCore is part of the selected target deployment and operational architecture.
- OpenAI model access and credentials must be managed outside source code.
- AWS credentials and deployment configuration must be managed outside source code.
- Deterministic security and business controls must not be delegated to the Agents SDK, AgentCore, or model.
- ChromaDB is the current vector retrieval implementation, not a permanent business contract.
- The application must support containerized execution.
- AWS deployment must eventually provide operational evidence such as logs, metrics, alarms, and recovery procedures.
- Local development and AWS deployment must preserve equivalent security and trust-boundary behavior.
- Cloud deployment status must be distinguished from architectural intent; AWS/AgentCore access alone does not constitute completed deployment.
- Changes to the agent framework or target cloud platform require architectural review if they affect agent contracts, trust boundaries, evaluation, security, or operational behavior.

---

## ADR-009 — JWT Authentication with Argon2 Demo Credentials

**Date:** November 18, 2026  
**Status:** Accepted

### Context

Milestone 4 requires authenticated access to the API and the MCP layer. The SoW
prefers Cognito but allows a signed-JWT fallback (DEC-012). The instructor data
defines five users and four CMS groups but no passwords, and the instructor must
be able to run the project from a fresh clone without our secrets.

### Decision

- `POST /token` implements the OAuth2 password flow. Passwords are verified
  against Argon2id hashes in a git-ignored credentials file created locally
  with hidden prompts (`scripts/create_demo_credentials.py`). Unknown users and
  wrong passwords are indistinguishable (same 401, equal timing).
- Tokens are HS256 JWTs signed with `CLAIMSENSE_JWT_SECRET` (≥ 32 bytes), valid
  for 30 minutes, with `sub`, `iss`, `iat`, `exp`, and Cognito-shaped
  `cognito:groups` plus `group`.
- Verification accepts only HS256 and requires signature, issuer, expiry and
  the required claims. Missing, expired, forged or `alg: none` tokens return 401.
- Group claims in the token are informational. The user's group is always
  re-read from the instructor data.
- The CLI requires a real user's token (`scripts/get_token.py`); there is no
  service or superuser token.

### Rationale

A shared-secret JWT satisfies the DEC-012 fallback without external identity
infrastructure, and Cognito-shaped claims keep a later move to Cognito a
configuration change. Re-reading the group from trusted data means a validly
signed token cannot raise its own privileges.

### Consequences

- Each environment needs its own JWT secret and demo credentials; none are committed.
- Tests create temporary secrets and credentials, so CI needs no secrets.
- Production requires Cognito or the client's identity provider.
- Tested by: invalid-token cases, elevated-group tokens, tampered tokens, login tests.

---

## ADR-010 — Two-Layer RBAC from the Instructor Access Data

**Date:** November 18, 2026  
**Status:** Accepted

### Context

The SoW requires RBAC for the four CMS groups and a two-user test (AC-5). The
instructor data already contains a per-claim access decision with a reason for
every user.

### Decision

- Authorization runs in deterministic code before any MCP, RAG or agent call
  (implements ADR-002).
- Layer 1: the user's group must be a known CMS group with
  `claims:recommend` (all four groups have it).
- Layer 2: `claims[].access[user].allowed` must be exactly `true`.
- Unknown users, groups, claims and missing rules are denied (fail closed).
- Denials return a generic 403; the instructor's detailed reason is written to
  the audit log only, so users do not learn colleagues' assignments.

### Rationale

Using the instructor's decisions as the source of truth avoids re-implementing
assignment, fraud-score and escalation rules and keeps results consistent with
the course data.

### Consequences

- RBAC changes come from the data, not code.
- Tested by the AC-5 test and a 100-case matrix (5 users × 20 claims) through
  the API, repeated as 200 calls inside the MCP server.

---

## ADR-011 — Independent JWT Verification and Audit at the MCP Boundary

**Date:** November 20, 2026  
**Status:** Accepted

### Context

The SoW describes the MCP layer as "the only path to client data: authn, authz,
audit, typed tools", with the caller's own JWT forwarded and no shared
superuser token (risk R3, DEC-013).

### Decision

- The API forwards the authenticated user's JWT through a per-request context
  to the MCP client. Over stdio it travels in MCP request metadata
  (`claimsense/access_token`); over HTTP in the `Authorization: Bearer` header,
  and a different token in metadata is rejected. It is never a tool argument.
- Every MCP tool verifies the JWT and claim access itself before reading data.
- `get_policy` takes a `claim_id` and returns only the policy of a readable claim.
- The MCP server writes exactly one audit record per call; the client writes none.
- Errors use the contract envelope with generic messages and are returned, not
  raised. The API maps MCP `UNAUTHENTICATED`/`FORBIDDEN` to 401/403.

### Rationale

Defense in depth: a bug or bypass in the API cannot expose claim data, because
the MCP layer enforces the same rules with the real user's identity.

### Consequences

- The CLI and smoke test need a real user token.
- Tested by direct MCP tests, the MCP RBAC matrix, an API-bypass test (MCP still
  denies alice), JWT-leak tests and concurrent-request isolation tests.

---

## ADR-012 — Data Minimisation in AI Model Inputs

**Date:** November 19, 2026  
**Status:** Accepted

### Context

The Milestone 3 workflow placed full claim and policy records in agent prompts,
including the holder's name, the assigned adjuster and the access map. The SoW
states that model calls send claim data "with the holder name removed" and that
the requesting user's identity is never sent to a model (DEC-005).

### Decision

- Before building prompts, the workflow removes `holder`, `assigned_adjuster`,
  `access`, `holder_first`, `holder_last` and `documents[].uploaded_by`.
- The holder's full, first and last name are replaced in document text with
  `[POLICYHOLDER]` (case-insensitive, whole words).
- The original records stay unchanged for RBAC, MCP, audit and business logic.
- The requesting user's identity and JWT never enter prompts.

### Consequences

- Agent responsibilities and outputs are unchanged.
- Other personal data in documents (witness names, VINs) still reaches the model;
  name variants are not caught.
- Tested by regression tests that inspect all four agent prompts.

---

## ADR-013 — MCP Server on AWS Lambda (Function URL + Web Adapter)

**Date:** November 24, 2026  
**Status:** Accepted (deployed and validated in the author's personal AWS account)

### Context

SoW deliverable D5 requires the MCP integration server on AWS Lambda with JWT
verification, secrets in SSM SecureString and audit records in CloudWatch Logs.
ADR-008 names Bedrock AgentCore as the target agent runtime. The IK lab account
denies Lambda, and API Gateway and Cognito were denied in the reference lab.

### Decision

- The same MCP server code runs on Lambda over MCP Streamable HTTP (stateless,
  JSON responses), packaged as a ZIP (Python 3.12, x86_64) with the AWS Lambda
  Web Adapter layer.
- A Function URL with `AuthType NONE` is used; every MCP tool requires a valid
  user JWT (the DEC-012 in-function verification). A Host allowlist and browser
  Origin rejection protect the endpoint.
- The JWT secret is stored as an SSM SecureString and loaded at cold start;
  start-up fails closed if it cannot be loaded. Audit records go to stdout and
  CloudWatch Logs (90-day retention).
- Reserved concurrency of 2 is mandatory: the deploy stops before creating the
  public URL if it cannot be set and verified.
- Only the MCP layer is deployed. The API, workflow, agents and RAG stay in the
  development environment. This clarifies ADR-008 for the MCP layer; AgentCore
  hosting of the agents is not implemented.

### Rationale

Lambda with a Function URL is the simplest service that satisfies D5 without
API Gateway or Cognito. Reusing the same server and access code keeps local and
cloud behaviour identical.

### Consequences

- Deployment is scripted, plan-by-default and repeatable (`aws/deploy_mcp_lambda.py`).
- The first deployment stopped at the concurrency step on a new account's quota
  of 10; after a quota increase it completed. AC-5 and AC-6 passed against the
  deployed Lambda (evidence tokens were issued directly with the target secret
  and the agents were mocked; see README).
- Cost is about $0/month at capstone volumes; emergency stop is reserved
  concurrency 0.
- The deployer IAM policy allows writing inline policies on the execution role
  (privilege-escalation path); it must be tightened with a permissions boundary
  or an administrator-created role before use in the IK account.

---

## ADR-014 — AWS Account Portability with Deployment Targets

**Date:** November 21, 2026  
**Status:** Accepted

### Context

The deployment goes to the author's personal AWS account first and may move to
the IK lab account later, ideally without code changes and without risk of
deploying to the wrong account or reusing secrets.

### Decision

- A named target (`personal`, `ik`) selects the AWS CLI profile, region
  (default `us-east-1`), optional pinned account ID (git-ignored settings file),
  the target's own JWT secret (`CLAIMSENSE_JWT_SECRET_<TARGET>`) and demo
  credentials file.
- AWS calls use only the target's profile and region; credential variables in
  the shell are removed so they cannot redirect a deployment.
- Before any change: identity check, refusal of root credentials and of any
  account other than the pinned one, and confirmation by typing the account's
  last 4 digits.
- A secret shared by two targets is refused; secrets are never copied between accounts.
- Account IDs, role ARNs, URLs and parameter ARNs are discovered at run time,
  never written in code. Evidence is stored per target and git-ignored.

### Consequences

- Moving to the IK account means signing in to its profile, creating its secret
  and credentials, and deploying - no code changes.
- The deployer policy uses wildcards rather than account IDs so it can be granted
  in any account (subject to the ADR-013 IAM concern).

---

## ADR-015 — Structured Audit Logging and Observability Signals

**Date:** November 19, 2026  
**Status:** Accepted

### Context

The SoW asks two Week-4 questions: "who read what, and is it healthy", and
requires every MCP call during the AC-5 test to be logged with user id,
action, resource id and result (AC-6). Audit logs must hold ids, not content.

### Decision

- One JSON audit line per login, token failure, authorization decision,
  workflow run and MCP call, with the SoW AuditRecord fields
  (`timestamp, request_id, user_id, user_group, tool, resource_id, result,
  reason, contract_version`).
- One JSON request-metrics line per HTTP request (`status`, `duration_ms`) for
  error rate and latency; workflow records include `duration_ms`.
- Passwords, JWTs, secrets, query strings and claim contents are never logged.
- `scripts/scan_logs.py` scans logs for holder names, VINs, claim text, JWTs,
  hashes and keys without printing values.

### Consequences

- The same records go to a local file or to CloudWatch (stdout sink on Lambda).
- CloudWatch dashboards, alarms and an incident drill remain Week-5 work.
---

## ADR-016 — First-Pass Approval Band Unresolved; Interim Design Assumption DA-1

**Date:** November 25, 2026\
**Status:** Accepted as an interim project decision. **Not** an instructor
requirement; to be replaced when the label owner defines the band.

### Context

SoW DEC-009 (accepted 2026-10-06, Bob Reyes) sets the gate order: fraud →
coverage → total loss → injury → documentation → **"First-pass band → approve.
Everything else → flag_review."** The first-pass band is not defined anywhere
in the SoW, its appendices or the policy manual (unresolved item **U-1**). No
monetary, fraud-score or total-loss band may be invented.

The deterministic engine (`services/business_rules.py`) therefore cannot
recommend `approve` on its own. Three Week 1 cases are labelled `approve`
(W1-A01, W1-A03, W1-A04; W1-A02 and W1-A05 are not in the session pack).

### Decision (DA-1)

- A claim that passes every confirmed DEC-009 gate (fraud, coverage, total
  loss, injury, documentation) with valid inputs is marked
  `eligible_for_approval`. The engine's own outcome stays `flag_review`
  (`gate_fired = first_pass_band_unresolved`).
- The workflow may turn eligibility into an `approve` **recommendation** only
  when the AI analysis completed, every output passed deterministic
  validation, the incident date was confirmed by the documents, and no agent
  raised any concern (`services/recommendation_policy.combine`).
- Model failure, missing evidence, invalid output, an injection flag or any
  concern gives `flag_review`. Mandatory routes and denials are never changed
  by DA-1.
- `approve` is never an approval or a payment: a licensed adjuster confirms
  every recommendation (CLS-PAY-012).

### Known divergence: W1-F01

W1-F01 (CLM-2024-2895) is labelled `flag_review` with gate "6 default". It
passes every confirmed gate, so under DA-1 it is rule-eligible: if the AI
analysis is clean, the workflow would recommend `approve`, which disagrees
with the label. **The label is kept exactly as published** (DEC-006: labels
belong to Bob Reyes) and **no claim-specific logic is added**. Whether the
real agents raise a concern on this claim is measured by the evaluation suite.

### Consequences

- The three `approve` labels can only be met with real model behaviour; the
  rules alone give `flag_review` (16 of 19 available labels match by rules).
- W1-F01 is a known risk of a false approve under DA-1 and must be reported in
  every evaluation run until the band is defined.
- **Open question for the label owner (Q-11, proposed):** what is the
  first-pass approval band, and does W1-F01 fall outside it? The answer
  replaces DA-1 with a deterministic gate 6.
- Related unresolved assumptions, documented in `services/business_rules.py`:
  U-2 (every claim is first-party), U-3 (OCR "Failed" is reserved and
  unhandled), U-4 (position of an unknown incident type in the gate order),
  U-5 (fraud suspicion below 0.70 is model judgment and may only escalate to
  review).

---

## ADR-017 — MCP Contract v2: Data Minimisation, OCR Suppression and Fail-Closed Versioning

**Date:** November 25, 2026\
**Status:** Accepted (local code). The deployed Lambda still runs v1 and must
be rebuilt and redeployed (`docs/mcp_deployment_compatibility.md`).

### Context

- SoW DEC-013 and contract §1: the holder name is not in the contract, and a
  tool returns only what an agent needs. Our tools returned the full internal
  records, including the holder name, the access map (whose reasons name other
  users), the assigned adjuster and document uploaders.
- Contract §3.4: OCR text is null unless `ocr_status` is Completed.
- Contract §6: removing or renaming a field, or tightening a type, is a new
  major version.

### Decision

- `get_claim`, `get_policy` and `get_documents` return contract fields only
  (SoW data shapes §1–§3). The internal records stay on the server for RBAC.
- `assigned_adjuster` and `uploaded_by` are listed in the contract but marked
  "never sent to the model"; no consumer needs them, so they are withheld
  (project decision under the minimum-data rule).
- `get_documents` returns `{contract_version, claim_id, documents, count}`:
  the full inventory, contract document ids, text only for Completed
  documents, holder names redacted on the server.
- Contract version `claimsense-mcp-2.0`. The client rejects any response that
  is not major version 2, or that carries withheld fields or pending OCR text
  (`MCPContractError`); the workflow stops before rules or agents run.

### Consequences

- An outdated server cannot silently feed pending text or personal data into
  a recommendation; the request fails instead (API: generic 500, audited).
- The output validator checks the whole identity pool for leaked user ids and
  names, since the runtime no longer receives them per claim.
- Typed contract shapes (booleans and numbers instead of CSV strings) and the
  remaining contract tools are still open (RTM G-07, G-08).

---

## ADR-018 — Retained Contract and Retrieval Deviations at the Close of Step 5.3

**Date:** November 25, 2026\
**Status:** Accepted as **project decisions**. They depart from instructor
material, so each **requires instructor confirmation**; none of them is an
instructor approval.

### Context

The requirements traceability matrix
(`docs/requirements_traceability_matrix.md`, section 11) found three
departures from the approved SoW design. None is named by an acceptance
criterion, but each changes something the client approved in Week 2 (D1 /
AC-1) or an accepted decision.

### Decision

1. **G-07, MCP tools (contract §2–§4).** Keep the current three tools
   (`get_claim`, `get_policy(claim_id)`, `get_documents`) instead of the
   contract's six; keep FORBIDDEN for unknown claims instead of NOT_FOUND.
   Recorded as an **outstanding contract deviation**: `cms.list_claims`,
   per-document `docs.get_document`, an audited `policy.search_clauses`, the
   INVALID_ARGUMENT / RATE_LIMITED / UPSTREAM_UNAVAILABLE codes and retries
   are not implemented.
2. **G-08, typed contract shapes (contract §1).** **Deferred** to a future
   contract v3. Values stay as the export's strings; the business-rules engine
   parses them strictly.
3. **G-09, DEC-011 BM25 retrieval.** **Keep ChromaDB vector retrieval**
   (`text-embedding-3-small`, our ADR-005). Measure retrieval recall against
   the expected citations during the evaluation (Step 5.4) **before** proposing
   a superseding decision for DEC-011, using DEC-011's own revisit criterion
   (recall below 95%). No BM25 or hybrid retrieval is implemented now.
4. **Deployment.** Use the **local MCP server** until the AWS Lambda is rebuilt
   and redeployed with contract v2 (ADR-017); the current client refuses the
   deployed v1 server.

### Consequences

- The RTM keeps G-07, G-08 and G-09 open with status "Requires Business
  Clarification".
- The evaluation design (Step 5.4) must include a retrieval-recall measurement
  per case (expected citations vs retrieved clause ids).
- If the instructor rejects any of these, the change goes through SoW §8 change
  control and a new ADR.

---

## ADR-019 — Evaluation Framework Scope; ChromaDB Retained for the Capstone

**Date:** November 25, 2026\
**Status:** Accepted as a **project decision**. It departs from instructor
decision DEC-011, so it **requires instructor confirmation**; DEC-011 itself
is unchanged and the deviation stays open in the RTM (G-09).

### Context

ADR-018 kept ChromaDB vector retrieval and planned to measure retrieval
recall during the evaluation before proposing a superseding decision for
DEC-011 (BM25; revisit if recall on expected citations is below 95%). The
priority is now to complete and submit the capstone without extra
complexity.

### Decision

1. **ChromaDB is retained for the current capstone implementation.** No BM25,
   hybrid retrieval or retrieval comparison will be built.
2. **Retrieval-recall benchmarking and the 95% recall condition are removed
   from the evaluation scope.** The evaluation still checks citation
   validity (AI citations within the retrieved set, SoW AC-4) and evidence
   grounding.
3. The evaluation framework (docs/evaluation_framework_design.md) runs every
   case through the production path (FastAPI endpoint, JWT, RBAC, local MCP
   v2 server). Production changes are limited to evidence capture and a
   controlled, evaluation-only data override that is refused on Lambda.
4. Mocked results and rule-based fallbacks never pass a case that requires the
   model; such cases are `inconclusive` and make the gate invalid.
5. Instructor labels are preserved verbatim. Synthetic labels are derived from
   documented requirements; project approval is recorded separately from
   instructor or client approval. Mocked validator cases are a separate suite
   and are not counted among the 150 acceptance cases.

### Consequences

- DEC-011's revisit trigger cannot be checked by this project; the RTM keeps
  DEC-011 as a deviation requiring business clarification.
- Retrieval quality is visible only through citation validity and grounding.
- The acceptance dataset, the remaining scorers (assertions, latency, cost,
  determinism) and CI integration are later steps.
