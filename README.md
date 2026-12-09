# PaperRule

[中文说明](README.zh-CN.md) · [Architecture & Tradeoffs](docs/architecture.md) · [Evaluation](docs/evaluation.md) · [Installation](docs/installation.md)

PaperRule is a local-first multi-specialist academic writing studio backed by an approval-gated, Git-versioned rule memory (`MemoryStore`). It turns messy advisor/reviewer comments into bounded line-anchored manuscript revisions and reusable, scope-filtered writing rules—without mutating your draft or your active rules silently.

![PaperRule multi-specialist workbench](docs/assets/studio-workbench.png)

## Why This Exists

Single-turn LLM prompting collapses diagnosis, evidence lookup, rewriting, verification, and long-term preference memory into one shared context:

1. **Diagnostic confusion**: When one prompt revises a whole section, it is hard to see which reviewer concern or paper rule drove which edit, or whether facts changed silently.
2. **Evidence contamination & missing provenance**: When source notes and writing rationales live in one flat history, the model can rationalize away missing data instead of halting and asking the author.
3. **Rule drift**: One-off complaints from a specific manuscript leak into permanent instructions unless rule promotion goes through scope filtering and explicit diff/hash approval.

PaperRule separates those responsibilities in a compact, framework-free Python orchestrator ([`TeamService`](src/paperrule/studio/runtime.py)) coupled directly to a single authoritative Git-backed rule repository ([`MemoryStore`](src/paperrule/persistence/store.py)).

## Core Architecture & Engineering Tradeoffs

| Subsystem | Implementation | Key Design Choice & Tradeoff |
| --- | --- | --- |
| **Multi-Specialist Orchestration** | Editor (`route` -> `plan`), parallel Reviewer + on-demand Evidence (`ThreadPoolExecutor`), Writer <-> Verifier (`max_rounds` `1..3`) ([`runtime.py`](src/paperrule/studio/runtime.py)) | Conditional application-layer routing inspired by MoE (explicitly **not** parameter-level MoE). Adds one routing call so `polish` or empty materials skip retrieval cleanly and failed parallel branches resume from checkpoints. |
| **Context Engineering & Schemas** | Stage-scoped [`packet()`](src/paperrule/studio/context.py) + Responses API `strict: true` JSON Schema ([`providers.py`](src/paperrule/studio/providers.py)) | Never forwards raw conversation logs or chains tool-calling loops. Verifier receives numbered original/candidate drafts and evidence chunks—never Writer `rationale` or Reviewer chatter. Tradeoff: tight payloads prevent leakage but can starve edge cases, so the workbench inspects exact per-stage payloads. |
| **Retrieval & Rule Memory** | Scope-resolved [`select_rules()`](src/paperrule/studio/rules.py) (`build_context`) + local English/CJK BM25 ([`bm25.py`](src/paperrule/retrieval/bm25.py)) | Authoritative rules resolve from `MemoryStore` + `Governance` with SHA-256 hash approval, conflict detection, and 24k-char budgets. Local retrieval uses Okapi BM25 over mixed English tokens and CJK bigrams—no vector DB, embeddings, or silent web lookups. |
| **Feedback Loop & Evaluation** | Immutable draft until author `accept`, `undo` restore, math/cite/number alerts ([`editorial_checks()`](src/paperrule/studio/context.py)), separated eval suites ([`evals/`](evals/team_offline.py)) | Rework loops when closures fail or unrequested edits appear; `ask_author` stops instead of guessing missing experimental results. Deterministic coordination evals are strictly separated from live LLM quality testing (`team_live.py`). |

![Two-round verifier rework trace](docs/assets/studio-rework.png)

## Quick Start

Requires **Python >= 3.12** and **Git** on `PATH`. PaperRule launches in deterministic offline demo mode by default (`real_model_called: false`).

```bash
git clone https://github.com/Zekun525/paper-rule.git
cd paper-rule
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev,ingest]"

# Launch local workbench (opens /, with /showcase for design and /legacy/ for classic rules view)
paperrule app --open
```

Or run the five-specialist pipeline headlessly without a browser or API key:

```bash
paperrule team-demo --scenario standard --output .tmp-demo
paperrule team-demo --scenario rework --output .tmp-demo-rework
```

### Live Model Configuration (Optional)

Remote model calls require configured credentials, HTTPS base URL (unless `PAPERRULE_ALLOW_LOCAL_LLM=1`), and explicit per-task `consent_to_remote=true` confirmation. See [`.env.example`](.env.example) and [Installation Guide](docs/installation.md) for all `PAPERRULE_*` variables (including per-role `PAPERRULE_MODEL_<ROLE>` overrides and legacy `PRA_*` fallbacks). PaperRule reads environment variables from your shell and does not auto-load `.env`.

### Legacy Compatibility & Migration

- **Built-in classic UI**: Mounted at `/legacy/` behind the same localhost `HttpOnly` session + CSRF authentication when `frontend/dist` (or bundled `paperrule/web`) is built.
- **SQLite migration**: `paperrule migrate-agent --from /path/to/agent.sqlite3` imports documents, team runs, and pending/approved rules from standalone v0.3 previews into the unified `MemoryStore` + `<memory>/cache/studio.sqlite3` layout (`src/paperrule/studio/migrate.py`).
- **Launcher alias**: `paperrule serve` and `paperrule-agent` (`serve`, `team-demo`, `demo`) remain supported.

## Approval-Gated Rule Memory

Imported advisor or reviewer feedback is treated as untrusted text until promoted through a two-step hash-confirmed proposal in `Governance`:

1. Import raw feedback or click **Draft rule proposal** directly from a Reviewer issue card.
2. Inspect the exact JSON diff and computed SHA-256 proposal hash.
3. Explicitly approve that exact hash before `select_rules()` includes the rule for matching `paper_id`, `section`, and `task`.

![Approval-gated rule memory and effective scope resolution](docs/assets/studio-memory.png)

## Verification & Evaluation Summary

| Check | Command | Current Result | What It Verifies |
| --- | --- | --- | --- |
| Automated Test Suite | `python -m pytest tests -q` | **607 passed, 1 skipped** | Unit, governance, scope filters, Git sync, auth/CSRF, BM25, Responses JSON schema, SQLite migration, API routes (`test_codex_installation.py` symlink test skipped on Windows) |
| Offline Coordination Eval | `python evals/team_offline.py --output evals/reports/team-offline.json` | **13 / 13 passed** | Routing, `review`/`polish` short-circuits, parallel checkpoint recovery, bounded rework (`1..3`), `ask_author`, author `accept`/`undo`/feedback, approved deterministic rule enforcement (`real_model_called: false`) |
| Loopback HTTP Smoke | `python evals/team_http.py --output .test-tmp/team-http.json` | **7 / 7 passed** | Real `uvicorn` server, `401` gate, `/api/session` + CSRF, async run execution, immutable `v1 -> v2 -> v3`, `/api/team/implementation` |
| Static & JS Syntax | `ruff check src tests scripts evals setup.py` & `node --check src/paperrule/studio_web/studio.js` | **Passed** | Lint hygiene and dependency-free browser JS syntax |
| Wheel Packaging Smoke | `python scripts/wheel_smoke.py dist/paperrule-0.3.0-py3-none-any.whl --temporary-root .test-tmp` | **Passed** | Bundled `studio_web` + `paperrule/web` assets, `/legacy/`, `/showcase`, API health, `404` on private attachments |
| Privacy & History Scans | `python scripts/privacy_check.py` & `python scripts/history_privacy_check.py` | **0 violations** | Workspace and full Git history check for secrets, machine paths, personal emails, and banned artifacts |
| Live Paired Model Eval | `python evals/team_live.py --confirm-remote --output reports/team-live` | **Not run** | Requires external LLM API credentials and blinded human scoring over the 6 synthetic bilingual cases in `evals/data/writing_cases.json` |

Full details and exact reproduction steps are documented in [`docs/evaluation.md`](docs/evaluation.md).

![In-app Architecture and Tradeoffs tab](docs/assets/studio-design.png)

## Local Security & Privacy Boundaries

- Server accepts only `127.0.0.1`, `localhost`, or `::1` and authenticates browser calls via a startup/configured token exchanged into an `HttpOnly` cookie + `X-CSRF-Token`.
- Private `MemoryStore` data lives outside this repository by default (OS user data directory or `--memory`) and keeps session SQLite state under `<memory>/cache/studio.sqlite3` so rule Git history remains clean.
- See [`docs/local-security.md`](docs/local-security.md) and [`docs/testing.md`](docs/testing.md) for details.

## License

[MIT](LICENSE)
