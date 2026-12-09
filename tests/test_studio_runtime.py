"""Runtime orchestration tests for routing, context isolation, bounded rework, and author decisions."""

import pytest

from paperrule.governance.service import Governance
from paperrule.persistence.store import MemoryStore
from paperrule.studio.context import (
    editorial_checks,
    packet,
    render_draft,
    selected_issues,
    validate_issues,
)
from paperrule.studio.demo import DEMO_TEXT, load_demo
from paperrule.studio.models import DocumentInput, Draft, StudioError, TeamDecision, TeamRequest
from paperrule.studio.providers import DemoExperts
from paperrule.studio.runtime import TeamService
from paperrule.studio.storage import StudioStore


@pytest.fixture
def prepared(tmp_path):
    mem = MemoryStore(tmp_path / "memory")
    mem.initialize()
    gov = Governance(mem)
    studio = StudioStore(tmp_path / "studio.sqlite3")
    sample = load_demo(mem, gov, studio)
    return TeamService(mem, studio), TeamRequest(**sample["request"])


@pytest.fixture
def completed_run(prepared):
    service, request = prepared
    return service, service.run(service.create(request).id)


def test_standard_orchestration_merges_duplicate_issue_and_preserves_original(completed_run):
    service, state = completed_run
    assert state.status == "awaiting_author"
    assert state.route["use_evidence"] is True
    assert state.retrieved
    assert len(state.calls) == 6
    assert any(c["parallel"] for c in state.calls if c["stage"] in {"review", "evidence"})
    assert len(state.rounds) == 1
    assert any(d["action"] == "dismiss" for d in state.plan["decisions"])
    assert len(state.rounds[0]["draft"]["patches"]) == 3
    assert service.studio_store.document(state.request.document_id).text == DEMO_TEXT


def test_review_only_skips_writer_and_verifier(prepared):
    service, req = prepared
    req.task = "review"
    state = service.run(service.create(req).id)
    assert state.status == "review_complete"
    assert state.rounds == []
    assert all(c["role"] not in {"writer", "verifier"} for c in state.calls)
    assert any(e["role"] == "writer" and e["status"] == "skipped" for e in state.events)


def test_polish_skips_evidence_specialist(prepared):
    service, req = prepared
    req.task = "polish"
    state = service.run(service.create(req).id)
    assert state.status == "awaiting_author"
    assert all(c["role"] != "evidence" for c in state.calls)
    assert any(e["role"] == "evidence" and e["status"] == "skipped" for e in state.events)


def test_clean_manuscript_completes_without_edits(prepared):
    service, req = prepared
    clean_doc = service.studio_store.add_document(
        DocumentInput(title="Clean", text="本文研究双视角分别编码，分析受限速率下的率失真感知折中。")
    )
    req.document_id = clean_doc.id
    state = service.run(service.create(req).id)
    assert state.status == "review_complete"
    assert state.rounds == []


def test_verifier_packet_excludes_writer_rationale_and_reviewer_chat(completed_run):
    _, state = completed_run
    verify_packet = packet(state, "verify")
    assert set(verify_packet) == {"goal", "task", "section", "original", "candidate", "issues", "rules", "evidence"}
    writer_rationale = state.rounds[0]["draft"]["patches"][0]["rationale"]
    assert writer_rationale not in str(verify_packet)
    assert "author_feedback" not in verify_packet
    assert "revision_feedback" not in verify_packet


def test_rework_demo_runs_two_rounds_and_fixes_open_issue(prepared):
    service, req = prepared
    req.goal = "【返工流程演示】" + req.goal
    state = service.run(service.create(req).id)
    assert state.status == "awaiting_author"
    assert len(state.rounds) == 2
    assert len(state.calls) == 8
    assert state.rounds[0]["verdict"]["next_action"] == "revise"
    assert "在所有情况下均优于" in state.rounds[0]["text"]
    assert "在所有情况下均优于" not in state.rounds[1]["text"]


def test_round_limit_halts_safely_at_needs_author(prepared):
    service, req = prepared

    class AlwaysUnresolved(DemoExperts):
        def verify(self, c):
            verdict = super().verify(c)
            verdict["next_action"] = "revise"
            verdict["checks"][0]["status"] = "unresolved"
            verdict["instructions"] = ["仍未处理首句问题。"]
            return verdict

    service.factory = lambda _: AlwaysUnresolved()
    state = service.run(service.create(req).id)
    assert state.status == "needs_author"
    assert len(state.rounds) == req.max_rounds
    assert service.studio_store.document(req.document_id).text == DEMO_TEXT


def test_premature_accept_downgraded_on_editorial_alert_or_author_question(prepared):
    service, req = prepared

    class NumberChangingWriter(DemoExperts):
        def write(self, c):
            draft = super().write(c)
            draft["patches"][0]["after"] += " 使用 9 个编码器。"
            return draft

    service.factory = lambda _: NumberChangingWriter()
    state = service.run(service.create(req).id)
    assert state.status == "needs_author"
    assert state.rounds[0]["verdict"]["next_action"] == "revise"
    assert any("数值发生变化" in alert for alert in state.rounds[0]["verdict"]["factual_alerts"])


def test_author_questions_pause_for_author_input(prepared):
    service, req = prepared

    class QuestionWriter(DemoExperts):
        def write(self, c):
            draft = super().write(c)
            draft["author_questions"] = ["是否已补充对比实验参数？"]
            return draft

    service.factory = lambda _: QuestionWriter()
    state = service.run(service.create(req).id)
    assert state.status == "needs_author"
    assert state.rounds[0]["verdict"]["next_action"] == "ask_author"


def test_parallel_partial_failure_retains_completed_sibling_on_retry(prepared):
    service, req = prepared

    class PartialFailure(DemoExperts):
        failed = False

        def complete(self, stage, c):
            if stage == "review" and not self.failed:
                self.failed = True
                raise StudioError("transient_review_error")
            return super().complete(stage, c)

    provider = PartialFailure()
    service.factory = lambda _: provider
    failed_state = service.run(service.create(req).id)
    assert failed_state.status == "failed"
    assert failed_state.evidence is not None
    resumed = service.run(failed_state.id)
    assert resumed.status == "awaiting_author"
    assert sum(c["stage"] == "evidence" for c in resumed.calls) == 1


def test_restart_resumes_saved_draft_at_verifier(completed_run):
    service, state = completed_run
    state.status = "running"
    state.rounds[-1]["verdict"] = None
    state.calls = state.calls[:-1]
    service.studio_store.save_run(state)

    restarted = TeamService(service.memory_store, service.studio_store)
    assert restarted.studio_store.get_run(state.id).status == "interrupted"
    done = restarted.run(state.id)
    assert done.status == "awaiting_author"
    assert sum(c["stage"] == "write" for c in done.calls) == 1


def test_accept_undo_discard_and_revise_preserve_version_lineage(completed_run):
    service, state = completed_run
    accepted = service.decide(state.id, TeamDecision(action="accept"))
    assert accepted.status == "accepted"
    assert service.studio_store.document(state.request.document_id).version == 2
    assert service.studio_store.document(state.request.document_id).text == state.rounds[0]["text"]
    assert service.decide(state.id, TeamDecision(action="accept")).status == "accepted"

    undone = service.decide(state.id, TeamDecision(action="undo"))
    assert undone.status == "undone"
    assert service.studio_store.document(state.request.document_id).version == 3
    assert service.studio_store.document(state.request.document_id).text == DEMO_TEXT

    # Test optimistic lock protects newer author edits.
    service2, state2 = service, service.run(service.create(state.request).id)
    doc = service2.studio_store.document(state2.request.document_id)
    service2.studio_store.update_document(doc.id, doc.sha256, doc.text + "\n新增结尾。")
    with pytest.raises(StudioError, match="document_has_newer_edits"):
        service2.decide(state2.id, TeamDecision(action="accept"))

    # Test free-text revise creates linked follow-up run.
    state3 = service.run(service.create(state.request).id)
    followup = service.decide(state3.id, TeamDecision(action="revise", feedback="仅优化第一段动机。"))
    assert followup.request.parent_id == state3.id
    assert "仅优化第一段动机" in followup.request.goal
    assert service.studio_store.get_run(state3.id).status == "superseded"


def test_validation_guards_and_editorial_checks(completed_run):
    _, state = completed_run
    bad_issue = {**state.review["issues"][0], "quote": "不存在的片段"}
    with pytest.raises(StudioError, match="expert_quote_not_found"):
        validate_issues([bad_issue], state, "reviewer")

    bad_rule = {**state.review["issues"][0], "rule_ids": ["nonexistent-rule"]}
    with pytest.raises(StudioError, match="expert_unknown_source"):
        validate_issues([bad_rule], state, "reviewer")

    draft = Draft(**state.rounds[0]["draft"])
    draft.patches.append(draft.patches[0])
    with pytest.raises(StudioError, match="writer_ambiguous_patch"):
        render_draft(DEMO_TEXT, draft, {i["id"] for i in selected_issues(state)})

    assert len(editorial_checks("$R(D,P)$ 2", "$R(D)$ 2")) == 1
    assert len(editorial_checks(r"\cite{a}", r"\cite{b}")) == 1
    assert len(editorial_checks("采用 2 个编码器", "采用 3 个编码器")) == 1
