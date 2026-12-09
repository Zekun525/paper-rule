"""Role-isolated Responses API adapter and deterministic offline demonstration fixture."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ValidationError

from paperrule.review.check import extract_avoid_phrase

from .models import Draft, EditPlan, EvidenceReview, Review, Route, StudioError, Verdict
from .prompts import COMMON, PROMPTS

STAGES = {
    "route": ("editor", Route),
    "review": ("reviewer", Review),
    "evidence": ("evidence", EvidenceReview),
    "plan": ("editor", EditPlan),
    "write": ("writer", Draft),
    "verify": ("verifier", Verdict),
    "single": ("writer", Draft),
}


@dataclass
class ExpertResult:
    value: BaseModel
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None


class ExpertProvider(Protocol):
    def complete(self, stage: str, context: dict[str, Any]) -> ExpertResult: ...


def validate_base_url(value: str, allow_local: bool = False) -> str:
    parts = urlsplit(value)
    if parts.username or parts.password or parts.query or parts.fragment or not parts.hostname:
        raise StudioError("invalid_provider_url")
    loopback = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if parts.scheme != "https" and not (allow_local and loopback and parts.scheme == "http"):
        raise StudioError("provider_requires_https")
    return value.rstrip("/")


def _api_key() -> str:
    return (
        os.environ.get("PAPERRULE_API_KEY")
        or os.environ.get("PRA_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    )


def _default_model() -> str:
    return os.environ.get("PAPERRULE_MODEL") or os.environ.get("PRA_MODEL") or ""


def _role_model(role: str) -> str:
    suffix = role.upper()
    return (
        os.environ.get(f"PAPERRULE_MODEL_{suffix}")
        or os.environ.get(f"PRA_MODEL_{suffix}")
        or _default_model()
    )


def _base_url() -> str:
    return (
        os.environ.get("PAPERRULE_BASE_URL")
        or os.environ.get("PRA_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or "https://api.openai.com/v1"
    )


def _allow_local() -> bool:
    return (
        os.environ.get("PAPERRULE_ALLOW_LOCAL_LLM") == "1"
        or os.environ.get("PRA_ALLOW_LOCAL_LLM") == "1"
    )


def studio_provider_status() -> dict[str, Any]:
    """Expose non-secret configuration state without leaking keys or variable values."""
    roles = ("editor", "reviewer", "evidence", "writer", "verifier")
    role_models = {}
    for role in roles:
        override = os.environ.get(f"PAPERRULE_MODEL_{role.upper()}") or os.environ.get(
            f"PRA_MODEL_{role.upper()}"
        )
        if override:
            role_models[role] = override
    default_model = _default_model()
    configured = bool(_api_key() and (default_model or all(_role_model(r) for r in roles)))
    try:
        host = urlsplit(validate_base_url(_base_url(), _allow_local())).netloc
    except StudioError:
        host = "invalid-url"
    return {
        "real_provider_configured": configured,
        "default_model": default_model,
        "role_models": role_models,
        "base_url_host": host,
        "api_protocol": "responses_json_schema",
    }


def strict_schema(schema: dict) -> dict:
    """Make every object field required for native Responses JSON Schema structured output."""
    schema = json.loads(json.dumps(schema))

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            node.pop("default", None)
            if node.get("type") == "object":
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return schema


class ResponsesExperts:
    """One independent Responses API call per specialist turn; model choice can vary per role."""

    def __init__(self, client: httpx.Client | None = None):
        self.client = client

    def complete(self, stage: str, context: dict[str, Any]) -> ExpertResult:
        role, schema = STAGES[stage]
        model = _role_model(role)
        key = _api_key()
        if not model or not key:
            raise StudioError("provider_not_configured")
        base = validate_base_url(_base_url(), _allow_local())
        body = {
            "model": model,
            "instructions": COMMON + PROMPTS[stage],
            "input": [{"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": f"paperrule_{stage}",
                    "schema": strict_schema(schema.model_json_schema()),
                    "strict": True,
                }
            },
            "max_output_tokens": 6000,
            "store": False,
        }
        client = self.client or httpx.Client(
            timeout=httpx.Timeout(90, connect=15),
            follow_redirects=False,
        )
        try:
            response = client.post(
                base + "/responses",
                json=body,
                headers={"Authorization": f"Bearer {key}"},
            )
            if response.status_code >= 300:
                raise StudioError(f"provider_http_{response.status_code}")
            data = response.json()
            if data.get("status") != "completed":
                raise StudioError("provider_incomplete")
            text = "".join(
                part.get("text", "")
                for item in data.get("output", [])
                if item.get("type") == "message"
                for part in item.get("content", [])
                if part.get("type") == "output_text"
            )
            value = schema.model_validate_json(text)
            usage = data.get("usage") or {}
            return ExpertResult(value, model, usage.get("input_tokens"), usage.get("output_tokens"))
        except httpx.HTTPError as exc:
            raise StudioError("provider_network_error") from exc
        except (ValueError, TypeError, AttributeError, ValidationError) as exc:
            raise StudioError("expert_invalid_output") from exc
        finally:
            if self.client is None:
                client.close()


class DemoExperts:
    """Deterministic offline fixture demonstrating orchestration and approved rule reuse.

    This fixture matches preset demonstration sentences and active `avoid:` rules only;
    it is not a language model and does not evaluate general semantic writing quality.
    """

    def complete(self, stage: str, context: dict[str, Any]) -> ExpertResult:
        value = getattr(self, stage)(context)
        return ExpertResult(STAGES[stage][1].model_validate(value), "offline-fixture")

    def route(self, c: dict[str, Any]) -> dict[str, Any]:
        use = bool(c["available_materials"]) and c["task"] != "polish"
        return {
            "objective": c["goal"],
            "use_evidence": use,
            "evidence_query": "多视角 辅助视角 传输开销 现有研究 比较 证据",
            "reason": (
                "原稿涉及现有工作和全称判断，需要对照提供的本地材料。"
                if use
                else "本任务聚焦原稿表达或未提供额外材料，不调用文献专家。"
            ),
            "focus": ["动机是否具体", "研究边界是否清楚", "论断是否有依据"],
        }

    @staticmethod
    def issue(
        line: dict[str, Any],
        kind: str,
        title: str,
        explanation: str,
        suggestion: str,
        expert: str = "reviewer",
        evidence_ids: list[str] | None = None,
        rule_ids: list[str] | None = None,
        quote: str | None = None,
        priority: str = "major",
    ) -> dict[str, Any]:
        return {
            "id": "assigned-by-runtime",
            "expert": expert,
            "kind": kind,
            "priority": priority,
            "line": line["line"],
            "quote": quote or line["text"],
            "title": title,
            "explanation": explanation,
            "suggestion": suggestion,
            "rule_ids": rule_ids or [],
            "evidence_ids": evidence_ids or [],
        }

    def review(self, c: dict[str, Any]) -> dict[str, Any]:
        issues: list[dict[str, Any]] = []
        rules = c.get("rules", [])
        rule_ids = [r["id"] for r in rules]
        motivation_rule = ["demo-motivation"] if "demo-motivation" in rule_ids else (rule_ids[:1] if rule_ids else [])
        claim_rule = ["demo-claims"] if "demo-claims" in rule_ids else (rule_ids[-1:] if rule_ids else [])
        covered: set[tuple[int, str]] = set()
        for line in c["original"]:
            text = line["text"]
            if "受到了广泛关注，具有重要意义" in text:
                rid = motivation_rule
                issues.append(self.issue(
                    line, "motivation", "开头没有交代实际矛盾",
                    "读者知道这个方向热门，但还不知道为什么需要本文的双编码器设置。",
                    "从文稿已有的主视角与辅助视角编码设置切入，说明双方传输开销需要一起考虑。",
                    rule_ids=rid,
                ))
                for item in rid:
                    covered.add((line["line"], item))
            if "现有研究均未考虑" in text and c["task"] != "polish":
                issues.append(self.issue(
                    line, "claim", "相关工作被概括得过满",
                    "“均未考虑”是覆盖所有工作的判断，当前文稿未给出对应证据。",
                    "只陈述本文采用的设置，不替全部已有工作下结论。",
                ))
            if "在所有情况下均优于" in text:
                rid = claim_rule
                issues.append(self.issue(
                    line, "claim", "优越性超出了当前证据",
                    "原句声称在所有条件下占优，但这一段没有给出实验或定理依据。",
                    "改成本文实际讨论的问题，不预先宣布比较结果。",
                    rule_ids=rid,
                ))
                for item in rid:
                    covered.add((line["line"], item))
        # Honor approved deterministic `avoid: <phrase>` rules stored in MemoryStore.
        for rule in rules:
            phrase = extract_avoid_phrase(rule.get("statement", ""), rule.get("pattern", ""))
            if not phrase:
                continue
            pattern = re.compile(re.escape(phrase), re.IGNORECASE)
            for line in c["original"]:
                if (line["line"], rule["id"]) in covered:
                    continue
                match = pattern.search(line["text"])
                if not match:
                    continue
                if "在所有情况下均优于" in line["text"] and rule["id"] == "demo-claims":
                    continue
                issues.append(self.issue(
                    line,
                    "claim",
                    rule["title"],
                    f"命中已批准规则 {rule['id']}（v{rule.get('version', 1)}）约束词句「{match.group(0)}」：{rule['statement']}",
                    f"移除或改写「{match.group(0)}」，并补充对应论证或来源。",
                    rule_ids=[rule["id"]],
                    quote=match.group(0),
                    priority="major" if rule.get("severity") in {"must", "error"} else "minor",
                ))
                covered.add((line["line"], rule["id"]))
        return {"summary": f"提出 {len(issues)} 条修改意见。", "issues": issues}

    def evidence(self, c: dict[str, Any]) -> dict[str, Any]:
        issues = []
        for line in c["original"]:
            if "现有研究均未考虑" in line["text"] and c["evidence"]:
                issues.append(self.issue(
                    line, "citation", "比较结论缺少同条件证据",
                    "给定材料指出需要区分辅助信息的获得方式，不能直接推出所有工作都忽略其开销。",
                    "将比较改为本文的研究设置：主、辅两路均通过受限码率传输。",
                    "evidence",
                    [c["evidence"][0]["evidence_id"]],
                ))
        return {
            "summary": "核对了提供的材料，比较结论需要收窄。" if issues else "没有发现需处理的比较表述。",
            "issues": issues,
            "missing_evidence": ["支持全条件性能占优的定理或实验。"] if issues else [],
        }

    def plan(self, c: dict[str, Any]) -> dict[str, Any]:
        evidence_lines = {i["line"] for i in c["issues"] if i["expert"] == "evidence"}
        decisions = []
        for item in c["issues"]:
            duplicate = (
                item["expert"] == "reviewer"
                and item["kind"] == "claim"
                and item["line"] in evidence_lines
            )
            decisions.append({
                "issue_id": item["id"],
                "action": "dismiss" if duplicate else "address",
                "reason": (
                    "与文献专家意见同位置同目标，合并处理，避免重复改写。"
                    if duplicate
                    else "在原有研究设置内修改，不补造研究结论。"
                ),
            })
        return {
            "summary": "先说清研究问题，再收窄比较表述；公式与已有数值保持原样。",
            "decisions": decisions,
            "instructions": ["同一段的问题一次合并处理。", "不要加入新实验或额外创新点。"],
        }

    def write(self, c: dict[str, Any]) -> dict[str, Any]:
        grouped: dict[int, list[dict[str, Any]]] = {}
        for issue in c["issues"]:
            grouped.setdefault(issue["line"], []).append(issue)
        rule_by_id = {r["id"]: r for r in c.get("rules", [])}
        patches = []
        for line in c["original"]:
            if line["line"] not in grouped:
                continue
            before = line["text"]
            after = before
            after = after.replace(
                "近年来，多视角图像传输受到了广泛关注，具有重要意义。",
                "多视角图像传输需要同时考虑主视角与辅助视角的编码开销。",
            )
            after = after.replace(
                "现有研究均未考虑辅助视角的传输开销。",
                "本文考虑主视角与辅助视角均通过受限码率传输的设置。",
            )
            after = after.replace(
                "显然，所提方法在所有情况下均优于现有方法。",
                "本文讨论这一设置下的码率、失真与感知质量之间的关系。",
            )
            rationale = "根据选定意见改写，使用文稿已有研究设置。"
            # Deterministic fallback for user-approved `avoid:` rules in offline mode.
            for issue in grouped[line["line"]]:
                for rid in issue.get("rule_ids", []):
                    rule = rule_by_id.get(rid)
                    if not rule:
                        continue
                    phrase = extract_avoid_phrase(rule.get("statement", ""), rule.get("pattern", ""))
                    if not phrase:
                        continue
                    regex = re.compile(re.escape(phrase), re.IGNORECASE)
                    if regex.search(after):
                        if phrase.endswith(("，", ",")):
                            after = re.sub(r"\s{2,}", " ", regex.sub("", after)).strip()
                        else:
                            placeholder = "[specific evidence needed]" if phrase.isascii() else "[请补充具体依据]"
                            after = regex.sub(placeholder, after)
                        rationale = "离线固定词句规则匹配：已标出需补充依据的表述（离线模式不自动补写科研论断）。"
            # Opt-in demonstration leaves one known issue open in round 1 so verifier triggers rework.
            if (
                "【返工流程演示】" in c["goal"]
                and not c.get("revision_feedback")
                and "在所有情况下均优于" in before
            ):
                after = before
            if after != before:
                patches.append({
                    "line": line["line"],
                    "before": before,
                    "after": after,
                    "issue_ids": [i["id"] for i in grouped[line["line"]]],
                    "rationale": rationale,
                })
        return {
            "summary": "候选稿保留研究内容，修改动机与比较表述。",
            "patches": patches,
            "author_questions": [],
        }

    def verify(self, c: dict[str, Any]) -> dict[str, Any]:
        text = "\n".join(line["text"] for line in c["candidate"])
        checks = [
            {
                "issue_id": item["id"],
                "status": "unresolved" if item["quote"] in text else "resolved",
                "reason": (
                    "问题原句仍在候选稿中。"
                    if item["quote"] in text
                    else "对应原句已按意见改写。"
                ),
            }
            for item in c["issues"]
        ]
        ok = all(item["status"] == "resolved" for item in checks)
        return {
            "summary": "已逐条复核选定意见。",
            "checks": checks,
            "factual_alerts": [],
            "next_action": "accept" if ok else "revise",
            "instructions": [] if ok else ["仍有意见未解决，请重新改写相关原句。"],
        }
