# PaperRule

[中文说明](README.zh-CN.md) · [Architecture](docs/architecture.md) · [Evaluation](docs/evaluation.md) · [Installation](docs/installation.md)

**A local multi-agent tool for revising academic papers.** It reviews your draft line by line, checks every edit before showing it to you, and turns advisor or reviewer comments into reusable writing rules.

Nothing changes your draft—or your saved rules—unless you explicitly accept it.

![PaperRule workbench: task controls and active rules on the left, line-by-line diff in the middle, specialist feedback on the right](docs/assets/studio-workbench.png)

*Left: task goal and active writing rules. Middle: line-by-line diff (red = original, green = proposed). Right: issues tied to specific lines.*

## Why Not Just Paste Your Paper Into Chat?

Using a single LLM chat to revise a paper usually runs into three annoyances:

1. **Silent edits**: You ask to tighten the motivation, and the model quietly alters a formula, citation key, or experiment number without telling you why.
2. **Self-grading**: When the same chat writes and reviews its own draft, it tends to talk itself into approving weak edits—or invents results when data is missing.
3. **Messy rules**: A one-off remark from your advisor on Paper A's Introduction slowly leaks into unrelated sections of Paper B.

PaperRule splits reviewing, checking references, rewriting, verifying, and saving rules into separate steps. Your original text stays untouched until you click **Accept**, and you can **Undo** any adopted edit in one click.

## How a Revision Works

Instead of one giant prompt, PaperRule runs five small roles in a clear order:

1. **Editor** — Reads your goal and decides whether reference notes are needed. After review, filters out duplicates or out-of-scope comments.
2. **Reviewer** — Checks your draft against your saved writing rules and pasted advisor comments, pointing to exact line numbers.
3. **Evidence Specialist** *(optional, runs in parallel)* — Only runs when you attach reference material and the task needs fact checking. Searches your local notes to flag unsupported claims.
4. **Writer** — Edits only the lines selected by the Editor and produces a line-by-line patch. If experiment data is missing, it asks you a question instead of making numbers up.
5. **Verifier** — Checks the original draft against the edited draft **without seeing the Writer's excuses**. If an issue is still unresolved, it sends the draft back for another pass (up to 1–3 rounds).

![Two-round rework view showing Round 1 and Round 2 diffs](docs/assets/studio-rework.png)

*When the Verifier rejects Round 1, the Writer revises again; you can switch between Round 1 and Round 2 directly in the diff panel.*

## Try It in 30 Seconds

Requires **Python 3.12+** and **Git**. PaperRule starts in an **offline demo mode** by default—no API key needed to try the whole workflow.

```bash
git clone https://github.com/Zekun525/paper-rule.git
cd paper-rule
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[dev,ingest]"

paperrule app --open
```

Want to see the five-role flow in your terminal without opening a browser?

```bash
paperrule team-demo --scenario standard --output .tmp-demo
paperrule team-demo --scenario rework --output .tmp-demo-rework
```

**Using your own LLM (optional):** Set `PAPERRULE_API_KEY` and `PAPERRULE_MODEL` in your shell, then check the remote-consent box before running a task. See [`.env.example`](.env.example) and [docs/installation.md](docs/installation.md) for per-role models, the classic `/legacy/` UI, and migrating old SQLite files.

## Turn Advisor Comments Into Reusable Rules

Raw feedback never modifies your active rules on its own. When you see a comment worth keeping across drafts:

1. Import the feedback (or click **Draft rule proposal** right on an issue card).
2. Choose where it should apply (specific paper, section, or task) and inspect the exact diff and SHA-256 hash.
3. Click **Approve** to save it into your local Git-backed rule repository. Next time you revise that paper, the Reviewer loads it automatically.

![Rule memory tab showing active scope-matched rules](docs/assets/studio-memory.png)

## Engineering Choices Behind the Hood

If you are reading the codebase, here are the four main design decisions and their tradeoffs:

- **Small Python state machine instead of an agent framework** ([`src/paperrule/studio/runtime.py`](src/paperrule/studio/runtime.py)): Routing, parallel review/evidence execution, and the 1–3 round rework loop are plain Python (~325 lines). Each stage saves to SQLite as it finishes, so if one parallel branch fails, retrying skips the branch that already succeeded.
- **Role-isolated inputs and strict JSON outputs** ([`context.py`](src/paperrule/studio/context.py), [`providers.py`](src/paperrule/studio/providers.py)): Agents do not share a chat history. `packet()` builds only the fields each role needs (the Verifier never sees Writer rationales). Every LLM call uses Responses API `strict: true` JSON Schema, and Python re-checks line quotes, exact line patches, and any changed math, `\cite`/`\ref`, or numbers.
- **Local English + Chinese BM25, no vector DB** ([`bm25.py`](src/paperrule/retrieval/bm25.py), [`rules.py`](src/paperrule/studio/rules.py)): Reference snippets are ranked locally with Okapi BM25 over English words and Chinese character bigrams—no embedding models to download and no hidden web searches. Long-term rules live in a dedicated Git repository (`MemoryStore`), while session SQLite files stay in `<memory>/cache/studio.sqlite3` so rule history stays clean.
- **Workflow tests kept separate from LLM quality claims** ([`evals/`](evals/team_offline.py)): Deterministic tests verify routing, retries, undo, and rule enforcement in CI. Real model writing comparisons live in a separate opt-in blinded review script (`evals/team_live.py`)—offline demo results are never presented as LLM writing quality.

![Built-in Architecture & Tradeoffs inspector at /showcase](docs/assets/studio-design.png)

*Open `/showcase` in the app to inspect the architecture notes alongside live excerpts of the actual Python code.*

## What Is Tested (and What Isn't)

- **Unit & integration tests (`pytest`)**: `607 passed, 1 skipped` (one POSIX symlink test skips on Windows).
- **Offline multi-agent workflow suite (`evals/team_offline.py`)**: `13 / 13` passed (routing, `review`/`polish` shortcuts, parallel failure recovery, rework cap, `ask_author`, accept/undo, approved rules; no live LLM calls).
- **Real localhost HTTP smoke (`evals/team_http.py`)**: `7 / 7` passed (real server startup, auth gate, async run, immutable versions `v1 -> v2 -> v3`).
- **Live model A/B comparison (`evals/team_live.py`)**: **Not run** — requires your own API key, `--confirm-remote`, and human scoring on the 6 synthetic cases in [`evals/data/writing_cases.json`](evals/data/writing_cases.json).

More details in [docs/evaluation.md](docs/evaluation.md), [docs/architecture.md](docs/architecture.md), and [docs/testing.md](docs/testing.md).

## Local Privacy & Safety

- Runs only on `127.0.0.1` / `localhost`, protected by a startup token exchanged for an `HttpOnly` cookie and CSRF token.
- Your private rules and drafts live outside this Git repository by default (OS app-data folder or `--memory`).
- Remote LLM requests are off by default and require explicit confirmation on each run.

## License

[MIT](LICENSE)
