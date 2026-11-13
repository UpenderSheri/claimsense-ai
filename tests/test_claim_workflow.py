from unittest.mock import AsyncMock, MagicMock, patch

from claimsense_agents.run_claim_workflow import run_claim_workflow


def test_expired_policy_skips_rag_and_coverage_agent():
    claim = {
        "claim_id": "CLM-TEST-001",
        "policy_id": "POL-TEST-001",
        "incident_date": "2024-03-01",
    }

    policy = {
        "policy_id": "POL-TEST-001",
        "policy_start": "2022-01-31",
        "policy_end": "2023-01-31",
    }

    # Simulate Document Reader extracting the same date.
    extracted = MagicMock()
    extracted.incident_date = "2024-03-01"

    with (
        patch(
            "claimsense_agents.run_claim_workflow.get_claim_data",
            new_callable=AsyncMock,
        ) as mock_mcp,
        patch(
            "claimsense_agents.run_claim_workflow.Runner.run_sync"
        ) as mock_runner,
        patch(
            "claimsense_agents.run_claim_workflow.search_policy"
        ) as mock_search,
    
    ):
        mock_mcp.return_value = {
            "claim": claim,
            "policy": policy,
            "documents": [
                {
                    "document_id": "DOC-TEST-001",
                    "content": "Accident occurred on March 1, 2024.",
                }
            ],
        }
        
        mock_runner.return_value.final_output = extracted

        result = run_claim_workflow("CLM-TEST-001")

        assert result["recommendation"] == "COVERAGE_ISSUE"
        assert result["decision_source"] == "DETERMINISTIC_FALLBACK"
        assert result["human_review_required"] is True

        # Document Reader runs once; Coverage Agent never runs.
        assert mock_runner.call_count == 1

        # No policy retrieval.
        mock_search.assert_not_called()