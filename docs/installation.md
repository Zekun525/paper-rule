# Installation & Launch Guide

PaperRule requires **Python >= 3.12** and **Git** on `PATH` (for private Git-backed rule memory sync). Node.js 20+ is only needed when rebuilding the optional legacy React workbench (`frontend/`).

## 1. Local Development Install

```bash
git clone https://github.com/Zekun525/paper-rule.git
cd paper-rule
python -m venv .venv
```

Activate the virtual environment and install dependencies:

- **macOS / Linux:**
  ```bash
  source .venv/bin/activate
  pip install -e ".[dev,ingest]"
  ```
- **Windows (PowerShell):**
  ```powershell
  .venv\Scripts\Activate.ps1
  pip install -e ".[dev,ingest]"
  ```

Optional extras:
- `ingest`: adds `PyMuPDF` and `python-docx` for `.pdf` and `.docx` manuscript/reference uploads in the workbench.
- `dev`: adds `pytest`, `ruff`, and `build`.

## 2. Launching the Workbench

### Integrated Studio Web UI (`/` + `/showcase` + `/legacy/`)

```bash
paperrule app --open
```

Or bind explicitly without launching a browser (`serve` is an alias for `app`):

```bash
paperrule serve --host 127.0.0.1 --port 8765
```

- The CLI prints the tokenized local-owner URL (`http://127.0.0.1:8765/#owner_token=...`).
- Opening that URL exchanges the fragment token via `POST /api/session` into an `HttpOnly` session cookie + `X-CSRF-Token` and strips the token from the browser URL bar.
- `/showcase` opens directly on the Architecture & Tradeoffs inspector; `/legacy/` serves the classic React rules console when `frontend/dist` (or bundled `paperrule/web`) is built.
- `paperrule` defaults to **offline deterministic demo mode**—remote LLM requests require configured credentials and per-run `consent_to_remote=true`.

### Offline CLI Demo & Legacy Migration

Run the deterministic five-specialist demonstration without any web browser or API key:

```bash
paperrule team-demo --scenario standard --output .tmp-demo
paperrule team-demo --scenario rework --output .tmp-demo-rework
```

Migrate data from a standalone v0.3 `agent.sqlite3` database into PaperRule's unified `MemoryStore` + `StudioStore`:

```bash
paperrule migrate-agent --from /path/to/agent.sqlite3 --memory /path/to/memory --backup-dir /path/to/backups
```

For compatibility with scripts referencing the standalone v0.3 entrypoint:

```bash
paperrule-agent team-demo --output .tmp-demo
paperrule-agent serve --port 8765
```

## 3. Optional Environment Variables (Live Models)

Copy `.env.example` as a reference when configuring your environment (PaperRule reads shell environment variables directly and never auto-loads `.env`):

| Variable | Fallback | Purpose |
| --- | --- | --- |
| `PAPERRULE_MEMORY` | `PRA_MEMORY` | Override Git-backed `MemoryStore` root directory |
| `PAPERRULE_STUDIO_DB` | — | Override SQLite workspace path (default: `<memory>/cache/studio.sqlite3`) |
| `PAPERRULE_OWNER_TOKEN` | `PRA_OWNER_TOKEN` | Fixed localhost session secret instead of ephemeral startup token |
| `PAPERRULE_API_KEY` | `PRA_API_KEY`, `OPENAI_API_KEY` | Bearer token for Responses API calls |
| `PAPERRULE_MODEL` | `PRA_MODEL` | Default model ID for specialist stages |
| `PAPERRULE_MODEL_<ROLE>` | `PRA_MODEL_<ROLE>` | Per-role override (`EDITOR`, `REVIEWER`, `EVIDENCE`, `WRITER`, `VERIFIER`) |
| `PAPERRULE_BASE_URL` | `PRA_BASE_URL`, `OPENAI_BASE_URL` | Custom HTTPS Responses base URL (default `https://api.openai.com/v1`) |
| `PAPERRULE_ALLOW_LOCAL_LLM` | `PRA_ALLOW_LOCAL_LLM` | Set to `1` to permit `http://localhost` / `127.0.0.1` Responses endpoints |
| `PAPERRULE_WEB_ROOT` | — | Override static directory served at `/legacy/` |

## 4. Building the Optional Legacy React Bundle & Wheel

```bash
cd frontend
npm ci
npm run build
cd ..
```

To build a wheel that bundles both `studio_web` and the built `frontend/dist` (`paperrule/web`):

```bash
# macOS / Linux
PAPERRULE_REQUIRE_LEGACY_WEB=1 python -m pip wheel . --no-deps --wheel-dir dist

# Windows PowerShell
$env:PAPERRULE_REQUIRE_LEGACY_WEB = "1"
python -m pip wheel . --no-deps --wheel-dir dist
```
