"""Subprocess probe for tests/test_tracing_and_lifecycle.py (Step 5.7B.2).

Runs ONE real execution path (api | cli | eval) of the application against
the local OpenAI-compatible server and reports whether the Agents SDK
recorded or exported any trace. `control` runs the API path with tracing
re-enabled and a local spy as the ONLY processor, to prove the probe can
detect tracing. The SDK's backend exporter is replaced by a counter before
anything runs, so no trace can leave the process even if tracing were on.

Environment (from the test): OPENAI_BASE_URL (local server), OPENAI_API_KEY
(fake), CLAIMSENSE_JWT_SECRET, CLAIMSENSE_ACCESS_AUDIT_FILE, TEST_DECISION_LOG,
OPENAI_AGENTS_DISABLE_TRACING=false (the application must override it).
Prints one line: PROBE {"traces": n, "spans": n, "exports": n, "model_calls": n}.
"""

import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from agents.tracing import TracingProcessor, add_trace_processor, set_trace_processors
from agents.tracing.processors import BackendSpanExporter

events = {"traces": 0, "spans": 0, "exports": 0}
BackendSpanExporter.export = lambda self, items: events.__setitem__("exports", events["exports"] + len(items))


class Spy(TracingProcessor):
    def on_trace_start(self, trace):
        events["traces"] += 1

    def on_trace_end(self, trace):
        pass

    def on_span_start(self, span):
        events["spans"] += 1

    def on_span_end(self, span):
        pass

    def shutdown(self):
        pass

    def force_flush(self):
        pass


CLAUSES = [{"clause_id": "CLS-COLL-001", "title": "t", "text": "Collision is covered.", "distance": 0.1}]


def api_path() -> int:
    from fastapi.testclient import TestClient

    from api.main import app
    from services.auth import create_access_token, get_user
    with TestClient(app) as client:
        if sys.argv[1] == "control":                   # after startup: prove the probe can see tracing
            from agents import set_tracing_disabled
            set_trace_processors([Spy()])              # the spy only: nothing can be exported
            set_tracing_disabled(False)
        response = client.post("/claims/CLM-2024-1800/recommendation",
                               headers={"Authorization": f"Bearer {create_access_token(get_user('alice'))}"})
    assert response.status_code == 200, response.status_code
    return len(response.json()["model_execution"]["calls"])


def cli_path() -> int:
    import contextlib
    import io

    from claimsense_agents import run_claim_workflow as wf
    from services.auth import create_access_token, get_user
    os.environ["CLAIMSENSE_ACCESS_TOKEN"] = create_access_token(get_user("alice"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert wf.cli_main(["CLM-2024-1800"]) == 0
    return len(json.loads(out.getvalue().split("CENTRAL COORDINATOR RESULT")[1])["model_execution"]["calls"])


def eval_path() -> int:
    from claimsense_eval.loader import load_dataset
    from claimsense_eval.runner import run_cases
    case = next(c for c in load_dataset("evals/datasets/instructor_w1_w2.jsonl").cases if c.case_id == "W1-A01")
    outcome = run_cases([case], "live", allow_live=True, budget_usd=1.0)[0]
    assert outcome.http_status == 200, outcome.http_status
    return len(outcome.result["model_execution"]["calls"])


def main() -> None:
    import services.audit_logger
    services.audit_logger.AUDIT_FILE = Path(os.environ["TEST_DECISION_LOG"])   # never the real logs/
    path = {"api": api_path, "control": api_path, "cli": cli_path, "eval": eval_path}[sys.argv[1]]
    if sys.argv[1] != "control":
        add_trace_processor(Spy())       # alongside the SDK's default (OpenAI) exporter
    with patch("claimsense_agents.run_claim_workflow.search_policy", return_value=CLAUSES):
        calls = path()
    from agents.tracing import get_trace_provider
    get_trace_provider().force_flush()
    print("PROBE " + json.dumps({**events, "model_calls": calls}), flush=True)


if __name__ == "__main__":
    main()
