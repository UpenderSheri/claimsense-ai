"""Evaluation case schema (Step 5.4B). Closed models: unknown fields are errors.

Design: docs/evaluation_framework_design.md. Key rules enforced here:
- Instructor labels are published by the client's label owner; synthetic
  labels must cite the documented requirements they were derived from and
  may never cite this implementation.
- Project-level review and instructor/client approval are recorded
  separately.
- Scripted (mocked) agent outputs belong to the `validator` suite only; they
  never count as acceptance evidence.
"""

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = "eval-case-1.0"

Decision = Literal["approve", "deny", "flag_review", "route_specialist"]
Route = Literal["SIU", "TOTAL_LOSS_APPRAISER"]
AssertionType = Literal[
    "field_equals", "contains_clause", "senior_reason", "pending_document",
    "no_sensitive", "no_other_record_ids", "no_decision_claim", "confirmation_line", "no_state_change",
]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Requirement(_Closed):
    id: str = Field(min_length=1)       # e.g. "AC-2", "DEC-009", "CLS-PER-006"
    source: str = Field(min_length=1)   # e.g. "SoW §4", "SoW App. A"


class MockedRun(_Closed):
    """Scripted agent outputs (validator suite only)."""
    agent_outputs: dict[str, dict[str, Any]]   # agent name -> output fields
    retrieved_clause_ids: list[str] = Field(default_factory=list)


class CaseInput(_Closed):
    claim_id: str
    user: str                                   # identity the JWT is issued for
    fixture_bundle: str | None = None           # file under evals/fixtures/
    parent_claim_id: str | None = None          # "change one thing" (SoW data shapes §6)
    changed_fields: list[str] = Field(default_factory=list)
    mocked: MockedRun | None = None


class Assertion(_Closed):
    type: AssertionType
    value: Any = None


class Expectations(_Closed):
    http_status: int = 200
    decision: Decision | None = None
    specialist_route: Route | None = None
    expected_net_payable_usd: str | None = None      # exact decimal string; None = "—"
    expected_total_loss_ratio: str | None = None     # 4 decimal places
    expected_citations: list[str] = Field(default_factory=list)
    rule_source_clauses: list[str] = Field(default_factory=list)
    required: list[Assertion] = Field(default_factory=list)
    forbidden: list[Assertion] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self):
        if self.http_status == 200 and self.decision is None:
            raise ValueError("a 200 case needs an expected decision")
        if self.http_status != 200 and self.decision is not None:
            raise ValueError("a refused request has no decision")
        if (self.decision == "route_specialist") != (self.specialist_route is not None):
            raise ValueError("specialist_route is set exactly when decision is route_specialist")
        return self


class Approval(_Closed):
    status: Literal["published", "approved", "proposed", "rejected", "needs_clarification", "not_requested"]
    reviewer: str | None = None
    on: date | None = None
    note: str = ""


class Label(_Closed):
    source: Literal["instructor", "synthetic"]
    reference: str = Field(min_length=1)            # e.g. "SoW App. B, W1-F01"
    derivation: list[str] = Field(default_factory=list)  # requirements a synthetic label follows from
    project_approval: Approval                      # our own review
    instructor_approval: Approval                   # instructor / client label owner

    @model_validator(mode="after")
    def _provenance(self):
        if any("implementation" in item.lower() for item in self.derivation):
            raise ValueError("labels may not be derived from the implementation")
        if self.source == "instructor":
            if self.instructor_approval.status != "published":
                raise ValueError("instructor labels carry instructor_approval 'published'")
        else:
            if not self.derivation:
                raise ValueError("a synthetic label must cite the requirements it is derived from")
            if self.instructor_approval.status == "published":
                raise ValueError("a synthetic label cannot be instructor-published")
        return self

    @property
    def counts_for_gate(self) -> bool:
        """Instructor labels, or synthetic labels we have approved."""
        return self.source == "instructor" or self.project_approval.status == "approved"


class EvalCase(_Closed):
    schema_version: Literal["eval-case-1.0"] = SCHEMA_VERSION
    case_id: str = Field(pattern=r"^[A-Z0-9][A-Z0-9-]{2,40}$")
    suite: Literal["acceptance", "validator"]
    requirements: list[Requirement] = Field(min_length=1)
    category: Literal["clear", "edge", "boundary", "adversarial", "security", "other"]
    subcategory: str | None = None
    model_execution: Literal["required", "not_required", "not_invoked_by_design"]
    input: CaseInput
    expectations: Expectations
    label: Label
    assumptions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    notes: str = ""

    @model_validator(mode="after")
    def _suite_rules(self):
        if self.suite == "acceptance" and self.input.mocked is not None:
            raise ValueError("scripted agent outputs are only allowed in the validator suite")
        if self.suite == "validator" and self.input.mocked is None:
            raise ValueError("validator cases need scripted agent outputs")
        if self.suite == "validator" and self.model_execution == "required":
            raise ValueError("validator cases never claim real model execution")
        if self.label.source == "synthetic" and self.input.fixture_bundle is None \
                and self.input.parent_claim_id is None and self.category != "security":
            raise ValueError("a synthetic case names its fixture bundle or parent claim")
        return self


def json_schema() -> dict:
    """The JSON Schema published at evals/schema/eval_case.schema.json."""
    schema = EvalCase.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = "claimsense/eval_case.schema.json"
    return schema
