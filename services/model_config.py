"""Central model configuration (Milestone 5, Step 5.3C).

Every agent and the retrieval layer read their model settings from here, so
an evaluation report can record exactly what produced a recommendation.

- AGENT_MODEL is a dated snapshot, not a floating alias: "gpt-4o-mini" is the
  alias Milestone 3 used; gpt-4o-mini-2024-07-18 is its published snapshot
  (listed in the installed openai SDK's ChatModel literals). A snapshot does
  not change underneath us; the alias can.
- Temperature 0 for every agent (gpt-4o-mini supports it). Note: temperature 0
  reduces but does not guarantee identical outputs across runs.
- EMBEDDING_MODEL must match the model used to build chroma_db
  (retrieval/ingest.py). OpenAI publishes no dated snapshot for it.

Changing any value here is a model change: re-run the evaluation and record
the change (CONFIG_VERSION) before relying on new results.
"""

from agents import ModelSettings

PROVIDER = "openai"
AGENT_MODEL = "gpt-4o-mini-2024-07-18"
AGENT_TEMPERATURE = 0.0
EMBEDDING_MODEL = "text-embedding-3-small"
CONFIG_VERSION = "model-config-2026-11-24"


def agent_model_settings() -> ModelSettings:
    """Fresh ModelSettings for one agent (not shared, so it cannot be mutated globally)."""
    return ModelSettings(temperature=AGENT_TEMPERATURE)


def model_config_summary() -> dict:
    """JSON-safe description for results, audit and evaluation reports."""
    return {
        "config_version": CONFIG_VERSION,
        "provider": PROVIDER,
        "agent_model": AGENT_MODEL,
        "agent_temperature": AGENT_TEMPERATURE,
        "embedding_model": EMBEDDING_MODEL,
    }
