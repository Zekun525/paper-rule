from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StrictBool, StringConstraints, TypeAdapter

from paperrule.domain.models import Record

Hash = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]


class RunInput(Record):
    expected_sha256: Hash
    allow_provider: StrictBool = False


class RuleRef(Record):
    rule_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,100}$")
    version: int = Field(ge=1, strict=True)


class Search(Record):
    action: Literal["search_rules"]
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class Inspect(Record):
    action: Literal["inspect_rule"]
    rule: RuleRef


class Candidate(Record):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    statement: Text
    scope: Literal["global", "paper"]


class Finish(Record):
    action: Literal["finish"]
    outcome: Literal["draft_rule", "reuse_rule", "one_off", "clarify"]
    evidence_quote: Text
    summary: Text
    rule: RuleRef | None = None
    draft: Candidate | None = None


Action = Annotated[Search | Inspect | Finish, Field(discriminator="action")]
ACTIONS: TypeAdapter[Action] = TypeAdapter(Action)
