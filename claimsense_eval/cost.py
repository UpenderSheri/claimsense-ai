"""Token usage and estimated OpenAI cost (Step 5.4C).

Prices come from evals/config/pricing.json (dated, with sources). Agent
tokens are measured (provider usage per call). Embedding tokens are NOT
returned to the workflow, so they are estimated from the query sizes the
workflow records (about 4 characters per token) and flagged as estimates.
Cached-input discounts are not applied: agent cost is an upper bound.
"""

import json
import math
from pathlib import Path

from services.model_config import AGENT_MODEL, EMBEDDING_MODEL

CONFIG_DIR = Path(__file__).resolve().parents[1] / "evals" / "config"
CHARS_PER_TOKEN = 4


def load_pricing(path=None) -> dict:
    return json.loads(Path(path or CONFIG_DIR / "pricing.json").read_text(encoding="utf-8"))


def load_settings(path=None) -> dict:
    return json.loads(Path(path or CONFIG_DIR / "evaluation.json").read_text(encoding="utf-8"))


def usage_of(result: dict | None) -> dict:
    """Measured agent tokens and estimated embedding tokens of one card."""
    execution = (result or {}).get("model_execution") or {}
    calls = execution.get("calls") or []
    queries = execution.get("retrieval_queries") or []
    return {
        "agent_calls": len(calls),
        "input_tokens": sum(c.get("input_tokens") or 0 for c in calls),
        "output_tokens": sum(c.get("output_tokens") or 0 for c in calls),
        "token_usage_complete": all(c.get("input_tokens") is not None and c.get("output_tokens") is not None
                                    for c in calls),
        "embedding_calls": len(queries),
        "embedding_tokens_estimated": sum(math.ceil((q.get("query_chars") or 0) / CHARS_PER_TOKEN)
                                          for q in queries),
    }


def cost_usd(usage: dict, pricing: dict) -> float | None:
    """Estimated cost of one card; None when a price is missing."""
    models = pricing.get("models", {})
    agent, embedding = models.get(AGENT_MODEL), models.get(EMBEDDING_MODEL)
    if agent is None or (usage["embedding_calls"] and embedding is None):
        return None
    total = (usage["input_tokens"] * agent["input_per_1m"] + usage["output_tokens"] * agent["output_per_1m"]) / 1e6
    if embedding is not None:
        total += usage["embedding_tokens_estimated"] * embedding["input_per_1m"] / 1e6
    return round(total, 6)
