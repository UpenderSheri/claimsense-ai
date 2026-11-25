"""Step 5.3C: central model configuration. No OpenAI calls: the Agent objects
and the retrieval call are inspected or mocked."""

import re
from unittest.mock import MagicMock, patch

from claimsense_agents.coverage_recommendation_agent import coverage_agent
from claimsense_agents.document_reader_agent import document_reader_agent
from claimsense_agents.final_recommendation_agent import final_recommendation_agent
from claimsense_agents.fraud_siu_agent import fraud_siu_agent
from services import model_config

AGENTS = [document_reader_agent, coverage_agent, fraud_siu_agent, final_recommendation_agent]


def test_agent_model_is_a_dated_snapshot_at_temperature_zero():
    assert re.fullmatch(r"gpt-4o-mini-\d{4}-\d{2}-\d{2}", model_config.AGENT_MODEL)
    assert model_config.AGENT_TEMPERATURE == 0


def test_snapshot_is_known_to_the_installed_openai_sdk():
    from openai.types.shared import chat_model
    assert model_config.AGENT_MODEL in chat_model.ChatModel.__args__


def test_all_four_agents_use_the_central_configuration():
    for agent in AGENTS:
        assert agent.model == model_config.AGENT_MODEL
        assert agent.model_settings.temperature == model_config.AGENT_TEMPERATURE
    # Each agent has its own settings object (no shared mutable state).
    assert len({id(agent.model_settings) for agent in AGENTS}) == len(AGENTS)


def test_no_agent_module_hardcodes_a_model_name():
    import inspect
    import claimsense_agents.coverage_recommendation_agent as c
    import claimsense_agents.document_reader_agent as d
    import claimsense_agents.final_recommendation_agent as f
    import claimsense_agents.fraud_siu_agent as s
    for module in (c, d, f, s):
        assert not re.search(r'model\s*=\s*"', inspect.getsource(module))


def test_retrieval_uses_the_central_embedding_model():
    from retrieval import search
    client = MagicMock()
    client.embeddings.create.return_value.data = [MagicMock(embedding=[0.0])]
    collection = MagicMock()
    collection.query.return_value = {"ids": [[]], "documents": [[]], "metadatas": [[]], "distances": [[]]}
    with patch.object(search, "OpenAI", return_value=client), \
         patch.object(search.chromadb, "PersistentClient") as chroma:
        chroma.return_value.get_collection.return_value = collection
        search.search_policy("collision", n_results=1)
    assert client.embeddings.create.call_args.kwargs["model"] == model_config.EMBEDDING_MODEL


def test_summary_is_json_safe_and_complete():
    import json
    summary = model_config.model_config_summary()
    assert json.loads(json.dumps(summary)) == summary
    assert summary == {"config_version": model_config.CONFIG_VERSION, "provider": "openai",
                       "agent_model": model_config.AGENT_MODEL, "agent_temperature": 0.0,
                       "embedding_model": model_config.EMBEDDING_MODEL}
