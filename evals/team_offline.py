"""Deterministic coordination suite for the integrated multi-specialist studio.

These cases verify routing, parallelism, governance binding, bounded rework, recovery,
and author sovereignty. They do not measure language-model writing quality.
"""
from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from paperrule.domain.models import PaperProfile, RuleRecord, RuleScope
from paperrule.governance.service import Governance
from paperrule.ingestion.pipeline import ingest_text
from paperrule.persistence.store import MemoryStore
from paperrule.studio.demo import load_demo
from paperrule.studio.models import DocumentInput, StudioError, TeamDecision, TeamRequest, now
from paperrule.studio.providers import DemoExperts
from paperrule.studio.runtime import TeamService
from paperrule.studio.storage import StudioStore


class ReturnOnce(DemoExperts):
    count = 0

    def verify(self, context):
        verdict = super().verify(context)
        self.count += 1
        if self.count == 1:
            verdict["next_action"] = "revise"
            verdict["checks"][0]["status"] = "unresolved"
            verdict["instructions"] = ["请重新检查第一段是否说清研究对象。"]
        return verdict


class AlwaysReturn(DemoExperts):
    def verify(self, context):
        verdict = super().verify(context)
        verdict["next_action"] = "revise"
        verdict["checks"][0]["status"] = "unresolved"
        verdict["instructions"] = ["需要重新修改。"]
        return verdict


class AskAuthorWriter(DemoExperts):
    def write(self, context):
        draft = super().write(context)
        draft["author_questions"] = ["请作者补充具体对照实验条件后再确认结论措辞。"]
        return draft


class FlakyWriter(DemoExperts):
    failed = False

    def complete(self, stage, context):
        if stage == "write" and not self.failed:
            self.failed = True
            raise StudioError("fixture_transient_error")
        return super().complete(stage, context)


class PartialParallelReviewer(DemoExperts):
    failed = False

    def complete(self, stage, context):
        if stage == "review" and not self.failed:
            self.failed = True
            raise StudioError("fixture_review_error")
        return super().complete(stage, context)


def run_case(name: str, folder: Path) -> dict:
    mem = MemoryStore(folder / "memory")
    mem.initialize()
    gov = Governance(mem)
    studio = StudioStore(folder / "studio.sqlite3")
    sample = load_demo(mem, gov, studio)
    req = TeamRequest(**sample["request"])
    provider_cls = {
        "return_once": ReturnOnce,
        "round_limit": AlwaysReturn,
        "ask_author": AskAuthorWriter,
        "resume_after_error": FlakyWriter,
        "parallel_partial_recovery": PartialParallelReviewer,
    }.get(name, DemoExperts)
    provider = provider_cls()
    service = TeamService(mem, studio, lambda _: provider)

    if name == "review_only":
        req.task = "review"
    elif name == "polish":
        req.task = "polish"
    elif name == "no_references":
        req.reference_ids = []
    elif name == "clean_manuscript":
        req.document_id = studio.add_document(
            DocumentInput(title="无预设问题", text="本文考虑主视角和辅助视角分别编码的设置。")
        ).id
    elif name == "approved_memory_rule":
        mem.save_paper(PaperProfile(paper_id="custom-paper", title="Custom Synthetic Paper"))
        fb = ingest_text(
            "Avoid saying trivial proof without derivation.",
            mem,
            reviewer_id="advisor",
            paper_id="custom-paper",
        )
        prop = gov.propose(
            RuleRecord(
                id="no-trivial-proof",
                short_title="Avoid ungrounded triviality claims",
                statement="Explain derivation steps rather than claiming trivial proof.",
                scope=RuleScope(levels=["paper"], paper_ids=["custom-paper"]),
                source_feedback_ids=[fb[0].id],
                check_method="deterministic",
                pattern="avoid: trivial proof",
            ),
            feedback_ids=[fb[0].id],
        )
        gov.approve(prop.proposal_id, prop.proposal_hash, actor="offline-eval")
        custom_doc = studio.add_document(
            DocumentInput(title="Custom Draft", text="We claim a trivial proof suffices here.")
        )
        req = TeamRequest(
            goal="检查并替换缺少依据的简化宣称。",
            document_id=custom_doc.id,
            paper_id="custom-paper",
            section="Introduction",
            task="revise",
            provider="demo",
        )

    result = service.run(service.create(req).id)
    if name in {"resume_after_error", "parallel_partial_recovery"}:
        assert result.status == "failed"
        if name == "parallel_partial_recovery":
            assert result.evidence is not None
        result = service.run(result.id)
        assert sum(c["stage"] == "route" for c in result.calls) == 1
        if name == "parallel_partial_recovery":
            assert sum(c["stage"] == "evidence" for c in result.calls) == 1
    elif name == "author_feedback":
        previous = result.id
        result = service.decide(previous, TeamDecision(action="revise", feedback="保留第二段，只改第一段。"))
        assert result.request.parent_id == previous and "保留第二段" in result.request.goal
        result = service.run(result.id)
    elif name == "accept_and_undo":
        service.decide(result.id, TeamDecision(action="accept"))
        result = service.decide(result.id, TeamDecision(action="undo"))
        assert studio.document(req.document_id).text == result.manuscript["text"]
        assert studio.document(req.document_id).version == 3

    expected = {
        "review_only": "review_complete",
        "clean_manuscript": "review_complete",
        "round_limit": "needs_author",
        "ask_author": "needs_author",
        "accept_and_undo": "undone",
    }.get(name, "awaiting_author")
    assert result.status == expected, (name, result.status, result.error)
    if name == "return_once":
        assert len(result.rounds) == 2
    if name == "round_limit":
        assert len(result.rounds) == req.max_rounds
    if name == "polish":
        assert all(c["role"] != "evidence" for c in result.calls)
    if name == "approved_memory_rule":
        assert any("no-trivial-proof" in i["rule_ids"] for i in (result.review or {}).get("issues", []))

    return {
        "case": name,
        "passed": True,
        "status": result.status,
        "expert_calls": len(result.calls),
        "roles": sorted({c["role"] for c in result.calls}),
        "rounds": len(result.rounds),
        "model_calls": 0,
        "issues": len((result.review or {}).get("issues", [])) + len((result.evidence or {}).get("issues", [])),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    cases = [
        "revision",
        "review_only",
        "polish",
        "no_references",
        "clean_manuscript",
        "return_once",
        "round_limit",
        "ask_author",
        "resume_after_error",
        "parallel_partial_recovery",
        "author_feedback",
        "accept_and_undo",
        "approved_memory_rule",
    ]
    with tempfile.TemporaryDirectory() as temp:
        results = [run_case(name, Path(temp) / name) for name in cases]
    report = {
        "generated_at": now(),
        "scope": "deterministic coordination tests, not LLM-quality evaluation",
        "passed": len(results),
        "total": len(cases),
        "real_model_called": False,
        "cases": results,
    }
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
