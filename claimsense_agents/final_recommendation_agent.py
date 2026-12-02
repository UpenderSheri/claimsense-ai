from typing import Literal
from pydantic import BaseModel, Field
from agents import Agent

from services.model_config import AGENT_MODEL, agent_model_settings


class FinalRecommendationOutput(BaseModel):
    """Step 5.7B.4E (ADR-024): no citations and no coverage reasoning of its own.
    The card carries the Coverage Agent's validated citations and reasoning,
    attached by the application; this agent synthesises, it does not cite."""
    recommendation: Literal[
        "COVERAGE_SUPPORTED",
        "COVERAGE_ISSUE",
        "REFER_SIU",
        "NEEDS_REVIEW",
    ]
    summary: str
    fraud_reasoning: str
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
3. Use only the supplied findings. Do not invent facts.
4. Do not produce citations. The Coverage Agent's validated clause
   citations and its coverage reasoning are attached to the card by the
   system.
5. Do not add coverage findings, policy provisions or clause IDs that the
   Coverage Agent did not give. In summary, state the recommendation and
   restate (never extend) the Coverage Agent's conclusion. Clause IDs in the
   business-rule facts are rule sources, not citations.
6. If SIU referral is supported, recommend REFER_SIU.
7. If additional review is required, recommend NEEDS_REVIEW.
8. Otherwise preserve the Coverage Agent recommendation.
9. In fraud_reasoning, explain the Fraud/SIU findings.
10. Set human_review_required to true.
11. If evidence is incomplete or conflicting, set uncertainty to true.

Return the structured output.
""",
    output_type=FinalRecommendationOutput,
)
