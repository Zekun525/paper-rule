"""Role-scoped context allocation and structural handoff checks.

`packet` is the sole context allocation entry point: specialists see only what their role
requires, and the verifier never receives the writer's rationale or reviewer chat logs.
"""
from __future__ import annotations

import re
from typing import Any

from paperrule.retrieval.bm25 import search

from .models import Draft, StudioError, TeamState, text_hash


def numbered(text: str) -> list[dict[str, Any]]:
    return [{"line": index, "text": line} for index, line in enumerate(text.splitlines(), 1)]


def all_issues(state: TeamState) -> list[dict[str, Any]]:
    return (state.review or {}).get("issues", []) + (state.evidence or {}).get("issues", [])


def selected_issues(state: TeamState) -> list[dict[str, Any]]:
    ids = {
        decision["issue_id"]
        for decision in (state.plan or {}).get("decisions", [])
        if decision["action"] == "address"
    }
    return [issue for issue in all_issues(state) if issue["id"] in ids]


def evidence_pool(state: TeamState) -> list[dict[str, Any]]:
    """Combine run-local references with archived `research_fact` items from MemoryStore."""
    pool = list(state.references)
    for item in state.attached_feedback:
        if item.get("classification") == "research_fact":
            quote = item.get("quote", "")
            pool.append({
                "id": f"fact-{item['id']}",
                "title": f"研究事实记录（{item.get('reviewer_id', 'author')}）",
                "text": quote,
                "sha256": text_hash(quote),
                "kind": "research_fact",
            })
    return pool


def retrieve(state: TeamState) -> list[dict[str, Any]]:
    docs = evidence_pool(state)
    query = (state.route or {}).get("evidence_query", "")
    hits = search(docs, query, top_k=5)
    return [{k: v for k, v in hit.items() if k != "sha256"} for hit in hits]


def packet(state: TeamState, stage: str) -> dict[str, Any]:
    """Build the minimal, role-isolated input payload for a specialist turn."""
    base = {
        "goal": state.request.goal,
        "task": state.request.task,
        "section": state.request.section,
    }
    manuscript = numbered(state.manuscript["text"])
    if stage == "route":
        return {
            **base,
            "manuscript": manuscript,
            "available_materials": [
                {"id": ref["id"], "title": ref["title"], "kind": ref.get("kind", "reference")}
                for ref in evidence_pool(state)
            ],
        }
    if stage == "review":
        ref_feedback = [
            {"id": ref["id"], "title": ref["title"], "text": ref["text"][:6000]}
            for ref in state.references
            if ref.get("kind") == "feedback"
        ]
        archived_feedback = [
            {
                "id": item["id"],
                "reviewer_id": item.get("reviewer_id", ""),
                "classification": item.get("classification", ""),
                "text": item["quote"][:4000],
            }
            for item in state.attached_feedback
            if item.get("classification") != "research_fact"
        ]
        return {
            **base,
            "original": manuscript,
            "rules": state.rules,
            "focus": (state.route or {}).get("focus", []),
            "author_feedback": [*ref_feedback, *archived_feedback],
        }
    if stage == "evidence":
        return {
            **base,
            "original": manuscript,
            "evidence": state.retrieved,
        }
    if stage == "plan":
        return {
            **base,
            "issues": all_issues(state),
            "missing_evidence": (state.evidence or {}).get("missing_evidence", []),
        }
    if stage == "write":
        previous = state.rounds[-1].get("verdict") if state.rounds else None
        return {
            **base,
            "original": manuscript,
            "rules": state.rules,
            "issues": selected_issues(state),
            "editor_instructions": (state.plan or {}).get("instructions", []),
            "evidence": state.retrieved,
            "revision_feedback": previous,
        }
    if stage == "verify":
        # Deliberately omit writer rationale, reviewer chat, and private model reasoning.
        return {
            **base,
            "original": manuscript,
            "candidate": numbered(state.rounds[-1]["text"]),
            "issues": selected_issues(state),
            "rules": state.rules,
            "evidence": state.retrieved,
        }
    raise ValueError(f"Unknown specialist stage: {stage}")


def validate_issues(issues: list[dict[str, Any]], state: TeamState, expert: str) -> list[dict[str, Any]]:
    lines = state.manuscript["text"].splitlines()
    evidence_ids = {hit["evidence_id"] for hit in state.retrieved}
    rule_ids = {rule["id"] for rule in state.rules}
    result = []
    for index, item in enumerate(issues, 1):
        if not 1 <= item["line"] <= len(lines) or item["quote"] not in lines[item["line"] - 1]:
            raise StudioError("expert_quote_not_found")
        if not set(item["rule_ids"]) <= rule_ids or not set(item["evidence_ids"]) <= evidence_ids:
            raise StudioError("expert_unknown_source")
        if expert == "reviewer" and item["evidence_ids"]:
            raise StudioError("reviewer_did_not_read_evidence")
        result.append({**item, "id": f"{expert}-{index}", "expert": expert})
    return result


def render_draft(original: str, draft: Draft, issue_ids: set[str]) -> str:
    orig_lines = original.splitlines()
    lines = list(orig_lines)
    touched: set[int] = set()
    for edit in draft.patches:
        if not 1 <= edit.line <= len(orig_lines) or orig_lines[edit.line - 1] != edit.before:
            raise StudioError("writer_original_changed")
        if edit.line in touched or not set(edit.issue_ids) <= issue_ids:
            raise StudioError("writer_ambiguous_patch")
        touched.add(edit.line)
        lines[edit.line - 1] = edit.after
    result = "\n".join(lines)
    return result + ("\n" if original.endswith("\n") else "")


def editorial_checks(original: str, revised: str) -> list[str]:
    """Deterministic checks alerting authors when math, citations, or numbers change."""
    findings = []
    patterns = [
        (
            r"\$\$[\s\S]*?\$\$|(?<!\\)\$[^$\n]+\$|\\\[[\s\S]*?\\\]|\\\([\s\S]*?\\\)",
            "公式发生变化，请作者确认。",
        ),
        (
            r"\\(?:cite\w*|ref|eqref|label)\*?(?:\[[^\]]*\])?\{[^}]*\}",
            "引用键或交叉引用发生变化，请作者确认。",
        ),
    ]
    for pattern, note in patterns:
        if re.findall(pattern, original) != re.findall(pattern, revised):
            findings.append(note)
    if re.findall(r"(?<!\w)\d+(?:\.\d+)?", original) != re.findall(r"(?<!\w)\d+(?:\.\d+)?", revised):
        findings.append("数值发生变化，请作者核对数据含义。")
    return findings
