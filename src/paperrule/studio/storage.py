"""SQLite storage for working manuscripts, document history, and multi-specialist runs.

Authoritative writing rules remain solely in MemoryStore/Governance. This store writes
under `<memory>/cache/` (or an explicit path) so private memory Git trees stay clean.
"""
from __future__ import annotations

import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path

from paperrule.ingestion.pipeline import _extract_docx, validate_filename

from .models import Document, DocumentInput, StudioError, TeamState, now, text_hash

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_DOC_CHARS = 60_000


def uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


class StudioStore:
    def __init__(self, path: Path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT OR IGNORE INTO metadata VALUES ('schema_version', '1');
                CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS document_versions(
                    document_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY(document_id, version)
                );
                CREATE TABLE IF NOT EXISTS team_runs(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
                """
            )
            row = db.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
            if not row or row[0] != "1":
                raise StudioError("unsupported_studio_database_schema")

    @contextmanager
    def connection(self, transaction: bool = False):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        try:
            if transaction:
                db.execute("BEGIN IMMEDIATE")
            yield db
            if transaction:
                db.execute("COMMIT")
        except BaseException:
            if transaction and db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    @staticmethod
    def _document(db: sqlite3.Connection, doc_id: str) -> Document:
        row = db.execute("SELECT payload FROM documents WHERE id=?", (doc_id,)).fetchone()
        if not row:
            raise StudioError("document_not_found", f"Document {doc_id!r} was not found")
        return Document.model_validate_json(row[0])

    @staticmethod
    def _write_document(db: sqlite3.Connection, doc: Document) -> None:
        raw = doc.model_dump_json()
        db.execute(
            "INSERT INTO documents VALUES(?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
            (doc.id, raw),
        )
        db.execute("INSERT INTO document_versions VALUES(?,?,?)", (doc.id, doc.version, raw))

    def add_document(self, value: DocumentInput) -> Document:
        text = value.text.replace("\r\n", "\n").replace("\r", "\n")
        doc = Document(
            id=uid("doc"),
            title=value.title,
            text=text,
            kind=value.kind,
            sha256=text_hash(text),
            version=1,
            created_at=now(),
        )
        with self.connection(True) as db:
            self._write_document(db, doc)
        return doc

    def import_document_bytes(
        self,
        filename: str,
        data: bytes,
        *,
        kind: str = "manuscript",
        title: str = "",
    ) -> tuple[Document, list[str]]:
        try:
            suffix = validate_filename(filename)
        except ValueError as exc:
            raise StudioError("unsupported_document_file", str(exc)) from exc
        if not data:
            raise StudioError("empty_document_file", "上传文件为空。")
        if len(data) > MAX_UPLOAD_BYTES:
            raise StudioError("document_file_too_large", "单个导入文件不能超过 10 MiB。")
        warnings: list[str] = []
        if suffix in {".txt", ".md", ".tex"}:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise StudioError("invalid_text_encoding", "请使用 UTF-8 编码的文本文件。") from exc
        elif suffix == ".docx":
            try:
                records, warnings = _extract_docx(data)
            except Exception as exc:
                raise StudioError("invalid_docx_file", str(exc)) from exc
            text = "\n".join(r["quote"] for r in records if r.get("method") == "ooxml_paragraph")
        elif suffix == ".pdf":
            if not data.startswith(b"%PDF-"):
                raise StudioError("invalid_pdf_file", "文件头与 PDF 扩展名不匹配。")
            try:
                import pymupdf
            except ImportError as exc:
                raise StudioError("pdf_parser_unavailable", "导入 PDF 需要安装 paperrule[ingest]。") from exc
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                if pdf.needs_pass:
                    raise StudioError("encrypted_pdf_unsupported", "不支持加密 PDF，请先解除密码。")
                pages = [page.get_text() for page in pdf]
                for idx, page_text in enumerate(pages, 1):
                    if not page_text.strip():
                        warnings.append(f"第 {idx} 页没有可提取文字层，请核对是否扫描件。")
                text = "\n".join(p.strip() for p in pages if p.strip())
        else:  # pragma: no cover - guarded by validate_filename
            raise StudioError("unsupported_document_file", "Unsupported document extension")
        text = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        if not text.strip():
            raise StudioError("document_empty_or_unreadable", "未能从文件提取出可用正文，请粘贴文本。")
        if len(text) > MAX_DOC_CHARS:
            raise StudioError(
                "document_too_large",
                f"提取出的正文共 {len(text)} 字符，超过单章 {MAX_DOC_CHARS} 字符上限，请拆分为单章后导入。",
            )
        doc = self.add_document(DocumentInput(title=title.strip() or filename, text=text, kind=kind))
        return doc, warnings

    def document(self, doc_id: str) -> Document:
        with self.connection() as db:
            return self._document(db, doc_id)

    def document_versions(self, doc_id: str) -> list[dict]:
        with self.connection() as db:
            self._document(db, doc_id)
            rows = db.execute(
                "SELECT version, payload FROM document_versions WHERE document_id=? ORDER BY version ASC",
                (doc_id,),
            ).fetchall()
        result = []
        for row in rows:
            doc = Document.model_validate_json(row["payload"])
            result.append({
                "id": doc.id,
                "version": doc.version,
                "title": doc.title,
                "kind": doc.kind,
                "chars": len(doc.text),
                "lines": len(doc.text.splitlines()),
                "created_at": doc.created_at,
                "text": doc.text,
            })
        return result

    def documents(self) -> list[Document]:
        with self.connection() as db:
            rows = db.execute("SELECT payload FROM documents ORDER BY rowid DESC").fetchall()
        return [Document.model_validate_json(row[0]) for row in rows]

    def update_document(self, doc_id: str, expected_sha256: str, text: str) -> Document:
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        with self.connection(True) as db:
            doc = self._document(db, doc_id)
            if doc.sha256 != expected_sha256:
                raise StudioError("stale_document", "文稿已被更新，请刷新后再编辑。")
            new_doc = Document(
                id=doc.id,
                title=doc.title,
                kind=doc.kind,
                text=normalized,
                sha256=text_hash(normalized),
                version=doc.version + 1,
                created_at=now(),
            )
            self._write_document(db, new_doc)
            return new_doc

    def save_run(self, state: TeamState) -> None:
        with self.connection(True) as db:
            db.execute(
                "INSERT INTO team_runs VALUES(?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                (state.id, state.model_dump_json()),
            )

    @staticmethod
    def _read_run(db: sqlite3.Connection, run_id: str) -> TeamState:
        row = db.execute("SELECT payload FROM team_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise StudioError("team_not_found", f"Run {run_id!r} was not found")
        return TeamState.model_validate_json(row[0])

    def get_run(self, run_id: str) -> TeamState:
        with self.connection() as db:
            return self._read_run(db, run_id)

    def recent_runs(self, limit: int = 50) -> list[dict]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT payload FROM team_runs ORDER BY rowid DESC LIMIT ?",
                (max(1, limit),),
            ).fetchall()
        states = [TeamState.model_validate_json(row[0]) for row in rows]
        return [
            {
                "id": s.id,
                "goal": s.request.goal,
                "status": s.status,
                "paper_id": s.request.paper_id,
                "section": s.request.section,
                "task": s.request.task,
                "created_at": s.created_at,
                "provider": s.request.provider,
                "rounds": len(s.rounds),
                "parent_id": s.request.parent_id,
            }
            for s in states
        ]

    def apply_decision(self, run_id: str, action: str) -> TeamState:
        with self.connection(True) as db:
            state = self._read_run(db, run_id)
            if action == "accept" and state.status == "accepted":
                return state
            if action == "undo" and state.status == "undone":
                return state
            if action in {"accept", "discard"} and state.status != "awaiting_author":
                raise StudioError("team_not_awaiting_author")
            if action in {"accept", "undo"}:
                doc = self._document(db, state.request.document_id)
                expected = state.manuscript["version"] if action == "accept" else state.accepted_version
                if doc.version != expected:
                    raise StudioError("document_has_newer_edits")
                if action == "undo" and state.status != "accepted":
                    raise StudioError("team_not_accepted")
                target_text = state.rounds[-1]["text"] if action == "accept" else state.manuscript["text"]
                updated = Document(
                    id=doc.id,
                    title=doc.title,
                    kind=doc.kind,
                    text=target_text,
                    sha256=text_hash(target_text),
                    version=doc.version + 1,
                    created_at=now(),
                )
                self._write_document(db, updated)
                if action == "accept":
                    state.accepted_version = updated.version
            state.status = {"accept": "accepted", "discard": "discarded", "undo": "undone"}[action]
            db.execute("UPDATE team_runs SET payload=? WHERE id=?", (state.model_dump_json(), state.id))
            return state
