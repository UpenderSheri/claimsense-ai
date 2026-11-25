import json
from pathlib import Path

import chromadb
from dotenv import load_dotenv
from openai import OpenAI

import sys

# `python retrieval/ingest.py` puts retrieval/ on sys.path, not the project root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.model_config import EMBEDDING_MODEL  # noqa: E402


# 1. Load the instructor's policy corpus
load_dotenv()

DATA_FILE = Path("data/instructor/claimsense_data.json")

with DATA_FILE.open("r", encoding="utf-8") as file:
    data = json.load(file)

clauses = data["corpus"]


# 2. Initialize OpenAI embeddings and ChromaDB
client = OpenAI()

chroma_client = chromadb.PersistentClient(
    path="chroma_db"
)

# Use a separate collection for the instructor corpus.
# This keeps our original POL-001 prototype data untouched.
collection = chroma_client.get_or_create_collection(
    name="autosure_policy_clauses"
)


# 3. Embed and store instructor policy clauses
for clause in clauses:

    clause_id = clause["id"]
    title = clause["title"]
    text = clause["text"]
    file_name = clause["file"]

    response = client.embeddings.create(
        model=EMBEDDING_MODEL,
        input=f"{title}\n\n{text}"
    )

    embedding = response.data[0].embedding

    collection.upsert(
        ids=[clause_id],
        embeddings=[embedding],
        documents=[text],
        metadatas=[{
            "clause_id": clause_id,
            "title": title,
            "file_name": file_name,
            "source": "autosure_instructor_corpus"
        }]
    )

    print("Stored:", clause_id)


print(f"\nIngestion complete: {collection.count()} AutoSure clauses.")