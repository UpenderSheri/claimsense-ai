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