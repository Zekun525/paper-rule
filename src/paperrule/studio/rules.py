"""Single-authority adapter connecting the multi-specialist studio to MemoryStore & Governance."""
from __future__ import annotations

from paperrule.domain.models import (
    PaperProfile,
    RuleRecord,
    RuleScope,
    RuleStatus,
)
from paperrule.governance.service import Governance, GovernanceError
from paperrule.persistence.store import MemoryStore
from paperrule.retrieval.context import build_context
from paperrule.sync.git import SyncError

from .models import StudioError, StudioRuleProposalInput


def select_rules(
    store: MemoryStore,
    paper_id: str,
    section: str = "",
    task: str = "",
    *,
    memory_commit: str | None = None,
    strict: bool = True,
) -> dict:
    """Resolve active, scope-matched rules directly from MemoryStore using build_context."""
    with store.locked(wait=5):
        stored_profile = next((p for p in store.papers() if p.paper_id == paper_id), None)
        all_rules = store.rules()
    profile = stored_profile or PaperProfile(paper_id=paper_id)
    bundle = build_context(all_rules, profile, section, task)
    if strict and not bundle["complete"]:
        raise StudioError(
            "rule_context_incomplete_or_conflicting",
            "规则上下文存在未解决冲突、关系问题、范围歧义或超出预算的必选规则，请先在「规则记忆」处理。",
        )
    selected = []
    for entry in bundle["rules"]:
        raw = entry["rule"]
        feedback_ids = list(raw.get("source_feedback_ids") or [])
        scope = raw.get("scope") or {}
        selected.append({
            "id": raw["id"],
            "title": raw["short_title"],
            "statement": raw["statement"],
            "version": raw["version"],
            "severity": raw.get("severity", "warn"),
            "blocking": bool(raw.get("blocking", False)),
            "pattern": raw.get("pattern", ""),
            "rationale": raw.get("rationale", ""),
            "source_feedback_ids": feedback_ids,
            "source": ", ".join(feedback_ids) if feedback_ids else "approved-memory",
            "why_loaded": entry.get("why_loaded", ""),
            "scope": {
                "levels": list(scope.get("levels") or []),
                "paper_ids": list(scope.get("paper_ids") or []),
                "sections": list(scope.get("sections") or []),
                "task_types": list(scope.get("task_types") or []),
            },
        })
    return {
        "paper_id": paper_id,
        "section": section,
        "task": task,
        "profile_registered": stored_profile is not None,
        "complete": bundle["complete"],
        "rules": selected,
        "excluded_rules": bundle["excluded_rules"],
        "approved_relations": bundle["approved_relations"],
        "scope_issues": bundle["scope_issues"],
        "unresolved_conflicts": bundle["unresolved_conflicts"],
        "relation_issues": bundle["relation_issues"],
        "mandatory_omitted": bundle["mandatory_omitted"],
        "budget": bundle["budget"],
        "memory_commit": memory_commit,
    }


def load_attached_feedback(store: MemoryStore, feedback_ids: list[str]) -> tuple[list[dict], list[dict]]:
    """Split archived feedback items into reviewer notes and research-fact evidence entries."""
    unique_ids = list(dict.fromkeys(feedback_ids))
    if not unique_ids:
        return [], []
    with store.locked(wait=5):
        by_id = {item.id: item for item in store.feedback()}
    editorial: list[dict] = []
    fact_notes: list[dict] = []
    for fid in unique_ids:
        item = by_id.get(fid)
        if item is None:
            raise StudioError("feedback_not_found", f"Feedback item {fid!r} was not found")
        classification = next(
            (entry["classification"] for entry in reversed(item.corrections) if entry.get("classification")),
            item.classification.value,
        )
        record = {
            "id": item.id,
            "source_id": item.source_id,
            "source_kind": item.source_kind.value,
            "reviewer_id": item.reviewer_id,
            "reviewer_role": item.reviewer_role,
            "paper_id": item.paper_id,
            "location": item.location.model_dump(mode="json"),
            "quote": item.quote,
            "classification": classification,
        }
        if classification == "research_fact":
            fact_notes.append(record)
        else:
            editorial.append(record)
    return editorial, fact_notes


def propose_rule_from_studio(
    store: MemoryStore,
    gov: Governance,
    body: StudioRuleProposalInput,
) -> dict:
    """Create an unapproved ChangeProposal from the Studio; active rules change only on approval."""
    with store.locked(wait=5):
        existing = store.rule(body.id)
    if body.operation == "deactivate" and existing is None:
        raise StudioError("rule_not_found", f"Rule {body.id!r} does not exist")
    levels = (
        ["section_task"] if (body.sections or body.task_types)
        else ["paper"] if body.paper_ids
        else ["global"]
    )
    merged_feedback = list(dict.fromkeys([
        *(existing.source_feedback_ids if existing else []),
        *body.feedback_ids,
    ]))
    is_deterministic = (
        body.pattern.strip().casefold().startswith("avoid:")
        or body.statement.strip().casefold().startswith("avoid:")
    )
    record = RuleRecord(
        id=body.id,
        version=existing.version if existing else 1,
        status=existing.status if existing else RuleStatus.PROPOSED,
        short_title=body.title,
        statement=body.statement,
        rationale=body.rationale,
        scope=RuleScope(
            levels=levels,
            paper_ids=body.paper_ids,
            sections=body.sections,
            task_types=body.task_types,
        ),
        severity=body.severity,
        check_method="deterministic" if is_deterministic else "semantic",
        source_feedback_ids=merged_feedback,
        relations=list(existing.relations) if existing else [],
        pattern=body.pattern,
    )
    try:
        proposal = gov.propose(record, operation=body.operation, feedback_ids=merged_feedback)
    except (GovernanceError, ValueError, SyncError) as exc:
        raise StudioError("rule_proposal_rejected", str(exc)) from exc
    return {
        "proposal": proposal.model_dump(mode="json"),
        "diff": gov.diff(proposal),
    }
