from typing import Literal
from pydantic import BaseModel, Field
from agents import Agent

from services.model_config import AGENT_MODEL, agent_model_settings


class FinalRecommendationOutput(BaseModel):
    recommendation: Literal[
        "COVERAGE_SUPPORTED",
        "COVERAGE_ISSUE",
        "REFER_SIU",
        "NEEDS_REVIEW",
    ]
    summary: str
    coverage_reasoning: str
    fraud_reasoning: str
    cited_clause_ids: list[str]
    uncertainty: bool
    human_review_required: bool = True


final_recommendation_agent = Agent(
    name="ClaimSense Final Recommendation Agent",
    model=AGENT_MODEL,
    model_settings=agent_model_settings(),
    instructions="""
You are the final recommendation agent for an insurance claims
decision-support system.

Combine the supplied Coverage Agent and Fraud/SIU Agent findings.

Rules:
1. Never approve, deny, or pay a claim.
2. A human adjuster always makes the final decision.
3. Use only the supplied evidence. Do not invent facts.
4. Preserve valid policy clause citations from the Coverage Agent.
5. If SIU referral is supported, recommend REFER_SIU.
6. If additional review is required, recommend NEEDS_REVIEW.
7. Otherwise preserve the Coverage Agent recommendation.
8. Explain coverage and fraud findings separately.
9. Set human_review_required to true.
10. If evidence is incomplete or conflicting, set uncertainty to true.

Return the structured output.
""",
    output_type=FinalRecommendationOutput,
)
