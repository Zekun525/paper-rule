"""FastAPI routes for the integrated multi-specialist studio."""
from __future__ import annotations

import base64
import binascii
import inspect
import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import JSONResponse, Response

from paperrule.governance.service import Governance
from paperrule.persistence.store import MemoryStore
from paperrule.retrieval.bm25 import search as bm25_search
from paperrule.sync.git import GitSync, SyncError

from .context import packet
from .demo import load_demo
from .models import (
    ContextPreviewInput,
    DemoInput,
    DocumentInput,
    DocumentUpdate,
    DocumentUploadInput,
    StudioError,
    StudioRuleProposalInput,
    TeamDecision,
    TeamRequest,
)
from .prompts import PROMPTS
from .providers import ExpertProvider, studio_provider_status
from .rules import propose_rule_from_studio, select_rules
from .runtime import TeamService
from .storage import StudioStore


def _eval_summary_payload() -> dict[str, Any]:
    roots = [Path(__file__).resolve().parents[3], Path.cwd()]
    offline = None
    cases = []
    for root in roots:
        offline_path = root / "evals" / "reports" / "team-offline.json"
        cases_path = root / "evals" / "data" / "writing_cases.json"
        if offline is None and offline_path.is_file():
            offline = json.loads(offline_path.read_text(encoding="utf-8"))
        if not cases and cases_path.is_file():
            cases = json.loads(cases_path.read_text(encoding="utf-8"))
    return {
        "offline_coordination": offline,
        "development_cases": [
            {
                "id": c["id"],
                "task": c["task"],
                "section": c["section"],
                "goal": c["goal"],
                "rubric": c["rubric"],
            }
            for c in cases
        ],
        "live_evaluation": {
            "status": "not_run",
            "note": "未在本仓库自动运行付费远程模型对照；配置环境变量后可运行 evals/team_live.py --confirm-remote。",
        },
    }


def register_studio(
    app: FastAPI,
    memory_store: MemoryStore,
    gov: Governance,
    studio_store: StudioStore,
    *,
    factory: Callable[[str], ExpertProvider] | None = None,
    legacy_web_available: Callable[[], bool] | None = None,
) -> TeamService:
    team = TeamService(memory_store, studio_store, factory=factory)
    app.state.studio_store = studio_store
    app.state.team = team
    capacity = threading.BoundedSemaphore(2)

    @app.exception_handler(StudioError)
    async def studio_error_handler(request: Request, exc: StudioError):
        status = 404 if exc.code.endswith("_not_found") else 409
        return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=status)

    @app.get("/api/studio/config")
    def studio_config():
        return {
            **studio_provider_status(),
            "mode": "local-single-owner",
            "legacy_workbench_available": bool(legacy_web_available and legacy_web_available()),
        }

    @app.post("/api/studio/context-preview")
    def studio_context_preview(body: ContextPreviewInput):
        commit = None
        if (memory_store.root / ".git").exists():
            try:
                commit = GitSync(memory_store.root).head() or None
            except SyncError:
                commit = None
        return select_rules(
            memory_store,
            body.paper_id,
            body.section,
            body.task,
            memory_commit=commit,
            strict=False,
        )

    @app.get("/api/studio/eval-summary")
    def studio_eval_summary():
        return _eval_summary_payload()

    @app.get("/api/documents")
    def list_documents():
        return [doc.model_dump(exclude={"text"}) for doc in studio_store.documents()]

    @app.post("/api/documents", status_code=201)
    def add_document(body: DocumentInput):
        return studio_store.add_document(body)

    @app.post("/api/documents/upload", status_code=201)
    def upload_document(body: DocumentUploadInput):
        try:
            raw = base64.b64decode(body.content_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise StudioError("invalid_base64_upload", "文件编码无效，请重试。") from exc
        doc, warnings = studio_store.import_document_bytes(
            body.filename,
            raw,
            kind=body.kind,
            title=body.title,
        )
        return {"document": doc, "warnings": warnings}

    @app.get("/api/documents/{document_id}")
    def get_document(document_id: str):
        return studio_store.document(document_id)

    @app.get("/api/documents/{document_id}/versions")
    def get_document_versions(document_id: str):
        return studio_store.document_versions(document_id)

    @app.put("/api/documents/{document_id}")
    def update_document(document_id: str, body: DocumentUpdate):
        return studio_store.update_document(document_id, body.expected_sha256, body.text)

    @app.get("/api/documents/{document_id}/export")
    def export_document(document_id: str):
        doc = studio_store.document(document_id)
        return Response(
            doc.text,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{doc.id}-v{doc.version}.txt"'},
        )

    @app.post("/api/team/demo")
    def demo(body: DemoInput | None = None):
        scenario = body.scenario if body else "standard"
        return load_demo(memory_store, gov, studio_store, scenario=scenario)

    @app.get("/api/team/runs")
    def recent_runs():
        return studio_store.recent_runs()

    @app.post("/api/team/runs", status_code=201)
    def create_run(body: TeamRequest):
        return team.create(body).public()

    @app.get("/api/team/runs/{run_id}")
    def get_run(run_id: str):
        return studio_store.get_run(run_id).public()

    def work(run_id: str) -> None:
        try:
            team.run(run_id)
        finally:
            capacity.release()

    @app.post("/api/team/runs/{run_id}/execute", status_code=202)
    def execute_run(run_id: str, tasks: BackgroundTasks):
        if studio_store.get_run(run_id).status not in {"ready", "failed", "interrupted"}:
            raise StudioError("team_not_executable")
        if not capacity.acquire(blocking=False):
            raise StudioError("worker_capacity_reached")
        tasks.add_task(work, run_id)
        return {"accepted": True}

    @app.post("/api/team/runs/{run_id}/decision")
    def decide_run(run_id: str, body: TeamDecision):
        return team.decide(run_id, body).public()

    @app.get("/api/team/runs/{run_id}/export")
    def export_run(run_id: str):
        state = studio_store.get_run(run_id)
        text = state.rounds[-1]["text"] if state.rounds else state.manuscript["text"]
        return Response(
            text,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="paperrule-{run_id}.tex"'},
        )

    @app.post("/api/team/memory", status_code=201)
    def propose_memory_rule(body: StudioRuleProposalInput):
        return propose_rule_from_studio(memory_store, gov, body)

    @app.get("/api/team/implementation")
    def implementation_excerpts():
        return [
            {
                "title": "条件路由、并行审查与有界返工",
                "path": "src/paperrule/studio/runtime.py · TeamService._pipeline",
                "code": inspect.getsource(TeamService._pipeline),
            },
            {
                "title": "角色上下文隔离分配",
                "path": "src/paperrule/studio/context.py · packet",
                "code": inspect.getsource(packet),
            },
            {
                "title": "权威规则作用域筛选",
                "path": "src/paperrule/studio/rules.py · select_rules",
                "code": inspect.getsource(select_rules),
            },
            {
                "title": "中英文本地 BM25 词面检索",
                "path": "src/paperrule/retrieval/bm25.py · search",
                "code": inspect.getsource(bm25_search),
            },
            {
                "title": "独立复核契约（不读取写作辩护）",
                "path": "src/paperrule/studio/prompts.py · PROMPTS['verify']",
                "code": PROMPTS["verify"],
            },
        ]

    @app.get("/api/team/roles")
    def roles():
        status = studio_provider_status()
        default = status["default_model"] or "offline-fixture"
        overrides = status["role_models"]
        descriptions = {
            "editor": "确定分工、整理取舍",
            "reviewer": "只提意见，不改稿",
            "evidence": "按需核对本地材料",
            "writer": "依据选定意见改稿",
            "verifier": "独立复核，必要时退回",
        }
        return {
            role: {
                "duty": duty,
                "model": overrides.get(role, default),
            }
            for role, duty in descriptions.items()
        }

    return team
