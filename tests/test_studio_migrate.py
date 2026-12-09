"""Tests for backup-first, idempotent migration from legacy standalone agent SQLite databases."""

import json
import sqlite3
from pathlib import Path

from paperrule.governance.service import Governance
from paperrule.persistence.store import MemoryStore
from paperrule.studio.migrate import migrate_agent_sqlite
from paperrule.studio.models import Document, TeamRequest, TeamState
from paperrule.studio.storage import StudioStore


def _build_legacy_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO metadata VALUES ('schema_version', '1');
        CREATE TABLE documents(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE document_versions(document_id TEXT, version INTEGER, payload TEXT NOT NULL, PRIMARY KEY(document_id, version));
        CREATE TABLE rules(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE team_runs(id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        """
    )
    doc = Document(
        id="doc_legacy_1",
        title="Legacy Draft",
        text="Legacy manuscript line.",
        kind="manuscript",
        sha256="a" * 64,
        version=1,
        created_at="2026-12-01T00:00:00+00:00",
    )
    conn.execute("INSERT INTO documents VALUES(?,?)", (doc.id, doc.model_dump_json()))
    conn.execute("INSERT INTO document_versions VALUES(?,?,?)", (doc.id, 1, doc.model_dump_json()))

    # Include deprecated `use_legacy_rules` field from standalone v0.3 to verify upgrade scrubbing.
    run_payload = TeamState(
        id="team_legacy_1",
        request=TeamRequest(goal="Legacy goal", document_id=doc.id),
        manuscript=doc.model_dump(),
        rules=[],
    ).model_dump(mode="json")
    run_payload["request"]["use_legacy_rules"] = True
    conn.execute("INSERT INTO team_runs VALUES(?,?)", ("team_legacy_1", json.dumps(run_payload)))

    legacy_rule = {
        "id": "legacy-avoid-trivial",
        "title": "Avoid trivial",
        "statement": "Explain every proof step instead of writing trivial.",
        "paper_ids": ["demo-paper"],
        "sections": ["Proof"],
        "tasks": [],
        "severity": "must",
        "avoid": "trivial",
        "source": "legacy-sqlite",
        "version": 1,
        "approved_hash": "b" * 64,
    }
    conn.execute("INSERT INTO rules VALUES(?,?)", (legacy_rule["id"], json.dumps(legacy_rule)))
    conn.commit()
    conn.close()


def test_migration_creates_backup_imports_runs_and_creates_pending_rule_proposals(tmp_path):
    legacy_db = tmp_path / "agent.sqlite3"
    _build_legacy_db(legacy_db)

    mem = MemoryStore(tmp_path / "memory")
    mem.initialize()
    studio = StudioStore(mem.root / "cache" / "studio.sqlite3")

    first = migrate_agent_sqlite(legacy_db, mem, studio)
    assert Path(first["backup_path"]).is_file()
    assert first["documents"] == {"imported": 1, "skipped": 0, "conflicts": 0}
    assert first["document_versions"] == {"imported": 1, "skipped": 0, "conflicts": 0}
    assert first["team_runs"] == {"imported": 1, "skipped": 0, "conflicts": 0}
    assert first["rule_proposals_created"] == 1
    # Migrated rules NEVER become active without explicit proposal approval.
    assert mem.rules() == []
    assert len(mem.proposals()) == 1
    proposal = mem.proposals()[0]
    assert proposal.after.pattern == "avoid: trivial"

    # Second run must be completely idempotent.
    second = migrate_agent_sqlite(legacy_db, mem, studio)
    assert second["documents"] == {"imported": 0, "skipped": 1, "conflicts": 0}
    assert second["team_runs"] == {"imported": 0, "skipped": 1, "conflicts": 0}
    assert second["rule_proposals_created"] == 0
    assert second["rules_skipped"] == 1

    # Approve rule and confirm conflict handling on altered document.
    Governance(mem).approve(proposal.proposal_id, proposal.proposal_hash)
    assert mem.rule("legacy-avoid-trivial") is not None

    studio.update_document("doc_legacy_1", "a" * 64, "Locally edited newer text.")
    third = migrate_agent_sqlite(legacy_db, mem, studio)
    assert third["documents"]["conflicts"] == 1
    assert "doc_legacy_1" in third["conflict_ids"]
    assert studio.document("doc_legacy_1").text == "Locally edited newer text."
