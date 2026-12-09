import json
import os
import platform
from pathlib import Path

import typer
import uvicorn
from rich import print

from paperrule.domain.models import PaperProfile, RuleRecord, RuleScope
from paperrule.governance.service import Governance
from paperrule.ingestion.text import ingest_file, ingest_text
from paperrule.persistence.store import MemoryStore
from paperrule.retrieval.context import build_context

app = typer.Typer(no_args_is_help=True, help="Private, auditable academic writing rules")
paper_app = typer.Typer(no_args_is_help=True)
rule_app = typer.Typer(no_args_is_help=True)
proposal_app = typer.Typer(no_args_is_help=True)
regression_app = typer.Typer(no_args_is_help=True)
sync_app = typer.Typer(no_args_is_help=True)
app.add_typer(paper_app, name="paper")
app.add_typer(rule_app, name="rules")
app.add_typer(proposal_app, name="proposal")
app.add_typer(regression_app, name="regression")
app.add_typer(sync_app, name="sync")


def get_store(root: Path | None = None) -> MemoryStore:
    store = MemoryStore(root or Path(os.environ.get("PAPERRULE_MEMORY", Path.home() / ".local/share/paperrule/memory")))
    store.initialize()
    return store


@app.command()
def doctor():
    from paperrule.providers.diagnostics import provider_diagnostics

    store = get_store()
    typer.echo(json.dumps({
        "status": "ready", "python": platform.python_version(),
        "memory": str(store.root), "provider": provider_diagnostics(),
    }, ensure_ascii=False, indent=2))


@app.command()
def init(workspace: Path = typer.Option(..., "--workspace", writable=True)):  # noqa: B008
    store = get_store(workspace)
    print(f"Initialized private memory at [bold]{store.root}[/bold]")


@paper_app.command("add")
def paper_add(id: str = typer.Option(...), path: Path = typer.Option(...),  # noqa: B008
              research_type: str = typer.Option(""), venue: str = typer.Option(""),
              article_type: str = typer.Option("")):
    p = PaperProfile(paper_id=id, research_type=research_type, venue=venue,
                     article_type=article_type, project_path=str(path.resolve()))
    get_store().save_paper(p)
    print(f"Added paper profile {id}")


@app.command("ingest")
def ingest(path: Path, paper: str | None = typer.Option(None), reviewer: str = typer.Option("author"),
           kind: str = typer.Option("text")):
    kwargs = {"reviewer_id": reviewer, "paper_id": paper, "reviewer_role": "other"}
    if path.exists():
        items = ingest_file(path, get_store(), source_kind=kind, **kwargs)
    else:
        raise typer.BadParameter("Input file does not exist")
    print(f"Imported {len(items)} feedback items; all require review before becoming rules")


@app.command("ingest-text")
def ingest_pasted(text: str = typer.Argument(...), reviewer: str = typer.Option("author")):
    items = ingest_text(text, get_store(), reviewer_id=reviewer)
    print(f"Imported {len(items)} feedback items")


@rule_app.command("search")
def rules_search(query: str):
    found = [r for r in get_store().rules() if query.casefold() in (r.short_title + " " + r.statement).casefold()]
    print(json.dumps([r.model_dump(mode="json") for r in found], ensure_ascii=False, indent=2))


@rule_app.command("history")
def rules_history(rule_id: str):
    print(json.dumps([r.model_dump(mode="json") for r in get_store().history(rule_id)], ensure_ascii=False, indent=2))


@proposal_app.command("list")
def proposals_list(status: str = typer.Option("")):
    records = [p for p in get_store().proposals() if not status or p.status.value == status]
    print(json.dumps([p.model_dump(mode="json") for p in records], ensure_ascii=False, indent=2))


@proposal_app.command("show")
def proposal_show(id: str):
    print(get_store().proposal(id).model_dump_json(indent=2))


@proposal_app.command("draft")
def proposal_draft(rule_id: str, title: str, statement: str, scope: str = typer.Option("global")):
    rule = RuleRecord(id=rule_id, short_title=title, statement=statement,
                      scope=RuleScope(levels=[scope]))
    p = Governance(get_store()).propose(rule)
    print(f"Draft {p.proposal_id} created. Hash: {p.proposal_hash}")


@proposal_app.command("approve")
def proposal_approve(id: str, proposal_hash: str = typer.Option(..., prompt=True)):
    p, result = Governance(get_store()).approve(id, proposal_hash)
    print(f"{result}: {p.after.id} v{p.after.version}")


@app.command()
def context(paper: str = typer.Option(..., "--paper"),
            section: str = typer.Option(""), task: str = typer.Option(""),
            format: str = typer.Option("json")):
    if format != "json":
        raise typer.BadParameter("Only json output is supported", param_hint="--format")
    store = get_store()
    profile = next((p for p in store.papers() if p.paper_id == paper), None)
    if profile is None:
        raise typer.BadParameter(f"Paper profile {paper!r} was not found")
    from paperrule.sync.git import GitSync
    bundle = build_context(store.rules(), profile, section, task)
    bundle["memory_commit"] = GitSync(store.root).head() or None
    typer.echo(json.dumps(bundle, ensure_ascii=False, indent=2))


@app.command()
def check(file: Path | None = typer.Argument(None), paper: str = typer.Option(""),  # noqa: B008
          diff: bool = typer.Option(False), section: str = typer.Option(""),
          task: str = typer.Option(""), semantic: bool = typer.Option(False),
          max_semantic_calls: int = typer.Option(8, min=1, max=32)):
    from hashlib import sha256

    from paperrule.review.files import MAX_FILE_BYTES, changed_documents, check_documents
    try:
        store = get_store()
        profile = next((p for p in store.papers() if p.paper_id == paper), None) if paper else None
        if paper and profile is None:
            raise ValueError(f"Paper profile {paper!r} was not found")
        paper_commit = None
        if diff:
            if file is not None:
                raise ValueError("Use --paper with --diff; omit the full-text file argument")
            if profile is None or not profile.project_path:
                raise ValueError("--diff requires a saved paper profile with a project path")
            documents, paper_commit = changed_documents(Path(profile.project_path))
        else:
            if file is None:
                raise ValueError("Specify a text file or use --paper ID --diff")
            if file.stat().st_size > MAX_FILE_BYTES:
                raise ValueError("Manuscript text exceeds the 5 MiB review limit")
            content = file.read_bytes()
            documents = [{
                "path": str(file), "text": content.decode("utf-8-sig"),
                "sha256": sha256(content).hexdigest(),
            }]
        payload = check_documents(
            store, documents, profile, section=section, task=task,
            paper_commit=paper_commit, diff_mode=diff,
            semantic=semantic, max_semantic_calls=max_semantic_calls,
        )
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(payload, ensure_ascii=False, indent=2))


@app.command("review-import")
def review_import(path: Path):
    from paperrule.domain.models import ReviewReport
    from paperrule.review.importing import import_report
    try:
        report = ReviewReport.model_validate_json(path.read_text(encoding="utf-8"))
        store = get_store()
        report = import_report(store, report)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2))


@regression_app.command("run")
def regression_run(paper: str = typer.Option("")):
    from paperrule.review.regression import run_stored_cases
    try:
        report = run_stored_cases(get_store(), paper)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2))


@regression_app.command("report")
def regression_report(latest: bool = typer.Option(False)):
    from paperrule.review.regression import reports
    recorded = reports(get_store())
    if latest:
        typer.echo(json.dumps(recorded[0] if recorded else None, ensure_ascii=False, indent=2))
    else:
        typer.echo(json.dumps(recorded, ensure_ascii=False, indent=2))


@sync_app.command("status")
def sync_status():
    from paperrule.sync.git import GitSync
    print(json.dumps(GitSync(get_store().root).status(), ensure_ascii=False, indent=2))


@sync_app.command("push")
def sync_push():
    from paperrule.sync.git import GitSync
    print(json.dumps(GitSync(get_store().root).push(), ensure_ascii=False, indent=2))


@sync_app.command("pull")
def sync_pull():
    from paperrule.sync.git import GitSync
    print(json.dumps(GitSync(get_store().root).pull(), ensure_ascii=False, indent=2))


@app.command("app")
def app_server(
    host: str = typer.Option("127.0.0.1"),
    port: int = typer.Option(8765),
    open_browser: bool = typer.Option(False, "--open"),
    memory: Path | None = typer.Option(None, "--memory"),  # noqa: B008
):
    from threading import Thread
    from webbrowser import open as open_url

    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise typer.BadParameter("PaperRule only binds localhost in this release")
    from paperrule.api.app import create_app

    token_override = os.environ.get("PAPERRULE_OWNER_TOKEN") or os.environ.get("PRA_OWNER_TOKEN") or None
    application = create_app(memory, owner_token=token_override)
    browser_host = "[::1]" if host == "::1" else host
    token = application.state.owner_auth.owner_token
    url = f"http://{browser_host}:{port}/#owner_token={token}"
    typer.echo(f"Open PaperRule: {url}")
    typer.echo("Default mode: offline deterministic demo. Remote models require explicit per-task consent.")
    if not open_browser:
        uvicorn.run(application, host=host, port=port, reload=False, proxy_headers=False)
        return

    class DesktopServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started:
                Thread(target=open_url, args=(url,), daemon=True).start()

    DesktopServer(uvicorn.Config(application, host=host, port=port, proxy_headers=False)).run()


@app.command("serve")
def serve_alias(
    host: str = typer.Option("127.0.0.1"),
    port: int = typer.Option(8765),
    open_browser: bool = typer.Option(False, "--open"),
    memory: Path | None = typer.Option(None, "--memory"),  # noqa: B008
):
    """Alias for `paperrule app`."""
    app_server(host=host, port=port, open_browser=open_browser, memory=memory)


@app.command("team-demo")
def team_demo(
    output: Path = typer.Option(..., "--output"),  # noqa: B008
    scenario: str = typer.Option("standard", "--scenario"),
):
    """Run the offline five-specialist demonstration without calling an external model."""
    if scenario not in {"standard", "rework"}:
        raise typer.BadParameter("Scenario must be 'standard' or 'rework'", param_hint="--scenario")
    from paperrule.governance.service import Governance
    from paperrule.studio.demo import load_demo
    from paperrule.studio.models import TeamRequest
    from paperrule.studio.runtime import TeamService
    from paperrule.studio.storage import StudioStore

    output.mkdir(parents=True, exist_ok=True)
    mem_store = MemoryStore(output / "memory")
    mem_store.initialize()
    gov = Governance(mem_store)
    studio_store = StudioStore(output / "studio.sqlite3")
    sample = load_demo(mem_store, gov, studio_store, scenario=scenario)
    team = TeamService(mem_store, studio_store)
    result = team.run(team.create(TeamRequest(**sample["request"])).id)
    (output / "team-demo.json").write_text(
        json.dumps(result.public(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    summary = {
        "status": result.status,
        "scenario": scenario,
        "expert_calls": len(result.calls),
        "rounds": len(result.rounds),
        "real_model_called": False,
        "document_changed": studio_store.document(result.request.document_id).version != 1,
    }
    typer.echo(json.dumps(summary, ensure_ascii=False))
    if result.status != "awaiting_author":
        raise typer.Exit(code=1)


@app.command("migrate-agent")
def migrate_agent(
    source_db: Path = typer.Option(..., "--from"),  # noqa: B008
    memory: Path | None = typer.Option(None, "--memory"),  # noqa: B008
    backup_dir: Path | None = typer.Option(None, "--backup-dir"),  # noqa: B008
):
    """Migrate documents, runs, and rule proposals from a standalone v0.3 agent.sqlite3 database."""
    from paperrule.studio.migrate import migrate_agent_sqlite
    from paperrule.studio.models import StudioError
    from paperrule.studio.storage import StudioStore

    mem_store = get_store(memory)
    db_path = Path(os.environ.get("PAPERRULE_STUDIO_DB") or (mem_store.root / "cache" / "studio.sqlite3"))
    studio_store = StudioStore(db_path)
    try:
        report = migrate_agent_sqlite(source_db, mem_store, studio_store, backup_dir=backup_dir)
    except StudioError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(report, ensure_ascii=False, indent=2))


@app.command("install-codex")
def install_codex(paper: Path = typer.Option(..., "--paper"),  # noqa: B008
                  scope: str = typer.Option("repo")):
    from paperrule.integrations.codex.install import install
    try:
        result = install(paper.resolve(), scope)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result))


@app.command("uninstall-codex")
def uninstall_codex(paper: Path = typer.Option(..., "--paper"),  # noqa: B008
                    scope: str = typer.Option("repo")):
    from paperrule.integrations.codex.install import uninstall
    try:
        result = uninstall(paper.resolve(), scope)
    except (OSError, ValueError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(json.dumps(result))


if __name__ == "__main__":
    app()

