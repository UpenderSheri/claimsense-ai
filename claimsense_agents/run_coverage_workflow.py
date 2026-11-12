import json
from agents import Runner

from claimsense_agents.coverage_recommendation_agent import coverage_agent

from retrieval.search import search_policy

from services.policy_eligibility import check_policy_period


def load_json(path):
    with open(path, "r") as file:
        return json.load(file)


def main():
    # 1. Load the instructor dataset
    data = load_json("data/instructor/claimsense_data.json")

    claim_id = "CLM-2024-2530"

    claim = next(
        c for c in data["claims"]
        if c["claim_id"] == claim_id
    )

    policy = next(
        p for p in data["policies"]
        if p["policy_id"] == claim["policy_id"]
    )
    policy_period = check_policy_period(
        incident_date=claim["incident_date"],
        policy_start=policy["policy_start"],
        policy_end=policy["policy_end"],
    )

    # 2. Build retrieval context from the actual data
    coverage_query = (
        f"Incident: {claim['incident_description']} "
        f"Damage: {claim['damage_description']} "
        f"Coverage type: {policy['coverage_type']} "
        f"Policy period eligible: {policy_period['policy_period_eligible']}"
    )

    policy_period_query = (
        f"Policy period and coverage eligibility for incident date "
        f"{claim['incident_date']}. "
        f"Policy start date {policy['policy_start']} "
        f"and policy end date {policy['policy_end']}."
    )

    print("Claim:", claim["claim_id"])
    print("Policy:", policy["policy_id"])

 
    # 3. Search ChromaDB

    coverage_matches = search_policy(
        query=coverage_query,
        n_results=2
    )

    policy_period_matches = search_policy(
        query=policy_period_query,
        n_results=2
    )
    
   # Merge and deduplicate retrieved evidence by clause_id
    matches_by_clause = {}

    for match in coverage_matches + policy_period_matches:
        matches_by_clause[match["clause_id"]] = match

    matches = list(matches_by_clause.values())
    

    # 5. Build evidence package for Coverage Agent
    evidence_text = "\n\n".join(
        f"Clause {match['clause_id']}:\n{match['text']}"
        for match in matches
    )


    agent_input = f"""
    Claim facts:
    {json.dumps(claim, indent=2)}

    Authoritative policy facts:
    {json.dumps(policy, indent=2)}

    Deterministic policy-period calculation:
    {json.dumps(policy_period, indent=2)}

    IMPORTANT:
    The policy-period calculation above was performed by deterministic
    application code. Do not recalculate or override this factual result.

    If the incident falls outside the recorded policy period, consider
    any applicable renewal provisions only when supported by supplied
    evidence. Do not assume a renewal occurred.

    Retrieved policy evidence:
    {evidence_text}
    """

    # 6. Run Coverage Agent
    result = Runner.run_sync(
        coverage_agent,
        agent_input
    )

    coverage = result.final_output


    # 7. Validate agent citations deterministically
    retrieved_clause_ids = {
        match["clause_id"] for match in matches
    }

    invalid_citations = [
        clause_id
        for clause_id in coverage.cited_clause_ids
        if clause_id not in retrieved_clause_ids
    ]

    if invalid_citations:
        raise ValueError(
            f"Coverage Agent cited clauses that were not retrieved: "
            f"{invalid_citations}"
        )

    print("\nCoverage Agent Output:")
    print("Recommendation:", coverage.recommendation)
    print("Reasoning:", coverage.reasoning)
    print("Cited clauses:", coverage.cited_clause_ids)
    print("Uncertainty:", coverage.uncertainty)


if __name__ == "__main__":
    main()