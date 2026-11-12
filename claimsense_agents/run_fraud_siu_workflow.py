import json

from dotenv import load_dotenv
from agents import Runner

from claimsense_agents.fraud_siu_agent import fraud_siu_agent

load_dotenv()


def main():
    claim_evidence = {
        "claim_id": "CLM-TEST-SIU-002",
        "incident_date": "2024-02-14",
        "incident_type": "Parking lot collision",
        "documents": [
            {
                "document_id": "DOC-001",
                "content": (
                    "Police report: The collision occurred on "
                    "February 14, 2024. Damage was observed "
                    "on the rear bumper."
                ),
            },
            {
                "document_id": "DOC-002",
                "content": (
                    "Claim form: The collision occurred on "
                    "February 14, 2024. The claimant requests "
                    "payment for rear bumper damage and "
                    "major front-end engine damage."
                ),
            },
            {
                "document_id": "DOC-003",
                "content": (
                    "Independent inspection: Rear bumper damage "
                    "is consistent with the reported collision. "
                    "The major front-end engine damage appears "
                    "unrelated to this collision and predates "
                    "the reported incident."
                ),
            },
        ],
        "claim_history": [],
    }

    result = Runner.run_sync(
        fraud_siu_agent,
        json.dumps(claim_evidence, indent=2),
    )

    output = result.final_output

    print("\n=== FRAUD/SIU AGENT OUTPUT ===")
    print(output.model_dump_json(indent=2))


if __name__ == "__main__":
    main()