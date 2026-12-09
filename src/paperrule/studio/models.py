"""Typed handoff contracts and state schemas for PaperRule's multi-specialist studio."""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


def now() -> str:
    return datetime.now(UTC).isoformat()


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class StudioError(Exception):
    """Domain error with a stable machine-readable code for HTTP and UI mapping."""

    def __init__(self, code: str, message: str | None = None):
        self.code = code
        super().__init__(message or code)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")]
Role = Literal["editor", "reviewer", "evidence", "writer", "verifier"]


class DocumentInput(StrictModel):
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=60_000)
    kind: Literal["manuscript", "reference", "feedback"] = "manuscript"


class Document(DocumentInput):
    id: Identifier
    sha256: str
    version: int = Field(ge=1)
    created_at: str


class DocumentUpdate(StrictModel):
    expected_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    text: str = Field(min_length=1, max_length=60_000)


class DocumentUploadInput(StrictModel):
    filename: str = Field(min_length=1, max_length=240)
    content_base64: str = Field(min_length=1, max_length=14_000_000)
    title: str = Field(default="", max_length=200)
    kind: Literal["manuscript", "reference", "feedback"] = "manuscript"


class DemoInput(StrictModel):
    scenario: Literal["standard", "rework"] = "standard"


class ContextPreviewInput(StrictModel):
    paper_id: str = Field(default="demo-paper", min_length=1, max_length=100)
    section: str = Field(default="Introduction", max_length=100)
    task: str = Field(default="revise", max_length=100)


class StudioRuleProposalInput(StrictModel):
    id: Identifier
    title: str = Field(min_length=1, max_length=160)
    statement: str = Field(min_length=1, max_length=4000)
    rationale: str = Field(default="", max_length=4000)
    paper_ids: list[Identifier] = Field(default_factory=list, max_length=20)
    sections: list[str] = Field(default_factory=list, max_length=20)
    task_types: list[str] = Field(default_factory=list, max_length=20)
    severity: Literal["warn", "must", "info", "error"] = "warn"
    pattern: str = Field(default="", max_length=200)
    operation: Literal["create", "amend", "deactivate"] = "create"
    feedback_ids: list[str] = Field(default_factory=list, max_length=20)


class TeamRequest(StrictModel):
    goal: str = Field(min_length=1, max_length=4000)
    document_id: Identifier
    reference_ids: list[Identifier] = Field(default_factory=list, max_length=12)
    feedback_ids: list[str] = Field(default_factory=list, max_length=20)
    paper_id: str = Field(default="demo-paper", max_length=100)
    section: str = Field(default="Introduction", max_length=100)
    task: Literal["revise", "review", "polish"] = "revise"
    provider: Literal["demo", "responses"] = "demo"
    consent_to_remote: bool = False
    max_rounds: int = Field(default=2, ge=1, le=3)
    parent_id: str | None = None


class Route(StrictModel):
    objective: str
    use_evidence: bool
    evidence_query: str
    reason: str
    focus: list[str] = Field(max_length=5)


class Issue(StrictModel):
    id: str
    expert: Literal["reviewer", "evidence"]
    kind: Literal["motivation", "logic", "claim", "citation", "terminology", "language"]
    priority: Literal["major", "minor"]
    line: int = Field(ge=1)
    quote: str = Field(min_length=1, max_length=4000)
    title: str = Field(min_length=1, max_length=180)
    explanation: str = Field(min_length=1, max_length=2000)
    suggestion: str = Field(min_length=1, max_length=2000)
    rule_ids: list[str]
    evidence_ids: list[str]


class Review(StrictModel):
    summary: str
    issues: list[Issue] = Field(max_length=12)


class EvidenceReview(StrictModel):
    summary: str
    issues: list[Issue] = Field(max_length=8)
    missing_evidence: list[str] = Field(max_length=8)


class Disposition(StrictModel):
    issue_id: str
    action: Literal["address", "defer", "dismiss"]
    reason: str


class EditPlan(StrictModel):
    summary: str
    decisions: list[Disposition] = Field(max_length=20)
    instructions: list[str] = Field(max_length=10)


class Patch(StrictModel):
    line: int = Field(ge=1)
    before: str = Field(min_length=1, max_length=8000)
    after: str = Field(max_length=8000)
    issue_ids: list[str] = Field(min_length=1, max_length=20)
    rationale: str = Field(max_length=1500)


class Draft(StrictModel):
    summary: str
    patches: list[Patch] = Field(max_length=20)
    author_questions: list[str] = Field(max_length=8)


class Closure(StrictModel):
    issue_id: str
    status: Literal["resolved", "unresolved", "needs_author"]
    reason: str


class Verdict(StrictModel):
    summary: str
    checks: list[Closure] = Field(max_length=20)
    factual_alerts: list[str] = Field(max_length=8)
    next_action: Literal["accept", "revise", "ask_author"]
    instructions: list[str] = Field(max_length=8)


class TeamDecision(StrictModel):
    action: Literal["accept", "discard", "revise", "undo"]
    feedback: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def required_feedback(self):
        if self.action == "revise" and not self.feedback.strip():
            raise ValueError("请写下希望怎样修改。")
        return self


class TeamState(StrictModel):
    id: str
    request: TeamRequest
    status: str = "ready"
    manuscript: dict[str, Any]
    rules: list[dict[str, Any]]
    rule_selection: dict[str, Any] = Field(default_factory=dict)
    attached_feedback: list[dict[str, Any]] = Field(default_factory=list)
    references: list[dict[str, Any]] = Field(default_factory=list)
    route: dict[str, Any] | None = None
    review: dict[str, Any] | None = None
    evidence: dict[str, Any] | None = None
    retrieved: list[dict[str, Any]] = Field(default_factory=list)
    plan: dict[str, Any] | None = None
    rounds: list[dict[str, Any]] = Field(default_factory=list)
    events: list[dict[str, Any]] = Field(default_factory=list)
    calls: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None
    accepted_version: int | None = None
    created_at: str = Field(default_factory=now)

    def public(self) -> dict[str, Any]:
        """Serialize run state for API consumers without exposing internal manuscript hashes."""
        out = self.model_dump(mode="json")
        out["manuscript"].pop("sha256", None)
        out["references"] = [
            {"id": r["id"], "title": r["title"], "kind": r.get("kind", "reference")}
            for r in self.references
        ]
        out["offline_demo"] = self.request.provider == "demo"
        out["metrics"] = {
            "expert_calls": len(self.calls),
            "model_calls": sum(c.get("mode") == "responses" for c in self.calls),
            "input_tokens": sum(c.get("input_tokens") or 0 for c in self.calls),
            "output_tokens": sum(c.get("output_tokens") or 0 for c in self.calls),
            "input_chars": sum(c.get("input_chars") or 0 for c in self.calls),
            "rounds": len(self.rounds),
            "total_elapsed_ms": round(sum(c.get("elapsed_ms") or 0.0 for c in self.calls), 1),
        }
        return out
