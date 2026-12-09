"""End-to-end integration tests unifying MemoryStore governance, Studio runtime, security, and CLI."""

import base64
import json
import sys
from io import BytesIO
from zipfile import ZipFile

from owner_client import TestClient

from paperrule.api.app import create_app
from paperrule.cli.compat import main as compat_main
from paperrule.cli.main import app as cli
from paperrule.domain.models import RuleRecord
from paperrule.governance.service import Governance
from paperrule.persistence.store import MemoryStore


def _minimal_docx(paragraph: str) -> bytes:
    buf = BytesIO()
    with ZipFile(buf, "w") as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/></Types>',
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{paragraph}</w:t></w:r></w:p></w:body></w:document>",
        )
    return buf.getvalue()


def test_authoritative_rule_lifecycle_flows_into_studio_and_isolates_papers(tmp_path):
    mem_dir = tmp_path / "private-memory"
    client = TestClient(create_app(mem_dir))

    # Register two separate papers.
    assert client.post("/api/papers", json={"paper_id": "paper-a", "title": "Paper A"}).status_code == 200
    assert client.post("/api/papers", json={"paper_id": "paper-b", "title": "Paper B"}).status_code == 200

    # Import supervisor feedback into MemoryStore.
    src = client.post("/api/sources", json={
        "filename": "advisor.txt",
        "content_base64": base64.b64encode(b"Avoid saying trivial proof in arguments.").decode(),
        "reviewer_id": "advisor",
        "reviewer_role": "advisor",
        "paper_id": "paper-a",
    })
    assert src.status_code == 200
    fb_id = src.json()["feedback"][0]["id"]

    # Create unapproved rule proposal via Studio endpoint: must NOT be active yet.
    prop_res = client.post("/api/team/memory", json={
        "id": "no-trivial-proof",
        "title": "Avoid trivial proof claim",
        "statement": "Explain intermediate derivation rather than claiming trivial proof.",
        "paper_ids": ["paper-a"],
        "sections": ["Introduction"],
        "pattern": "avoid: trivial proof",
        "feedback_ids": [fb_id],
    })
    assert prop_res.status_code == 201
    proposal = prop_res.json()["proposal"]
    assert client.get("/api/rules").json() == []

    # Approve using exact hash.
    approved = client.post(
        f"/api/proposals/{proposal['proposal_id']}/approve",
        json={"proposal_hash": proposal["proposal_hash"]},
    )
    assert approved.status_code == 200

    # Scope verification: loaded for paper-a Introduction, excluded for paper-b.
    ctx_a = client.post("/api/studio/context-preview", json={
        "paper_id": "paper-a", "section": "Introduction", "task": "revise",
    }).json()
    assert [r["id"] for r in ctx_a["rules"]] == ["no-trivial-proof"]
    ctx_b = client.post("/api/studio/context-preview", json={
        "paper_id": "paper-b", "section": "Introduction", "task": "revise",
    }).json()
    assert ctx_b["rules"] == []

    # Attach another archived feedback item + run Studio against synthetic manuscript.
    fact_src = client.post("/api/sources", json={
        "filename": "fact.txt",
        "content_base64": base64.b64encode(b"Measured overhead constraint applies to both views.").decode(),
        "reviewer_id": "coauthor",
        "paper_id": "paper-a",
    }).json()
    fact_fb_id = fact_src["feedback"][0]["id"]
    client.post(f"/api/feedback/{fact_fb_id}/corrections", json={
        "expected_sha256": fact_src["feedback"][0]["sha256"],
        "classification": "research_fact",
        "reason": "Confirmed benchmark assumption",
    })

    doc = client.post("/api/documents", json={
        "title": "Paper A Intro",
        "text": "We claim a trivial proof works for our baseline.",
        "kind": "manuscript",
    }).json()
    run = client.post("/api/team/runs", json={
        "goal": "Check paper A intro",
        "document_id": doc["id"],
        "feedback_ids": [fb_id, fact_fb_id],
        "paper_id": "paper-a",
        "section": "Introduction",
        "task": "revise",
        "provider": "demo",
    })
    assert run.status_code == 201
    rid = run.json()["id"]
    assert client.post(f"/api/team/runs/{rid}/execute").status_code == 202
    done = client.get(f"/api/team/runs/{rid}").json()
    assert done["status"] == "awaiting_author"
    assert any("no-trivial-proof" in issue["rule_ids"] for issue in done["review"]["issues"])
    assert len(done["attached_feedback"]) == 2

    # Propose deactivation and approve: rule stops loading in subsequent runs.
    deact = client.post("/api/team/memory", json={
        "id": "no-trivial-proof",
        "title": "Avoid trivial proof claim",
        "statement": "Explain intermediate derivation rather than claiming trivial proof.",
        "paper_ids": ["paper-a"],
        "sections": ["Introduction"],
        "operation": "deactivate",
    }).json()["proposal"]
    client.post(f"/api/proposals/{deact['proposal_id']}/approve", json={"proposal_hash": deact["proposal_hash"]})
    ctx_after = client.post("/api/studio/context-preview", json={
        "paper_id": "paper-a", "section": "Introduction", "task": "revise",
    }).json()
    assert ctx_after["rules"] == []


def test_conflicting_rules_block_studio_run_creation_fail_closed(tmp_path):
    store = MemoryStore(tmp_path / "conflict-mem")
    store.initialize()
    gov = Governance(store)
    p2 = gov.propose(RuleRecord(id="rule-y", short_title="Rule Y", statement="Use passive voice."))
    gov.approve(p2.proposal_id, p2.proposal_hash)
    p1 = gov.propose(RuleRecord(
        id="rule-x", short_title="Rule X", statement="Use active voice.",
        relations=[{"type": "conflicts_with", "target_id": "rule-y", "status": "approved"}],
    ))
    gov.approve(p1.proposal_id, p1.proposal_hash)

    client = TestClient(create_app(store.root))
    doc = client.post("/api/documents", json={"title": "Draft", "text": "Hello world."}).json()
    resp = client.post("/api/team/runs", json={
        "goal": "Revise intro",
        "document_id": doc["id"],
        "paper_id": "any",
        "section": "Introduction",
    })
    assert resp.status_code == 409
    assert resp.json()["error"] == "rule_context_incomplete_or_conflicting"


def test_unified_routes_document_upload_and_implementation_endpoint(tmp_path):
    client = TestClient(create_app(tmp_path / "web-mem"))
    home = client.get("/")
    assert home.status_code == 200
    assert "/studio-static/studio.js" in home.text
    assert client.get("/showcase").status_code == 200
    assert client.get("/studio-static/studio.js").status_code == 200
    cfg = client.get("/api/studio/config").json()
    assert cfg["api_protocol"] == "responses_json_schema"
    assert client.get("/api/studio/eval-summary").status_code == 200

    # Upload a synthetic DOCX manuscript and check version history.
    docx_bytes = _minimal_docx("First synthetic paragraph for upload verification.")
    uploaded = client.post("/api/documents/upload", json={
        "filename": "chapter.docx",
        "content_base64": base64.b64encode(docx_bytes).decode(),
        "kind": "manuscript",
    })
    assert uploaded.status_code == 201
    doc_id = uploaded.json()["document"]["id"]
    versions = client.get(f"/api/documents/{doc_id}/versions").json()
    assert len(versions) == 1 and "First synthetic paragraph" in versions[0]["text"]

    impl = client.get("/api/team/implementation").json()
    assert any("TeamService._pipeline" in entry["path"] for entry in impl)
    assert any("bm25" in entry["path"] for entry in impl)


def test_cli_team_demo_and_compat_shim(tmp_path, capsys, monkeypatch):
    from typer.testing import CliRunner

    out_main = tmp_path / "main-demo"
    result = CliRunner().invoke(cli, ["team-demo", "--output", str(out_main), "--scenario", "rework"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output.strip().splitlines()[-1])
    assert data["status"] == "awaiting_author"
    assert data["rounds"] == 2
    assert data["real_model_called"] is False
    assert (out_main / "team-demo.json").is_file()

    out_compat = tmp_path / "compat-demo"
    monkeypatch.setattr(sys, "argv", ["paperrule-agent", "team-demo", "--output", str(out_compat)])
    compat_main()
    compat_out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert compat_out["status"] == "awaiting_author"
    assert (out_compat / "team-demo.json").is_file()
