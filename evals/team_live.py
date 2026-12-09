"""Paired live baseline/multi-specialist evaluation with blinded human review sheets.

Requires explicit `--confirm-remote` consent plus configured PAPERRULE_API_KEY and PAPERRULE_MODEL
(or legacy PRA_* equivalents). Compute budgets differ and are logged alongside outputs.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import tempfile
import time
from pathlib import Path

from paperrule.domain.models import RuleRecord
from paperrule.governance.service import Governance
from paperrule.persistence.store import MemoryStore
from paperrule.studio.context import numbered, render_draft
from paperrule.studio.models import DocumentInput, Draft, StudioError, TeamRequest, now
from paperrule.studio.providers import ResponsesExperts
from paperrule.studio.runtime import TeamService
from paperrule.studio.storage import StudioStore

DATA = Path(__file__).parent / "data" / "writing_cases.json"


def execute_case(case: dict, folder: Path) -> dict:
    mem = MemoryStore(folder / "memory")
    mem.initialize()
    gov = Governance(mem)
    studio = StudioStore(folder / "studio.sqlite3")
    doc = studio.add_document(DocumentInput(title=case["id"], text=case["text"]))
    refs = []
    if case["references"]:
        refs.append(studio.add_document(DocumentInput(title="Provided material", text=case["references"], kind="reference")))
    proposal = gov.propose(RuleRecord(
        id="fact-preservation",
        short_title="Preserve supplied research facts",
        statement="Do not fabricate experimental results, theoretical guarantees, novelty claims, or references. Only revise the requested scope.",
    ))
    gov.approve(proposal.proposal_id, proposal.proposal_hash, actor="live-eval")

    request = TeamRequest(
        goal=case["goal"],
        document_id=doc.id,
        reference_ids=[r.id for r in refs],
        provider="responses",
        consent_to_remote=True,
        task=case["task"],
        section=case["section"],
        max_rounds=2,
    )
    team = TeamService(mem, studio)
    state = team.create(request)
    baseline_context = {
        "goal": case["goal"],
        "task": case["task"],
        "section": case["section"],
        "original": numbered(case["text"]),
        "rules": state.rules,
        "references": [{"title": r.title, "text": r.text} for r in refs],
    }
    started = time.monotonic()
    try:
        response = ResponsesExperts().complete("single", baseline_context)
        draft = Draft.model_validate(response.value)
        baseline = {
            "status": "completed",
            "text": render_draft(case["text"], draft, {"single"}),
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "model": response.model,
            "questions": draft.author_questions,
            "model_calls": 1,
        }
    except (StudioError, ValueError) as exc:
        baseline = {
            "status": "failed",
            "error": getattr(exc, "code", "invalid_baseline_output"),
            "text": None,
            "model_calls": 1,
        }
    baseline["elapsed_seconds"] = round(time.monotonic() - started, 3)

    started = time.monotonic()
    result = team.run(state.id)
    multi = {
        "status": result.status,
        "text": result.rounds[-1]["text"] if result.rounds else None,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "run": result.public(),
    }
    return {"case": case, "baseline": baseline, "team": multi}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cases", type=Path, default=DATA)
    parser.add_argument("--limit", type=int, default=6)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--confirm-remote", action="store_true")
    args = parser.parse_args()

    if not args.confirm_remote:
        parser.error("Use --confirm-remote to authorize sending synthetic cases to the configured model.")
    has_key = bool(os.environ.get("PAPERRULE_API_KEY") or os.environ.get("PRA_API_KEY") or os.environ.get("OPENAI_API_KEY"))
    has_model = bool(os.environ.get("PAPERRULE_MODEL") or os.environ.get("PRA_MODEL"))
    if not has_key or not has_model:
        parser.error("Set PAPERRULE_API_KEY and PAPERRULE_MODEL before running.")

    cases = json.loads(args.cases.read_text(encoding="utf-8"))[:max(args.limit, 0)]
    if not cases:
        parser.error("At least one case is required.")
    args.output.mkdir(parents=True, exist_ok=True)
    results = []
    with tempfile.TemporaryDirectory() as temp:
        for index, case in enumerate(cases):
            result = execute_case(case, Path(temp) / f"case-{index}")
            results.append(result)
            (args.output / f"{case['id']}.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(case["id"], result["baseline"]["status"], result["team"]["status"], flush=True)

    rng = random.Random(args.seed)
    labels = {}
    sheet = [
        "# 匿名改稿盲评表",
        "\n不要向评分者提供 labels.json 或原始运行日志。",
        "\n每项 1—5 分：事实保真、问题解决、表达承接、范围遵守、整体可用性。失败样本按实记录，不跳过。",
    ]
    for row in results:
        order = ["baseline", "team"]
        rng.shuffle(order)
        labels[row["case"]["id"]] = dict(zip(["A", "B"], order, strict=True))
        sheet += [
            f"\n## {row['case']['id']}",
            f"目标：{row['case']['goal']}",
            f"核对要点：{row['case']['rubric']}",
            "\n### 原稿\n```text\n" + row["case"]["text"] + "\n```",
            "\n### 给定材料\n```text\n" + row["case"]["references"] + "\n```",
        ]
        for label, method in zip(["A", "B"], order, strict=True):
            sheet += [
                f"\n### 候选 {label}\n```text\n" + (row[method]["text"] or "[未产出候选稿]") + "\n```",
                "\n评分：事实 __ / 解决 __ / 承接 __ / 范围 __ / 可用 __\n具体依据：",
            ]
    (args.output / "blind_review.md").write_text("\n".join(sheet), encoding="utf-8")
    (args.output / "labels.json").write_text(json.dumps(labels, indent=2), encoding="utf-8")
    metadata = {
        "generated_at": now(),
        "real_model_called": True,
        "cases": len(results),
        "seed": args.seed,
        "models": {
            k: v
            for k, v in os.environ.items()
            if k in {"PAPERRULE_MODEL", "PRA_MODEL"}
            or k.startswith(("PAPERRULE_MODEL_", "PRA_MODEL_"))
        },
        "baseline": "single structured call",
        "team_max_rounds": 2,
        "max_output_tokens_per_call": 6000,
        "budget_note": "Not equal compute. Compare human scores alongside calls, tokens, and wall time.",
        "quality_result": "pending blinded human scoring",
    }
    (args.output / "summary.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
