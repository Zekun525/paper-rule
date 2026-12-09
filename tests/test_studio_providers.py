"""Contract tests for Responses JSON Schema adapters, env config privacy, and live eval harness."""

import importlib.util
import json
from pathlib import Path

import httpx
import pytest

from paperrule.governance.service import Governance
from paperrule.persistence.store import MemoryStore
from paperrule.studio.context import packet
from paperrule.studio.demo import load_demo
from paperrule.studio.models import Draft, StudioError, TeamRequest
from paperrule.studio.providers import (
    STAGES,
    DemoExperts,
    ExpertResult,
    ResponsesExperts,
    strict_schema,
    studio_provider_status,
    validate_base_url,
)
from paperrule.studio.runtime import TeamService
from paperrule.studio.storage import StudioStore


@pytest.mark.parametrize("stage", list(STAGES))
def test_strict_json_schema_contract_for_all_stages(stage):
    schema = strict_schema(STAGES[stage][1].model_json_schema())

    def walk(node):
        if isinstance(node, dict):
            assert "default" not in node
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)


def test_validate_base_url_enforces_https_unless_loopback_enabled():
    assert validate_base_url("https://api.example.invalid/v1/") == "https://api.example.invalid/v1"
    with pytest.raises(StudioError, match="provider_requires_https"):
        validate_base_url("http://remote.example.invalid/v1", allow_local=True)
    with pytest.raises(StudioError, match="provider_requires_https"):
        validate_base_url("http://127.0.0.1:8080/v1", allow_local=False)
    assert validate_base_url("http://127.0.0.1:8080/v1", allow_local=True) == "http://127.0.0.1:8080/v1"


def test_responses_uses_unified_and_legacy_role_models(monkeypatch, tmp_path):
    mem = MemoryStore(tmp_path / "memory")
    mem.initialize()
    studio = StudioStore(tmp_path / "studio.sqlite3")
    sample = load_demo(mem, Governance(mem), studio)
    service = TeamService(mem, studio)
    state = service.run(service.create(TeamRequest(**sample["request"])).id)

    secret = "sk-synthetic-secret-value"
    monkeypatch.setenv("PAPERRULE_API_KEY", secret)
    monkeypatch.setenv("PAPERRULE_MODEL", "shared-model")
    monkeypatch.setenv("PAPERRULE_MODEL_WRITER", "writer-model")

    status = studio_provider_status()
    assert status["real_provider_configured"] is True
    assert status["role_models"] == {"writer": "writer-model"}
    assert secret not in json.dumps(status)

    data = state.rounds[0]["draft"]

    def handler(request):
        body = json.loads(request.content)
        assert body["model"] == "writer-model"
        assert body["store"] is False
        assert body["text"]["format"]["type"] == "json_schema"
        assert body["text"]["format"]["strict"] is True
        assert "你是写作专家" in body["instructions"]
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(data)}]}],
                "usage": {"input_tokens": 310, "output_tokens": 145},
            },
        )

    result = ResponsesExperts(httpx.Client(transport=httpx.MockTransport(handler))).complete(
        "write",
        packet(state, "write"),
    )
    assert result.model == "writer-model"
    assert result.input_tokens == 310
    assert result.output_tokens == 145


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (429, {}, "provider_http_429"),
        (200, {"status": "incomplete"}, "provider_incomplete"),
        (200, {"status": "completed", "output": []}, "expert_invalid_output"),
    ],
)
def test_responses_errors_surface_explicitly(monkeypatch, status, body, expected):
    monkeypatch.setenv("PAPERRULE_API_KEY", "test-key")
    monkeypatch.setenv("PAPERRULE_MODEL", "test-model")
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body)))
    with pytest.raises(StudioError, match=expected):
        ResponsesExperts(client).complete("route", {})


def test_live_comparison_contract_without_network(monkeypatch, tmp_path):
    eval_path = Path(__file__).resolve().parents[1] / "evals" / "team_live.py"
    spec = importlib.util.spec_from_file_location("team_live_contract", eval_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    seen = []

    def fake(self, stage, context):
        seen.append(stage)
        if stage == "single":
            assert "references" in context and "rules" in context
            patch = {
                "line": 1,
                "before": context["original"][0]["text"],
                "after": "多视角传输需要考虑两路编码开销。",
                "issue_ids": ["single"],
                "rationale": "协议测试",
            }
            return ExpertResult(Draft(summary="fixture", patches=[patch], author_questions=[]), "mock", 20, 12)
        return DemoExperts().complete(stage, context)

    monkeypatch.setattr(ResponsesExperts, "complete", fake)
    case = json.loads(module.DATA.read_text(encoding="utf-8"))[0]
    result = module.execute_case(case, tmp_path / "eval-case")
    assert result["baseline"]["status"] == "completed"
    assert result["team"]["status"] == "awaiting_author"
    assert seen[0] == "single" and len(seen) == 7
