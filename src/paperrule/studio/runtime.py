"""Editor -> parallel review/evidence -> edit plan -> writer <-> verifier -> author.

Models make routing, triage, revision, and verification decisions within strict Python-enforced
context packets, round bounds, and immutable document version transitions.
"""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed

from paperrule.persistence.store import MemoryStore
from paperrule.sync.git import GitSync, SyncError

from .context import (
    all_issues,
    editorial_checks,
    evidence_pool,
    packet,
    render_draft,
    retrieve,
    selected_issues,
    validate_issues,
)
from .models import Draft, StudioError, TeamDecision, TeamRequest, TeamState, now
from .providers import STAGES, DemoExperts, ExpertProvider, ResponsesExperts
from .rules import load_attached_feedback, select_rules
from .storage import StudioStore, uid


class TeamService:
    def __init__(
        self,
        memory_store: MemoryStore,
        studio_store: StudioStore,
        factory: Callable[[str], ExpertProvider] | None = None,
    ):
        self.memory_store = memory_store
        self.studio_store = studio_store
        self.factory = factory or (
            lambda mode: DemoExperts() if mode == "demo" else ResponsesExperts()
        )
        self._locks: dict[str, threading.Lock] = {}
        self._state_lock = threading.RLock()
        for row in self.studio_store.recent_runs():
            if row["status"] == "running":
                state = self.studio_store.get_run(row["id"])
                state.status = "interrupted"
                self.studio_store.save_run(state)

    def create(self, request: TeamRequest) -> TeamState:
        if request.provider == "responses" and not request.consent_to_remote:
            raise StudioError("remote_consent_required")
        doc = self.studio_store.document(request.document_id)
        if doc.kind != "manuscript":
            raise StudioError("primary_document_must_be_manuscript")
        refs = [self.studio_store.document(ref_id) for ref_id in dict.fromkeys(request.reference_ids)]
        if any(ref.id == doc.id for ref in refs):
            raise StudioError("manuscript_is_not_reference")

        memory_commit: str | None = None
        if (self.memory_store.root / ".git").exists():
            try:
                memory_commit = GitSync(self.memory_store.root).head() or None
            except SyncError:
                memory_commit = None

        selection = select_rules(
            self.memory_store,
            request.paper_id,
            request.section,
            request.task,
            memory_commit=memory_commit,
            strict=True,
        )
        editorial_fb, fact_fb = load_attached_feedback(self.memory_store, request.feedback_ids)
        state = TeamState(
            id=uid("team"),
            request=request,
            manuscript=doc.model_dump(),
            rules=selection["rules"],
            rule_selection={
                "paper_id": selection["paper_id"],
                "section": selection["section"],
                "task": selection["task"],
                "profile_registered": selection["profile_registered"],
                "excluded_rules": selection["excluded_rules"],
                "approved_relations": selection["approved_relations"],
                "budget": selection["budget"],
                "memory_commit": selection["memory_commit"],
            },
            attached_feedback=[*editorial_fb, *fact_fb],
            references=[ref.model_dump() for ref in refs],
        )
        self.studio_store.save_run(state)
        return state

    def event(self, state: TeamState, role: str, stage: str, status: str, summary: str) -> None:
        with self._state_lock:
            state.events.append({
                "seq": len(state.events) + 1,
                "role": role,
                "stage": stage,
                "status": status,
                "summary": summary,
                "at": now(),
            })
            self.studio_store.save_run(state)

    def invoke(
        self,
        state: TeamState,
        stage: str,
        *,
        parallel: bool = False,
        parallel_group: str | None = None,
    ) -> dict:
        context = packet(state, stage)
        size = len(json.dumps(context, ensure_ascii=False))
        if size > 100_000:
            raise StudioError("expert_context_too_large")
        role, _ = STAGES[stage]
        self.event(state, role, stage, "working", "正在处理本阶段的材料。")
        started = time.monotonic()
        metric = {
            "role": role,
            "stage": stage,
            "mode": state.request.provider,
            "parallel": parallel,
            "parallel_group": parallel_group,
            "input_chars": size,
            "context_fields": list(context),
            "status": "failed",
        }
        try:
            result = self.factory(state.request.provider).complete(stage, context)
            value = result.value.model_dump(mode="json")
            metric.update(
                model=result.model,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                status="completed",
            )
            return value
        finally:
            metric["elapsed_ms"] = round((time.monotonic() - started) * 1000, 1)
            with self._state_lock:
                state.calls.append(metric)
                self.studio_store.save_run(state)

    def run(self, run_id: str) -> TeamState:
        with self._state_lock:
            lock = self._locks.setdefault(run_id, threading.Lock())
        if not lock.acquire(blocking=False):
            raise StudioError("team_is_running")
        try:
            state = self.studio_store.get_run(run_id)
            if state.status not in {"ready", "failed", "interrupted"}:
                raise StudioError("team_not_executable")
            state.status, state.error = "running", None
            self.studio_store.save_run(state)
            try:
                return self._pipeline(state)
            except Exception as exc:  # noqa: BLE001 - persist any unexpected pipeline failure cleanly
                state.status = "failed"
                state.error = exc.code if isinstance(exc, StudioError) else "expert_execution_failed"
                self.event(state, "editor", "error", "failed", state.error)
                return state
        finally:
            lock.release()

    def _pipeline(self, state: TeamState) -> TeamState:
        if state.route is None:
            state.route = self.invoke(state, "route")
            if not evidence_pool(state):
                state.route["use_evidence"] = False
            self.event(state, "editor", "route", "done", state.route["reason"])

        if state.route["use_evidence"] and not state.retrieved:
            state.retrieved = retrieve(state)

        stages = ["review"] if state.review is None else []
        if state.route["use_evidence"] and state.evidence is None:
            stages.append("evidence")

        parallel_run = len(stages) > 1
        failures: list[Exception] = []
        if stages:
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs = {
                    pool.submit(
                        self.invoke,
                        state,
                        name,
                        parallel=parallel_run,
                        parallel_group="review_evidence" if parallel_run else None,
                    ): name
                    for name in stages
                }
                for future in as_completed(jobs):
                    stage = jobs[future]
                    expert = "reviewer" if stage == "review" else "evidence"
                    try:
                        result = future.result()
                        result["issues"] = validate_issues(result["issues"], state, expert)
                        with self._state_lock:
                            setattr(state, stage, result)
                        self.event(state, expert, stage, "done", result["summary"])
                    except Exception as exc:  # noqa: BLE001 - isolate parallel branch failure
                        failures.append(exc)
                        self.event(state, expert, stage, "failed", "本阶段未完成，可从已保存的结果继续。")
        if failures:
            raise failures[0]

        if not state.route["use_evidence"] and state.evidence is None:
            state.evidence = {
                "summary": "本任务不需要额外文献核查。",
                "issues": [],
                "missing_evidence": [],
            }
            self.event(state, "evidence", "evidence", "skipped", state.evidence["summary"])

        if state.plan is None:
            plan = self.invoke(state, "plan")
            ids = [issue["id"] for issue in all_issues(state)]
            decided = [decision["issue_id"] for decision in plan["decisions"]]
            if len(decided) != len(set(decided)) or set(decided) != set(ids):
                raise StudioError("editor_must_resolve_every_issue")
            state.plan = plan
            self.event(state, "editor", "plan", "done", plan["summary"])

        if state.request.task == "review" or not selected_issues(state):
            state.status = "review_complete"
            self.event(state, "writer", "write", "skipped", "本任务仅保留审稿意见，未进入改写阶段。")
            self.event(state, "verifier", "verify", "skipped", "未生成候选稿，无需复核。")
            self.event(state, "editor", "finish", "done", "审稿意见已整理，原稿未修改。")
            return state

        # Bounded writer <-> verifier loop; saved unverified drafts resume at verification.
        while True:
            saved_verdict = state.rounds[-1].get("verdict") if state.rounds else None
            if saved_verdict and saved_verdict["next_action"] in {"accept", "ask_author"}:
                state.status = (
                    "awaiting_author" if saved_verdict["next_action"] == "accept" else "needs_author"
                )
                break
            pending_verdict = bool(state.rounds and state.rounds[-1]["verdict"] is None)
            if not pending_verdict:
                if len(state.rounds) >= state.request.max_rounds:
                    state.status = "needs_author"
                    break
                draft = Draft.model_validate(self.invoke(state, "write"))
                text = render_draft(
                    state.manuscript["text"],
                    draft,
                    {issue["id"] for issue in selected_issues(state)},
                )
                state.rounds.append({
                    "number": len(state.rounds) + 1,
                    "draft": draft.model_dump(),
                    "text": text,
                    "verdict": None,
                    "editorial_notes": editorial_checks(state.manuscript["text"], text),
                })
                self.event(state, "writer", "write", "done", draft.summary)
            current = state.rounds[-1]
            verdict = self.invoke(state, "verify")
            selected = {issue["id"] for issue in selected_issues(state)}
            checked = [check["issue_id"] for check in verdict["checks"]]
            if set(checked) != selected or len(checked) != len(set(checked)):
                raise StudioError("verifier_must_check_every_issue")
            verdict["factual_alerts"].extend(current["editorial_notes"])
            if verdict["next_action"] == "accept" and (
                verdict["factual_alerts"]
                or any(check["status"] != "resolved" for check in verdict["checks"])
            ):
                verdict["next_action"] = "revise"
                verdict["instructions"].append("解决未闭合意见及编辑检查提示后再次提交。")
            if current["draft"]["author_questions"]:
                verdict["next_action"] = "ask_author"
            current["verdict"] = verdict
            self.event(state, "verifier", "verify", "done", verdict["summary"])
            if verdict["next_action"] == "accept":
                state.status = "awaiting_author"
                break
            if verdict["next_action"] == "ask_author":
                state.status = "needs_author"
                break
            self.event(
                state,
                "verifier",
                "return",
                "returned",
                "本轮退回写作专家：" + "；".join(verdict["instructions"]),
            )
        self.event(
            state,
            "editor",
            "finish",
            "done",
            "候选稿已完成，等待作者采用。"
            if state.status == "awaiting_author"
            else "保留当前候选稿，请作者补充说明。",
        )
        return state

    def decide(self, run_id: str, decision: TeamDecision) -> TeamState:
        if decision.action != "revise":
            return self.studio_store.apply_decision(run_id, decision.action)
        with self._state_lock:
            state = self.studio_store.get_run(run_id)
            if state.status not in {"awaiting_author", "needs_author", "review_complete"}:
                raise StudioError("team_not_ready_for_feedback")
            goal = state.request.goal[:1800] + "\n作者补充要求：" + decision.feedback
            request = TeamRequest.model_validate({
                **state.request.model_dump(),
                "goal": goal,
                "parent_id": run_id,
            })
            new_state = self.create(request)
            state.status = "superseded"
            self.studio_store.save_run(state)
            return new_state
