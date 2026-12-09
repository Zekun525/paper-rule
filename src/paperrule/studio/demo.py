"""Synthetic demonstration data seeded through PaperRule's standard governance flow."""
from __future__ import annotations

from paperrule.domain.models import PaperProfile, RuleRecord, RuleScope
from paperrule.governance.service import Governance
from paperrule.ingestion.pipeline import ingest_text
from paperrule.persistence.store import MemoryStore

from .models import DocumentInput
from .storage import StudioStore

DEMO_TEXT = r"""\section{Introduction}
近年来，多视角图像传输受到了广泛关注，具有重要意义。
现有研究均未考虑辅助视角的传输开销。
本文分别编码主视角与辅助视角，并在联合重建时约束主视角的失真与感知差异。
显然，所提方法在所有情况下均优于现有方法。
本文讨论 $R(D,P)$，系统采用 2 个编码器。
"""

DEMO_REFERENCE = """合成示例材料，不是真实论文。
讨论多视角图像传输时，需区分辅助视角免费可用与辅助视角通过受限码率传输两种设置。
比较传输开销应使用一致的资源假设。仅凭设置差异，不能认定所有现有研究均未考虑辅助信息开销。
性能比较需要同条件的实验或理论证据；当前示例不提供性能数据。
"""

DEMO_FEEDBACK = (
    "【合成导师批注】开头先交代双视角传输的实际编码矛盾，不要用“广泛关注”开头。\n"
    "【合成导师批注】没有对应定理或实验数据时，不要使用“所有情况下均优于”或“均未考虑”。\n"
)

DEMO_GOAL = "修改这段引言：把研究动机讲具体，核对相关工作表述，保留研究设置、公式和数值。"


def _ensure_demo_memory(memory_store: MemoryStore, gov: Governance) -> None:
    """Seed synthetic demo profile, feedback, and rules only if missing."""
    with memory_store.locked(wait=5):
        if not any(p.paper_id == "demo-paper" for p in memory_store.papers()):
            memory_store.save_paper(PaperProfile(
                paper_id="demo-paper",
                title="双视角传输 · 合成示例论文",
                research_type="synthetic-demo",
                sections=["Introduction", "Method", "Results"],
            ))
        existing_feedback = memory_store.feedback()
        feedback_ids = []
        if not any(f.paper_id == "demo-paper" and f.reviewer_id == "demo-advisor" for f in existing_feedback):
            imported = ingest_text(
                DEMO_FEEDBACK,
                memory_store,
                reviewer_id="demo-advisor",
                reviewer_role="advisor",
                paper_id="demo-paper",
            )
            feedback_ids = [item.id for item in imported]
        else:
            feedback_ids = [
                f.id for f in existing_feedback
                if f.paper_id == "demo-paper" and f.reviewer_id == "demo-advisor"
            ][:2]

        demo_rules = [
            RuleRecord(
                id="demo-motivation",
                short_title="从具体问题开始",
                statement="引言先交代研究设置中的实际矛盾，不以重要性套话开头。",
                rationale="合成示例：让读者在第一段明确本文解决的具体矛盾。",
                scope=RuleScope(levels=["paper"], paper_ids=["demo-paper"]),
                source_feedback_ids=feedback_ids[:1],
            ),
            RuleRecord(
                id="demo-claims",
                short_title="结论与证据对应",
                statement="没有对应定理或实验，不使用所有情况下均优于、首次解决全部问题等表述。",
                rationale="合成示例：保持研究声明与现有证据一致。",
                scope=RuleScope(levels=["paper"], paper_ids=["demo-paper"]),
                source_feedback_ids=feedback_ids[1:2] or feedback_ids[:1],
            ),
        ]
        existing_rule_ids = {r.id for r in memory_store.rules()}
        for rule in demo_rules:
            if rule.id not in existing_rule_ids:
                proposal = gov.propose(rule, operation="create", feedback_ids=rule.source_feedback_ids)
                gov.approve(proposal.proposal_id, proposal.proposal_hash, actor="synthetic-demo")


def load_demo(
    memory_store: MemoryStore,
    gov: Governance,
    studio_store: StudioStore,
    *,
    scenario: str = "standard",
) -> dict:
    _ensure_demo_memory(memory_store, gov)
    doc = studio_store.add_document(DocumentInput(
        title="双视角传输 · 引言草稿（合成示例）",
        text=DEMO_TEXT,
        kind="manuscript",
    ))
    ref = studio_store.add_document(DocumentInput(
        title="对比设置说明（合成参考材料）",
        text=DEMO_REFERENCE,
        kind="reference",
    ))
    goal = ("【返工流程演示】" + DEMO_GOAL) if scenario == "rework" else DEMO_GOAL
    return {
        "scenario": scenario,
        "offline_demo": True,
        "document": {"id": doc.id, "title": doc.title, "text": doc.text},
        "reference_id": ref.id,
        "request": {
            "document_id": doc.id,
            "reference_ids": [ref.id],
            "feedback_ids": [],
            "paper_id": "demo-paper",
            "section": "Introduction",
            "task": "revise",
            "provider": "demo",
            "consent_to_remote": False,
            "max_rounds": 2,
            "goal": goal,
        },
    }
