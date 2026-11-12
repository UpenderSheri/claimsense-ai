from dotenv import load_dotenv
load_dotenv()

from pathlib import Path
from agents import Runner

from claimsense_agents.document_reader_agent import document_reader_agent


CLAIM_ID = "CLM-2024-1800"

DOCUMENT_FOLDER = Path("data/synthetic_documents") / CLAIM_ID


def load_claim_documents():
    documents = []

    for file_path in sorted(DOCUMENT_FOLDER.glob("*.txt")):
        text = file_path.read_text(encoding="utf-8")

        documents.append(
            {
                "document_id": file_path.stem,
                "filename": file_path.name,
                "content": text,
            }
        )

    return documents


def run_workflow():
    documents = load_claim_documents()

    if not documents:
        raise RuntimeError(
            f"No documents found for claim {CLAIM_ID}"
        )

    print(f"Claim ID: {CLAIM_ID}")
    print(f"Documents loaded: {len(documents)}")

    document_text = "\n\n".join(
        f"DOCUMENT ID: {doc['document_id']}\n"
        f"CONTENT:\n{doc['content']}"
        for doc in documents
    )

    result = Runner.run_sync(
        document_reader_agent,
        document_text,
    )

    output = result.final_output

    print("\n=== DOCUMENT READER AGENT OUTPUT ===")
    print(output.model_dump_json(indent=2))


if __name__ == "__main__":
    run_workflow()