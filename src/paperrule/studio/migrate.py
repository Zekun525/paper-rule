"""Idempotent, backup-first migration from standalone v0.3 agent SQLite databases."""
from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from paperrule.domain.models import RuleRecord, RuleScope
from paperrule.governance.service import Governance, GovernanceError
from paperrule.persistence.store import MemoryStore

from .models import Document, StudioError, TeamState


def migrate_agent_sqlite(
    source_db: Path,
    memory_store: MemoryStore,
    studio_store,
    *,
    backup_dir: Path | None = None,
) -> dict:
    """Import documents, team_runs, and rule proposals from a legacy standalone SQLite store.

    - Always writes a timestamped backup copy before modifying destination stores.
    - Existing destination records with matching IDs are never overwritten; conflicting
      IDs are skipped and counted explicitly.
    - Legacy standalone rules become pending ChangeProposals via Governance.propose(),
      never silently active rules.
    """
    source = Path(source_db).expanduser().resolve()
    if not source.is_file():
        raise StudioError("migration_source_not_found", f"Source SQLite file not found: {source}")

    backups = Path(backup_dir).expanduser().resolve() if backup_dir else (
        memory_store.root / "cache" / "migrations"
    )
    backups.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backup_path = backups / f"{source.stem}-{stamp}{source.suffix}"
    shutil.copy2(source, backup_path)
    for sidecar in ("-wal", "-shm"):
        side_src = Path(str(source) + sidecar)
        if side_src.is_file():
            shutil.copy2(side_src, Path(str(backup_path) + sidecar))

    src = sqlite3.connect(source)
    src.row_factory = sqlite3.Row
    try:
        meta = src.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
        if not meta or meta[0] != "1":
            raise StudioError("unsupported_migration_schema")
        doc_rows = src.execute("SELECT id, payload FROM documents").fetchall()
        ver_rows = src.execute("SELECT document_id, version, payload FROM document_versions").fetchall()
        run_rows = src.execute("SELECT id, payload FROM team_runs").fetchall() if _has_table(src, "team_runs") else []
        rule_rows = src.execute("SELECT id, payload FROM rules").fetchall() if _has_table(src, "rules") else []
    finally:
        src.close()

    summary = {
        "backup_path": str(backup_path),
        "documents": {"imported": 0, "skipped": 0, "conflicts": 0},
        "document_versions": {"imported": 0, "skipped": 0, "conflicts": 0},
        "team_runs": {"imported": 0, "skipped": 0, "conflicts": 0},
        "rule_proposals_created": 0,
        "rules_skipped": 0,
        "conflict_ids": [],
    }

    with studio_store.connection(True) as db:
        for row in doc_rows:
            doc = Document.model_validate_json(row["payload"])
            existing = db.execute("SELECT payload FROM documents WHERE id=?", (doc.id,)).fetchone()
            if existing is None:
                db.execute("INSERT INTO documents VALUES(?,?)", (doc.id, doc.model_dump_json()))
                summary["documents"]["imported"] += 1
            else:
                cur = Document.model_validate_json(existing[0])
                if cur.sha256 == doc.sha256 and cur.version == doc.version:
                    summary["documents"]["skipped"] += 1
                else:
                    summary["documents"]["conflicts"] += 1
                    summary["conflict_ids"].append(doc.id)

        for row in ver_rows:
            ver_doc = Document.model_validate_json(row["payload"])
            existing = db.execute(
                "SELECT payload FROM document_versions WHERE document_id=? AND version=?",
                (ver_doc.id, ver_doc.version),
            ).fetchone()
            if existing is None:
                db.execute(
                    "INSERT INTO document_versions VALUES(?,?,?)",
                    (ver_doc.id, ver_doc.version, ver_doc.model_dump_json()),
                )
                summary["document_versions"]["imported"] += 1
            else:
                cur = Document.model_validate_json(existing[0])
                if cur.sha256 == ver_doc.sha256:
                    summary["document_versions"]["skipped"] += 1
                else:
                    summary["document_versions"]["conflicts"] += 1
                    summary["conflict_ids"].append(f"{ver_doc.id}:v{ver_doc.version}")

        for row in run_rows:
            raw = json.loads(row["payload"])
            # Remove v0.3 HTTP bridge flag so integrated strict TeamRequest accepts migrated rows.
            if isinstance(raw.get("request"), dict):
                raw["request"].pop("use_legacy_rules", None)
            run_state = TeamState.model_validate(raw)
            existing = db.execute("SELECT payload FROM team_runs WHERE id=?", (run_state.id,)).fetchone()
            if existing is None:
                db.execute("INSERT INTO team_runs VALUES(?,?)", (run_state.id, run_state.model_dump_json()))
                summary["team_runs"]["imported"] += 1
            else:
                cur_raw = json.loads(existing[0])
                if cur_raw.get("created_at") == run_state.created_at and len(cur_raw.get("calls", [])) == len(run_state.calls):
                    summary["team_runs"]["skipped"] += 1
                else:
                    summary["team_runs"]["conflicts"] += 1
                    summary["conflict_ids"].append(run_state.id)

    gov = Governance(memory_store)
    closed_statuses = {"approved", "applied", "rejected", "deferred", "synced", "sync_pending", "sync_conflict"}
    open_proposals = [p for p in memory_store.proposals() if p.status.value not in closed_statuses]
    for row in rule_rows:
        raw = json.loads(row["payload"])
        rule_id = raw["id"]
        title = raw["title"]
        statement = raw["statement"]
        avoid = raw.get("avoid", "").strip()
        pattern = f"avoid: {avoid}" if avoid else ""
        existing_rule = memory_store.rule(rule_id)
        if existing_rule and existing_rule.short_title == title and existing_rule.statement == statement:
            summary["rules_skipped"] += 1
            continue
        already_proposed = any(
            p.after.id == rule_id and p.after.short_title == title and p.after.statement == statement
            for p in open_proposals
        )
        if already_proposed:
            summary["rules_skipped"] += 1
            continue
        paper_ids = list(raw.get("paper_ids") or [])
        sections = list(raw.get("sections") or [])
        tasks = list(raw.get("tasks") or [])
        levels = ["section_task"] if (sections or tasks) else ["paper"] if paper_ids else ["global"]
        record = RuleRecord(
            id=rule_id,
            short_title=title,
            statement=statement,
            rationale=f"迁移自旧版独立 SQLite 规则库（原来源：{raw.get('source', 'legacy-agent')}）。",
            scope=RuleScope(
                levels=levels,
                paper_ids=paper_ids,
                sections=sections,
                task_types=tasks,
            ),
            severity=raw.get("severity", "warn"),
            check_method="deterministic" if avoid else "semantic",
            pattern=pattern,
        )
        operation = "amend" if existing_rule else "create"
        try:
            proposal = gov.propose(record, operation=operation)
            open_proposals.append(proposal)
            summary["rule_proposals_created"] += 1
        except (GovernanceError, ValueError):
            summary["rules_skipped"] += 1

    return summary


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None
