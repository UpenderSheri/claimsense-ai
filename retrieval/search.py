from openai import OpenAI
import chromadb
from dotenv import load_dotenv

from services.model_config import EMBEDDING_MODEL

# Load API key from .env
load_dotenv()




def search_policy(
    query: str,
    n_results: int = 3
):
    # OpenAI client for embedding queries
    client = OpenAI()

    # Connect to our existing ChromaDB
    chroma_client = chromadb.PersistentClient(
        path="chroma_db"
    )

    # Connect to the instructor's policy collection
    collection = chroma_client.get_collection(
        name="autosure_policy_clauses"
    )

    response = client.embeddings.create(
        model=EMBEDDING_MODEL,
        input=query
    )

    query_embedding = response.data[0].embedding

    results = collection.query(
        query_embeddings=[query_embedding],
        n_results=n_results
    )

    matches = []

    for document, metadata, distance in zip(
        results["documents"][0],
        results["metadatas"][0],
        results["distances"][0]
    ):
        matches.append({
            "clause_id": metadata["clause_id"],
            "title": metadata.get("title"),
            "text": document,
            "distance": distance
        })

    return matches