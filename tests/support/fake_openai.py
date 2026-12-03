"""A local, OpenAI-compatible Responses API server for tests (Step 5.7B.1).

It lets the REAL OpenAI Agents SDK (Runner.run_sync, the shared async HTTP
client, connection pooling, keep-alive) run end to end without any call to
OpenAI. It answers POST /v1/responses with a valid structured output for
whichever ClaimSense agent asked (recognised from the output schema), and
records every call: response id, claim ids seen in the prompt, the client
connection used and timings.

Keep-alive is ON (HTTP/1.1), like the real API: that is what exposed the
event-loop defect.
"""

from __future__ import annotations

import itertools
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CLAIM_ID = re.compile(r"\b(?:CLM-\d{4}-\d{4}|SYN-[A-Z]+-\d{4})\b")
INSTRUCTOR_DATA = Path(__file__).resolve().parents[2] / "data/instructor/claimsense_data.json"


def instructor_incident_dates() -> dict[str, str]:
    data = json.loads(INSTRUCTOR_DATA.read_text(encoding="utf-8"))
    return {c["claim_id"]: c["incident_date"] for c in data["claims"]}


def _texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


def _agent(schema_properties: set[str]) -> str:
    if "siu_referral_recommended" in schema_properties:
        return "fraud"
    if "fraud_reasoning" in schema_properties:
        return "final"
    if "policy_exception" in schema_properties:
        return "coverage"
    if "incident_date" in schema_properties:
        return "reader"
    return "unknown"


# Documents the Reader was given WITH text (pending ones carry an OCR STATUS line instead).
READABLE_DOCUMENT = re.compile(r"DOCUMENT ID: (DOC-\d{5})\n(?:DOCUMENT TYPE: [^\n]*\n)?CONTENT:")


def _output(agent: str, claim_ids: list[str], incident_dates: dict[str, str], prompt: str = "") -> dict:
    if agent == "reader":     # confirms the recorded date, the account and the damage (the documents agree)
        date = incident_dates.get(claim_ids[0]) if len(claim_ids) == 1 else None
        return {"incident_date": date, "incident_type": None, "vehicle": None,
                "missing_information": [], "conflicting_information": [], "summary": "ok",
                "exclusion_indicators": [], "embedded_instructions": [],
                "incident_account": {"assessment": "consistent",
                                     "supporting_document_ids": sorted(set(READABLE_DOCUMENT.findall(prompt)))},
                "damage_evidence": {"assessment": "consistent_with_incident",
                                    "supporting_document_ids": sorted(set(READABLE_DOCUMENT.findall(prompt)))}}
    if agent == "coverage":
        return {"recommendation": "COVERAGE_SUPPORTED", "reasoning": "ok", "cited_clause_ids": ["CLS-COLL-001"],
                "uncertainty": False, "policy_exception": None}
    if agent == "fraud":
        return {"siu_referral_recommended": False, "fraud_indicators": [], "reasoning": "ok",
                "uncertainty": False, "recommendation": "NO_SIU_INDICATORS"}
    return {"recommendation": "COVERAGE_SUPPORTED", "summary": "model summary", "coverage_reasoning": "ok",
            "fraud_reasoning": "ok", "cited_clause_ids": ["CLS-COLL-001"], "uncertainty": False,
            "human_review_required": True}


class FakeOpenAI:
    """Start with .start(); point OPENAI_BASE_URL at .base_url; .stop() at the end."""

    def __init__(self, delay_s: float = 0.0, fail_agents: set[str] | None = None):
        self.incident_dates = instructor_incident_dates()
        self.delay_s = delay_s
        self.fail_agents = set(fail_agents or ())
        self.calls: list[dict] = []
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"        # keep-alive, like the real API

            def log_message(self, *args):
                pass

            def do_POST(self):
                started = time.perf_counter()
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
                agent = _agent(set(schema.get("properties", {})))
                prompt = "\n".join(_texts(body.get("input")))
                claim_ids = sorted(set(CLAIM_ID.findall(prompt)))
                if fake.delay_s:
                    time.sleep(fake.delay_s)
                with fake._lock:
                    response_id = f"resp_fake_{next(fake._ids):05d}"
                    fake.calls.append({"response_id": response_id, "agent": agent,
                                       "claim_ids": claim_ids,
                                       "connection": self.client_address[1],
                                       "started": started, "finished": time.perf_counter()})
                if agent in fake.fail_agents:
                    self._send(400, {"error": {"message": "simulated invalid request", "type":
                                               "invalid_request_error", "param": None, "code": None}})
                    return
                self._send(200, {
                    "id": response_id, "object": "response", "created_at": int(time.time()),
                    "status": "completed", "model": "gpt-4o-mini-2024-07-18", "parallel_tool_calls": True,
                    "tool_choice": "auto", "tools": [],
                    "output": [{"type": "message", "id": f"msg_{response_id}", "status": "completed",
                                "role": "assistant",
                                "content": [{"type": "output_text", "annotations": [],
                                             "text": json.dumps(_output(agent, claim_ids,
                                                                                fake.incident_dates, prompt))}]}],
                    "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
                              "input_tokens_details": {"cached_tokens": 0},
                              "output_tokens_details": {"reasoning_tokens": 0}}})

            def _send(self, code, payload):
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.base_url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def start(self) -> "FakeOpenAI":
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def response_claims(self) -> dict[str, list[str]]:
        with self._lock:
            return {c["response_id"]: c["claim_ids"] for c in self.calls}

    def connections(self) -> int:
        with self._lock:
            return len({c["connection"] for c in self.calls})
