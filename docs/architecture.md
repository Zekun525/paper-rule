# Architecture & Design Tradeoffs

PaperRule integrates an approval-gated rule-memory repository (`MemoryStore` + `Governance`) with a five-specialist academic revision workflow (`studio`). The system is a small, deterministic Python orchestrator (`TeamService`) over FastAPI and SQLite rather than a generic agent framework.

## 1. Repository Layout

```text
src/paperrule/
├── domain/          # Pydantic rule, proposal, feedback, paper-profile, and revision schemas
├── persistence/     # Git-backed JSON/JSONL MemoryStore with file locking and ignore rules
├── governance/      # Proposal drafting, discussion history, exact SHA-256 hash approval, and revert
├── retrieval/       # Deterministic rule scope resolution (context.py, effective.py) & local Okapi BM25 (bm25.py)
├── ingestion/       # Markdown/text feedback parsing into untrusted FeedbackItem records
├── review/          # Deterministic regex/phrase checks (extract_avoid_phrase) & rule regression runner
├── sync/            # Dedicated Git repository wrapper for private rule memory sync
├── studio/          # Integrated five-specialist runtime, context packet builder, storage, migration, and API
├── studio_web/      # Dependency-free editorial workbench mounted at / and /showcase
├── api/             # FastAPI app factory, local-owner session/CSRF middleware, and web mount (/legacy/)
└── cli/             # Typer CLI (paperrule) and compatibility shim (paperrule-agent)
```

Runtime persistence uses two intentionally separated boundaries:

- **Authoritative rule memory (`MemoryStore`, default OS data dir or `--memory`)**: Stores papers, imported feedback, rule proposals, active/deprecated rules, relations, and regression cases as Git-versioned JSON/JSONL files. Every rule mutation produces an append-only history record and commits to the private memory Git repo.
- **Session workspace state (`StudioStore`, default `<memory>/cache/studio.sqlite3`)**: Stores imported manuscripts/reference texts, immutable manuscript versions, run snapshots, expert call traces, and pending edits in SQLite. Putting it under `cache/` keeps `MemoryStore`'s Git working tree clean while automatically binding every team run to `GitSync(memory_store.root).head()`.
- Legacy single-agent SQLite databases (`agent.sqlite3`) can be imported idempotently into this unified layout via `paperrule migrate-agent --from <path>` (`migrate_agent_sqlite` in `src/paperrule/studio/migrate.py`).

## 2. Multi-Specialist Orchestration

`TeamService._pipeline` in [runtime.py](../src/paperrule/studio/runtime.py) splits editorial work into five roles instead of a single conversational loop:

```text
  Goal + Manuscript + Active Rules
                 │
                 ▼
       [01 Editor · route] ──(use_evidence=false or review/polish)──┐
                 │ (use_evidence=true)                              │
                 ▼                                                  ▼
     ┌───────────────────────┐                               ┌──────────────┐
     │  [02 Reviewer]        │  parallel (ThreadPoolExecutor)│ [02 Reviewer]│
     │  rules + feedback     │                               └──────┬───────┘
     │  (no evidence chunks) │                                      │
     ├───────────────────────┤                                      │
     │  [03 Evidence]        │◄─── local BM25 top-5 chunks          │
     └───────────┬───────────┘                                      │
                 └───────────────────────┬──────────────────────────┘
                                         ▼
                              [04 Editor · plan]
                        Disposition per issue (address / defer / dismiss)
                                         │
                 ┌───────────────────────┴──────────────────────┐
                 │ (task == "review" or 0 kept issues)          │ (kept issues > 0)
                 ▼                                              ▼
         review_complete                         ┌────► [05 Writer · Patch[]]
                                                 │              │
                                                 │              ▼
                                                 │      [06 Verifier · Verdict]
                                                 │   (no writer rationale / no review chat)
                                                 │              │
                                                 └─── revise ───┤ (1..3 rounds bound)
                                                                │
                                                      accept / ask_author
                                                                │
                                                                ▼
                                                  Author Adopt (new version) / Undo / Revise
```

**Design choices & tradeoffs:**

- **Application-layer routing, not parameter-level MoE**: `route` and `plan` use structured model outputs (`Route`, `EditPlan`) plus deterministic guards (`ThreadPoolExecutor`, `max_rounds` 1..3) to skip unnecessary specialists (`polish` or empty materials skip `evidence`; `review` or zero addressed issues skip `write`/`verify`). This trades one extra orchestration call per revision for lower prompt pollution and explicit inspectable dispositions (`address` / `defer` / `dismiss`).
- **Stage-level checkpointing & partial recovery**: Each completed stage writes directly into `StudioStore` (`state.route`, `state.review`, `state.evidence`, `state.plan`, `state.rounds`). If one parallel branch fails or times out, calling `execute` again only reruns incomplete stages without re-incurring the already-succeeded branch.
- **Role-per-model separation via environment overrides**: `ResponsesExperts` resolves `PAPERRULE_MODEL_<ROLE>` (`EDITOR`, `REVIEWER`, `EVIDENCE`, `WRITER`, `VERIFIER`) before `PAPERRULE_MODEL`, letting stronger models handle diagnosis/verification while lighter models handle simple passes when desired.

## 3. Role-Isolated Context Engineering & Structured Handoffs

Rather than forwarding a shared chat transcript across agents, `packet(state, stage)` in [context.py](../src/paperrule/studio/context.py) builds a minimal dictionary per stage, and every call passes OpenAI Responses API native structured output (`text.format.type = "json_schema"`, `strict: true` via `strict_schema()` in [providers.py](../src/paperrule/studio/providers.py)):

1. **Line-anchored issue validation (`validate_issues`)**: Reviewer and Evidence specialists must cite an exact 1-based line number and substring `quote` present in `state.manuscript["text"]`, plus valid loaded `rule_ids` and (for `evidence`) retrieved `evidence_ids`. Additionally, `reviewer` is strictly rejected (`reviewer_did_not_read_evidence`) if it cites any `evidence_ids`.
2. **Typed patch rendering (`render_draft`)**: The Writer outputs `Patch` objects (`line`, verbatim `before`, `after`, `issue_ids`, `rationale`). `render_draft` checks `orig_lines[edit.line - 1] == edit.before` and rejects ambiguous overlapping line edits or unknown issue IDs.
3. **Blind independent verification (`verify` packet)**: `packet(state, "verify")` intentionally excludes `Draft.summary`, `Patch.rationale`, reviewer discussion logs, and private reasoning tokens. The Verifier checks the numbered original manuscript alongside the rendered candidate manuscript, addressed issues, rules, and evidence chunks, returning per-issue `Closure` (`resolved` / `unresolved` / `needs_author`) and `next_action`.

## 4. Retrieval & Authoritative Rule Memory

- **Scope-resolved rule bundle (`select_rules`)**: Calls `MemoryStore` + `build_context` ([retrieval/context.py](../src/paperrule/retrieval/context.py)) to filter active rules by `paper_id`, `section`, and `task`, resolve approved overrides/supersedes/conflicts, check the 24,000-character context budget, and raise `rule_context_incomplete_or_conflicting` when conflicts remain unresolved.
- **Mixed English + CJK local BM25 (`bm25.py`)**: `tokenize()` extracts normalized English alphanumeric terms (excluding stop words) alongside CJK overlapping character bigrams; `chunks()` slices reference materials and attached `research_fact` items into bounded 8-line windows (`max 6000 chars`) tagged with deterministic `evidence_id`s (`{doc_id}:{sha256[:12]}:{start}-{end}`); `search()` ranks chunks with Okapi BM25 ($k_1 = 1.5$, $b = 0.75$). This avoids vector database dependencies, embedding downloads, and silent network lookups.
- **Approval-gated memory**: Imported feedback stays untrusted (`Classification` in `MemoryStore`) until an author uses it to draft a rule proposal (`propose_rule_from_studio`) and explicitly approves the computed SHA-256 proposal hash via `/api/proposals/{id}/approve` or `Governance.approve()`.

## 5. Feedback Loops & Security Boundaries

- **Deterministic editorial alerts (`editorial_checks`)**: Automatically detects changed `$...$`/`$$...$$` math blocks, `\cite`/`\ref`/`\eqref`/`\label` keys, or numeric tokens between the original and candidate drafts, appending author-review warnings into the verification verdict.
- **Manuscript immutability until explicit adoption**: Runs terminate at `awaiting_author` without modifying the stored manuscript. Adopting (`accept`) writes a new `Document` version in `StudioStore`; `undo` appends a restore version cleanly rather than rewriting history; free-text `revise` feedback creates a chained child run (`parent_id`) with the author's new constraint prepended to the team context.
- **Local-owner security boundary**: Server binds strictly to `127.0.0.1`/`localhost`/`::1`, requires a per-launch or `PAPERRULE_OWNER_TOKEN` session exchange (`POST /api/session` -> `HttpOnly` cookie + `X-CSRF-Token`), defaults to deterministic `demo` mode, validates HTTPS `base_url` unless `PAPERRULE_ALLOW_LOCAL_LLM=1`, and requires explicit `consent_to_remote=true` per run before sending manuscript text to a remote Responses endpoint.
