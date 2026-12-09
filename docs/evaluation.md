# Evaluation Methodology & Current Scope

PaperRule separates deterministic engineering verification from live language-model writing evaluation. Coordination guarantees are tested deterministically in CI without external API keys, while writing quality against real models is isolated to a paired, blinded evaluation script that requires explicit user opt-in.

## 1. Deterministic Coordination Suite (`evals/team_offline.py`)

This suite exercises `TeamService`, `MemoryStore`, `Governance`, `StudioStore`, and deterministic `DemoExperts` fixtures. It validates control flow, state transitions, rule binding, and failure recovery—**it does not score language-model writing quality**.

Run locally:

```bash
python evals/team_offline.py --output evals/reports/team-offline.json
```

**Observed result (`13 / 13 passed`, `real_model_called: false`):**

| Case | Scenario Tested | Expected Terminal Status & Invariant |
| --- | --- | --- |
| `revision` | Standard 5-specialist flow with references | `awaiting_author`; route + parallel review/evidence + plan + write + verify |
| `review_only` | `task="review"` | `review_complete`; skips `write` and `verify`, manuscript untouched |
| `polish` | `task="polish"` | `awaiting_author`; skips `evidence` stage even when references exist |
| `no_references` | Empty reference list & no `research_fact` items | `awaiting_author`; forces `use_evidence=false` automatically |
| `clean_manuscript` | No preset rule/style issues | `review_complete`; empty `selected_issues` short-circuits cleanly |
| `return_once` | Verifier returns `revise` on round 1 | `awaiting_author`; executes 2 rounds and resolves on round 2 |
| `round_limit` | Verifier always returns `revise` | `needs_author`; halts cleanly at `req.max_rounds` |
| `ask_author` | Writer returns `author_questions` | `needs_author`; hands control back without fabricating missing facts |
| `resume_after_error` | Writer throws transient `StudioError` once | First run `failed`; rerun resumes from saved plan without re-routing (`route` count == 1) |
| `parallel_partial_recovery` | Reviewer fails in parallel while Evidence succeeds | First run `failed` with `evidence` saved; rerun skips completed `evidence` branch (`evidence` count == 1) |
| `author_feedback` | Free-text follow-up after `awaiting_author` | Creates linked child run (`parent_id`), preserves constraint in goal, completes to `awaiting_author` |
| `accept_and_undo` | Author accepts draft then undoes | `undone`; manuscript transitions `v1 -> v2 -> v3` (exact original text restored) |
| `approved_memory_rule` | Feedback -> proposal -> hash approval -> custom draft | `awaiting_author`; `no-trivial-proof` (`avoid: trivial proof`) triggers Reviewer issue on target paper |

## 2. Real Loopback HTTP Flow (`evals/team_http.py`)

Spawns an isolated `python -m paperrule.cli.main app` server on an ephemeral loopback port inside a temporary memory directory and verifies transport, authentication, and multi-specialist execution over real `httpx` requests (`7 / 7 checks passed`, `real_model_called: false`):

```bash
python evals/team_http.py --output .test-tmp/team-http.json
```

Verified checks:
1. `GET /` serves the integrated Studio HTML & `/studio-static/studio.js`.
2. Unauthenticated `GET /api/rules` returns `401`.
3. `POST /api/session` exchanges `PAPERRULE_OWNER_TOKEN` for an `HttpOnly` session cookie + `X-CSRF-Token`, and runs the 5-specialist demo workflow end-to-end (`POST /api/team/runs` -> `POST .../execute` -> polling until `awaiting_author`).
4. Author `accept` creates immutable manuscript `version 2`.
5. Author `undo` restores original text and transitions run to `undone`.
6. `GET /api/team/implementation` returns live inspected source excerpts including `TeamService._pipeline`.
7. `GET /api/studio/eval-summary` returns the studio evaluation metadata cleanly.

## 3. Automated Unit, Security & Regression Tests

The `tests/` suite covers rule-memory governance, scope filters, conflict/override resolution, ingestion safety, Git sync/worktree isolation, local-owner auth/CSRF middleware, BM25 CJK/English tokenization, Responses schema validation (`responses` mock transport), legacy-to-unified SQLite migration, and integrated API endpoints.

Latest full-suite verification on Windows (`python -m pytest tests -q`): **`607 passed, 1 skipped`** (`tests/test_codex_installation.py` directory symlink test is skipped on standard Windows environments where symlink creation privileges are restricted).

Note on Windows Git environments: `GitSync.init()` initializes `main`, whereas some Git installations default `git init --bare` to `master`. In CI and local Windows runs where `init.defaultBranch` is unset, export `GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=init.defaultBranch GIT_CONFIG_VALUE_0=main` when running `pytest`.

## 4. Paired Live Model Evaluation (`evals/team_live.py` — Not Run)

`evals/data/writing_cases.json` contains **6 synthetic bilingual test cases** (`intro-cn`, `contribution-en`, `scope-preservation`, `result-without-data`, `logical-transition`, `terminology-en`).

`evals/team_live.py` pairs a single structured Responses call (`single`) against the full multi-specialist pipeline (`max_rounds=2`), then emits a randomized blind review worksheet (`blind_review.md`) alongside a separate `labels.json` and resource log (`summary.json` recording per-call tokens, model IDs, call counts, and wall time—since single-call vs. multi-specialist runs have different compute budgets).

> **Important honesty note:** Live remote LLM comparison (`evals/team_live.py`) requires user-supplied credentials (`PAPERRULE_API_KEY` + `PAPERRULE_MODEL`) and explicit `--confirm-remote` authorization, and has **not** been executed in this repository build (`live_eval_status: "not_run"`). No LLM quality improvement claims are fabricated from offline tests.

```bash
# Optional opt-in run with your own OpenAI-compatible Responses API key:
python evals/team_live.py --confirm-remote --output reports/team-live
```

## 5. Browser Verification & Packaging Verification

- Live Chromium Playwright verification (`http://127.0.0.1:8791`) exercised token auto-login via `#owner_token`, standard demo, accept (`v2`), undo (`v3`), follow-up feedback, multi-round `rework` (`2` rounds / `8` expert calls), feedback import -> two-step proposal -> exact-hash approval (`no-trivial-proof`, `3` active rules), custom draft rule enforcement, regression endpoint execution, shared-cookie `/legacy/` React UI rendering, and `/showcase` source inspection with zero console errors, zero page errors, and zero failed HTTP requests.
- Wheel packaging smoke verification (`scripts/wheel_smoke.py`) installs the built wheel (`--no-deps`) into a disposable target directory against the environment's dependencies with `PAPERRULE_REQUIRE_LEGACY_WEB=1`, verifies bundled `studio_web` and `paperrule/web` (`/legacy/`) assets, `/api/studio/config`, `/api/team/demo`, and checks that private memory files return `404` rather than being served at root.
