import json
import asyncio

from mcp_client.client import get_claim_data

from claimsense_agents.coverage_recommendation_agent import coverage_agent
from retrieval.search import search_policy
from pathlib import Path

from dotenv import load_dotenv
from agents import Runner

from claimsense_agents.document_reader_agent import document_reader_agent
from services.policy_eligibility import check_policy_period

from claimsense_agents.fraud_siu_agent import fraud_siu_agent
from claimsense_agents.final_recommendation_agent import final_recommendation_agent

from services.audit_logger import log_claim_decision
from services.model_input import claim_for_model, policy_for_model, redact_holder_names

load_dotenv()


DATA_FILE = Path("data/instructor/claimsense_data.json")
DOCUMENT_ROOT = Path("data/synthetic_documents")


def load_claim_data(claim_id):
    """Load a claim and its policy from the instructor dataset."""

    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))

    claim = next(
        (c for c in data["claims"] if c["claim_id"] == claim_id),
        None,
    )

    if claim is None:
        raise ValueError(f"Claim not found: {claim_id}")

    policy = next(
        (p for p in data["policies"]
         if p["policy_id"] == claim["policy_id"]),
        None,
    )

    if policy is None:
        raise ValueError(f"Policy not found: {claim['policy_id']}")

    return claim, policy


def load_documents(claim_id):
    """Load synthetic claim documents."""

    folder = DOCUMENT_ROOT / claim_id

    documents = []

    for file_path in sorted(folder.glob("*.txt")):
        documents.append(
            {
                "document_id": file_path.stem,
                "content": file_path.read_text(encoding="utf-8"),
            }
        )

    return documents


def run_claim_workflow(claim_id):
    """Central Coordinator: initial integration."""

    print(f"\nProcessing claim: {claim_id}")


    # 1. Retrieve claim, policy, and documents through MCP
    mcp_data = asyncio.run(get_claim_data(claim_id))

    claim = mcp_data["claim"]
    policy = mcp_data["policy"]
    documents = mcp_data["documents"]


    if not documents:
        return {
            "claim_id": claim_id,
            "recommendation": "NEEDS_REVIEW",
            "decision_source": "DETERMINISTIC_FALLBACK",
            "reason": "Claim documents are missing. Document verification is required.",
            "human_review_required": True,
        }
    
    print(f"Documents loaded: {len(documents)}")

    # 3. Run Document Reader Agent
    document_text = "\n\n".join(
        f"DOCUMENT ID: {doc['document_id']}\n"
        f"CONTENT:\n{doc['content']}"
        for doc in documents
    )
    document_text = redact_holder_names(document_text, claim, policy)

    result = Runner.run_sync(
        document_reader_agent,
        document_text,
    )

    extracted = result.final_output

    print("\nDocument Reader completed.")
    print("Extracted accident date:", extracted.incident_date)

    # 4. Cross-source validation
    system_date = claim.get("incident_date")
    document_date = extracted.incident_date

    if not document_date or document_date != system_date:
        return {
            "claim_id": claim_id,
            "recommendation": "NEEDS_REVIEW",
            "decision_source": "DETERMINISTIC_FALLBACK",
            "reason": (
                f"Accident date discrepancy or missing date. "
                f"Claims System: {system_date}; "
                f"Documents: {document_date}"
            ),
            "human_review_required": True,
        }

    # 5. Policy eligibility
    eligibility = check_policy_period(
        incident_date=system_date,
        policy_start=policy["policy_start"],
        policy_end=policy["policy_end"],
    )

    if not eligibility["policy_period_eligible"]:
        return {
            "claim_id": claim_id,
            "recommendation": "COVERAGE_ISSUE",
            "decision_source": "DETERMINISTIC_FALLBACK",
            "reason": "Incident falls outside recorded policy period.",
            "human_review_required": True,
        }

    # 6. Retrieve relevant policy clauses
    query = (
        f"Incident: {claim.get('incident_description', '')}. "
        f"Damage: {claim.get('damage_description', '')}. "
        f"Coverage type: {policy.get('coverage_type', '')}. "
        f"Policy eligibility and collision coverage."
    )

    coverage_matches = search_policy(query, n_results=3)
    period_matches = search_policy(
        "Policy period effective date expiration date coverage eligibility",
        n_results=2,
    )

    matches_by_id = {
        match["clause_id"]: match
        for match in coverage_matches + period_matches
    }
    matches = list(matches_by_id.values())

    if not matches:
        return {
            "claim_id": claim_id,
            "recommendation": "NEEDS_REVIEW",
            "decision_source": "DETERMINISTIC_FALLBACK",
            "reason": "No policy clauses were retrieved.",
            "human_review_required": True,
        }

    # 7. Build evidence package for Coverage Agent
    evidence_text = "\n\n".join(
        f"Clause {match['clause_id']}:\n{match['text']}"
        for match in matches
    )

    # Filtered copies for AI models; `claim`/`policy` stay intact for business logic.
    model_claim = claim_for_model(claim)
    model_policy = policy_for_model(policy)

    agent_input = f"""
Claim facts:
{json.dumps(model_claim, indent=2)}

Extracted document facts:
{extracted.model_dump_json(indent=2)}

Authoritative policy facts:
{json.dumps(model_policy, indent=2)}

Deterministic policy eligibility:
{json.dumps(eligibility, indent=2)}

Retrieved policy clauses:
{evidence_text}

Provide a coverage recommendation based only on the supplied evidence.
Cite the retrieved clause IDs supporting your recommendation.
Do not approve or deny the claim; a licensed adjuster makes the final decision.
"""

    # 8. Run Coverage Agent
    result = Runner.run_sync(coverage_agent, agent_input)
    coverage = result.final_output

    # 9. Validate citations using Python
    retrieved_ids = {match["clause_id"] for match in matches}
    cited_ids = set(coverage.cited_clause_ids)

    if not cited_ids or not cited_ids.issubset(retrieved_ids):
        return {
            "claim_id": claim_id,
            "recommendation": "NEEDS_REVIEW",
            "decision_source": "DETERMINISTIC_FALLBACK",
            "reason": "Coverage Agent returned missing or invalid policy citations.",
            "human_review_required": True,
        }

    # 10. Run Fraud/SIU Agent
    fraud_input = f"""
    Claim facts:
    {json.dumps(model_claim, indent=2)}

    Extracted document facts:
    {extracted.model_dump_json(indent=2)}

    Claim documents:
    {document_text}

    Coverage recommendation:
    {coverage.model_dump_json(indent=2)}

    Review the evidence for potential fraud indicators.
    Do not determine fraudulent intent.
    Recommend SIU referral only when supported by evidence.
    """

    fraud_result = Runner.run_sync(
        fraud_siu_agent,
        fraud_input,
    )

    fraud = fraud_result.final_output

    print("\nFraud/SIU Agent completed.")
    print("Fraud recommendation:", fraud.recommendation)
    
    # 11. Run Final Recommendation Agent
    final_input = f"""
    Coverage Agent findings:
    {coverage.model_dump_json(indent=2)}

    Fraud/SIU Agent findings:
    {fraud.model_dump_json(indent=2)}

    Produce one final recommendation for the human adjuster.
    Do not approve or deny the claim.
    """

    final_result = Runner.run_sync(
        final_recommendation_agent,
        final_input,
    )

    final = final_result.final_output

    # 12. Deterministic validation of final recommendation
    valid_citations = set(coverage.cited_clause_ids)
    final_citations = set(final.cited_clause_ids)

    if (
        not final_citations
        or not final_citations.issubset(valid_citations)
    ):
        return {
            "claim_id": claim_id,
            "recommendation": "NEEDS_REVIEW",
            "decision_source": "DETERMINISTIC_FALLBACK",
            "reason": "Final Recommendation Agent returned invalid policy citations.",
            "human_review_required": True,
        }

    # Prevent final agent from weakening an escalation
    if fraud.recommendation == "REFER_SIU":
        recommendation = "REFER_SIU"
    elif fraud.recommendation == "NEEDS_REVIEW":
        recommendation = "NEEDS_REVIEW"
    elif coverage.recommendation in ("COVERAGE_ISSUE", "NEEDS_REVIEW"):
        recommendation = coverage.recommendation
    else:
        recommendation = final.recommendation

    print("\nFinal Recommendation Agent completed.")
    print("Final recommendation:", recommendation)

    return {
        "claim_id": claim_id,
        "recommendation": recommendation,
        "decision_source": "MODEL_WITH_DETERMINISTIC_VALIDATION",
        "summary": final.summary,
        "coverage_reasoning": final.coverage_reasoning,
        "fraud_reasoning": final.fraud_reasoning,
        "cited_clause_ids": final.cited_clause_ids,
        "uncertainty": final.uncertainty or coverage.uncertainty or fraud.uncertainty,
        "fraud_siu": fraud.model_dump(),
        "human_review_required": True,
    }

# Preserve the existing workflow implementation.
_run_claim_workflow_impl = run_claim_workflow


def run_claim_workflow(claim_id):
    result = _run_claim_workflow_impl(claim_id)
    log_claim_decision(result)
    return result

def cli_main(argv=None) -> int:
    """CLI entry point (Milestone 4): requires a real user's JWT.

    Usage:
        export CLAIMSENSE_ACCESS_TOKEN=$(python scripts/get_token.py bob)
        python -m claimsense_agents.run_claim_workflow [CLAIM_ID]

    The token is forwarded to the MCP server, which verifies it and enforces
    claim-level RBAC. There is no bypass and no shared service token.
    """
    import os
    import sys
    import uuid

    from mcp_client.client import MCPToolError
    from services.request_context import request_context

    argv = sys.argv[1:] if argv is None else argv
    claim_id = argv[0] if argv else "CLM-2024-1800"
    token = os.environ.get("CLAIMSENSE_ACCESS_TOKEN")

    if not token:
        print(
            "CLAIMSENSE_ACCESS_TOKEN is not set. Get a token for a real user first:\n"
            "  export CLAIMSENSE_ACCESS_TOKEN=$(python scripts/get_token.py <username>)",
            file=sys.stderr,
        )
        return 2

    try:
        with request_context(None, uuid.uuid4().hex, access_token=token):
            result = run_claim_workflow(claim_id)
    except MCPToolError as error:
        messages = {
            "UNAUTHENTICATED": "Authentication failed: the token is missing, invalid or expired.",
            "FORBIDDEN": f"Access denied: you are not authorized for claim {claim_id}.",
        }
        print(messages.get(error.code, "Claim data could not be retrieved."), file=sys.stderr)
        return 1

    print("\nCENTRAL COORDINATOR RESULT")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(cli_main())