"""ClaimSense agents.

Step 5.7B.2 (ADR-021): OpenAI Agents SDK tracing is switched OFF for every
process that uses the agents (API, CLI, evaluation runner, demo scripts).
The SDK otherwise exports traces (agent inputs, outputs and spans) to
OpenAI's trace store by default, which conflicts with SoW §6 (model inputs
and outputs are not retained beyond the request). This runs on the first
import of any claimsense_agents module, before any agent can run, and
overrides OPENAI_AGENTS_DISABLE_TRACING (a programmatic setting takes
precedence over the environment in the SDK). Our own audit logs and
evaluation evidence (response ids, token usage, timings) do not use SDK
tracing and are unaffected.
"""

from agents import set_tracing_disabled


def disable_sdk_tracing() -> None:
    """Switch the Agents SDK trace provider off (idempotent)."""
    set_tracing_disabled(True)


disable_sdk_tracing()
