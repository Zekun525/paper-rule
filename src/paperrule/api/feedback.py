from fastapi import FastAPI, HTTPException

from paperrule.agent.protocol import RunInput
from paperrule.agent.runner import history, run_agent
from paperrule.governance.service import ConflictError
from paperrule.ingestion.analysis import AnalysisInput, analyses, analyze
from paperrule.ingestion.corrections import (
    CorrectionInput,
    EvidenceNotFound,
    TranscriptionInput,
    append_correction,
    transcribe,
)
from paperrule.persistence.store import MemoryStore


def register_feedback(app: FastAPI, store: MemoryStore) -> None:
    @app.get("/api/feedback/{feedback_id}/agent-runs")
    def feedback_agent_runs(feedback_id: str):
        try:
            return history(store, feedback_id)
        except EvidenceNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/feedback/{feedback_id}/agent-runs")
    def feedback_agent_run(feedback_id: str, body: RunInput):
        if not body.allow_provider:
            raise HTTPException(400, "Explicit consent to send evidence to the AI provider is required")
        try:
            return run_agent(store, feedback_id, body.expected_sha256)
        except EvidenceNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except ConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    @app.get("/api/feedback/{feedback_id}/analyses")
    def feedback_analyses(feedback_id: str):
        try:
            return analyses(store, feedback_id)
        except EvidenceNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/feedback/{feedback_id}/analyses")
    def feedback_analysis(feedback_id: str, body: AnalysisInput):
        try:
            return analyze(store, feedback_id, body)
        except EvidenceNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except ConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/sources/{source_id}/transcriptions")
    def source_transcription(source_id: str, body: TranscriptionInput):
        try:
            return transcribe(store, source_id, body)
        except EvidenceNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except ConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/feedback/{feedback_id}/corrections")
    def feedback_correction(feedback_id: str, body: CorrectionInput):
        try:
            return append_correction(store, feedback_id, body)
        except EvidenceNotFound as exc:
            raise HTTPException(404, str(exc)) from exc
        except ConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
