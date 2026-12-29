from __future__ import annotations

import json
import httpx
import pytest

from app.agents.blackboard import SwarmBlackboard
from app.agents.swarm import (
    BugDetectionAgent,
    CodeAnalysisAgent,
    ContributionRecommendationAgent,
    ResponseSynthesisAgent,
)
from app.ai import (
    AIProviderError,
    GeminiProvider,
    IrysAdapter,
    LocalHeuristicProvider,
    OpenAICompatibleProvider,
    generate_structured,
    get_ai_provider,
    get_integration_status,
)
from app.config import get_settings
from app.schemas.models import (
    ChatLLMOutput,
    ExplainLLMOutput,
    FileContentResponse,
    GitHubIssue,
    RepoMetadata,
    TreeNode,
)


def _reset_settings(monkeypatch, **env):
    for key in (
        "AI_PROVIDER",
        "AI_API_KEY",
        "AI_BASE_URL",
        "AI_MODEL",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "IRYS_API_KEY",
        "IRYS_API_BASE_URL",
        "IRYS_MODEL",
        "IRYS_PROTOCOL_VERIFIED",
    ):
        monkeypatch.delenv(key, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()


def test_provider_selection_and_missing_keys(monkeypatch):
    try:
        _reset_settings(monkeypatch, AI_PROVIDER="local")
        assert isinstance(get_ai_provider(), LocalHeuristicProvider)

        # Missing API key falls back safely to LocalHeuristicProvider
        _reset_settings(monkeypatch, AI_PROVIDER="openai_compatible", AI_API_KEY="")
        assert isinstance(get_ai_provider(), LocalHeuristicProvider)

        _reset_settings(monkeypatch, AI_PROVIDER="openai_compatible", AI_API_KEY="test-key")
        assert isinstance(get_ai_provider(), OpenAICompatibleProvider)

        _reset_settings(monkeypatch, AI_PROVIDER="gemini", GEMINI_API_KEY="")
        assert isinstance(get_ai_provider(), LocalHeuristicProvider)

        _reset_settings(monkeypatch, AI_PROVIDER="gemini", GEMINI_API_KEY="gem-key")
        assert isinstance(get_ai_provider(), GeminiProvider)

        _reset_settings(monkeypatch, AI_PROVIDER="irys")
        assert isinstance(get_ai_provider(), IrysAdapter)
        status = get_integration_status()
        assert status.irys_api_status == "integration_pending"
        assert status.structured_outputs_enabled is True
        assert "ExplainLLMOutput" in status.structured_schemas
        assert "BugScanLLMOutput" in status.structured_schemas
        assert "ChatLLMOutput" in status.structured_schemas
        assert "ContributionLLMOutput" in status.structured_schemas
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_irys_adapter_never_invents_endpoints():
    empty = IrysAdapter("", "", "")
    res = await generate_structured(ExplainLLMOutput, "sys", "usr", provider=empty)
    assert res.is_ai_generated is False
    assert res.provider_used == "local"
    assert res.error_code == "unconfigured"
    assert "pending" in (res.fallback_reason or "").lower()

    unverified = IrysAdapter("key", "https://example.invalid", "model", protocol_verified=False)
    res2 = await generate_structured(ExplainLLMOutput, "sys", "usr", provider=unverified)
    assert res2.is_ai_generated is False
    assert res2.error_code == "unverified"

    claimed_verified = IrysAdapter("key", "https://example.invalid", "model", protocol_verified=True)
    with pytest.raises(AIProviderError) as exc:
        await claimed_verified.generate("sys", "usr")
    assert exc.value.code == "unverified"


@pytest.mark.asyncio
async def test_retry_on_transient_503_then_success():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] < 2:
            return httpx.Response(503, text="temporarily busy")
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "purpose": "Parses config",
                                    "summary": "Loads env vars safely.",
                                    "execution_flow": ["Load .env", "Return Settings"],
                                    "tips": ["Keep keys server-side"],
                                    "referenced_symbols": ["Settings"],
                                }
                            )
                        }
                    }
                ]
            },
        )

    provider = OpenAICompatibleProvider(
        api_key="k",
        base_url="https://api.example.invalid/v1",
        model="m",
        max_retries=2,
        backoff_seconds=0.01,
        transport=httpx.MockTransport(handler),
    )
    res = await generate_structured(ExplainLLMOutput, "sys", "usr", provider=provider)
    assert calls["count"] == 2
    assert res.is_ai_generated is True
    assert res.provider_used == "openai_compatible"
    assert res.attempts == 2
    assert res.data is not None and res.data.purpose == "Parses config"


@pytest.mark.asyncio
async def test_no_retry_on_401_auth_failure():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(401, text="invalid api key")

    provider = OpenAICompatibleProvider(
        api_key="bad",
        base_url="https://api.example.invalid/v1",
        model="m",
        max_retries=3,
        backoff_seconds=0.01,
        transport=httpx.MockTransport(handler),
    )
    res = await generate_structured(ExplainLLMOutput, "sys", "usr", provider=provider)
    assert calls["count"] == 1
    assert res.is_ai_generated is False
    assert res.error_code == "auth_failed"
    assert res.provider_used == "local"


@pytest.mark.asyncio
async def test_timeout_retries_then_graceful_fallback():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        raise httpx.ReadTimeout("timed out")

    provider = GeminiProvider(
        api_key="k",
        model="gemini-2.0-flash",
        timeout_seconds=0.5,
        max_retries=1,
        backoff_seconds=0.01,
        transport=httpx.MockTransport(handler),
    )
    res = await generate_structured(ChatLLMOutput, "sys", "usr", provider=provider)
    assert calls["count"] == 2
    assert res.is_ai_generated is False
    assert res.error_code == "timeout"
    assert res.provider_used == "local"


@pytest.mark.asyncio
async def test_malformed_json_and_schema_mismatch_fallback():
    # 1. Non-JSON text
    def bad_json(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "Here is plain prose, not JSON"}}]})

    p1 = OpenAICompatibleProvider(
        api_key="k",
        base_url="https://api.example.invalid/v1",
        model="m",
        max_retries=0,
        transport=httpx.MockTransport(bad_json),
    )
    r1 = await generate_structured(ExplainLLMOutput, "sys", "usr", provider=p1)
    assert r1.is_ai_generated is False
    assert r1.error_code == "malformed_response"

    # 2. Valid JSON missing required fields for ExplainLLMOutput
    def bad_schema(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"wrong": 123})}}]})

    p2 = OpenAICompatibleProvider(
        api_key="k",
        base_url="https://api.example.invalid/v1",
        model="m",
        max_retries=0,
        transport=httpx.MockTransport(bad_schema),
    )
    r2 = await generate_structured(ExplainLLMOutput, "sys", "usr", provider=p2)
    assert r2.is_ai_generated is False
    assert r2.error_code == "malformed_response"
    assert "ExplainLLMOutput" in (r2.fallback_reason or "")


@pytest.mark.asyncio
async def test_agents_ground_citations_and_clip_line_numbers(tmp_path, monkeypatch):
    monkeypatch.setenv("BLACKBOARD_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        bb = SwarmBlackboard("acme/demo")
        file_obj = FileContentResponse(
            repo_key="acme/demo",
            path="src/app.py",
            name="app.py",
            sha="abcdef1234",
            size=120,
            language="python",
            content="def run(x):\n    return x * 2\n",
            html_url="https://github.com/acme/demo/blob/main/src/app.py",
            lines=2,
            functions=["run"],
        )

        # Bug agent clamps out-of-range line numbers and attaches real line snippet
        def bug_handler(request: httpx.Request) -> httpx.Response:
            payload = {
                "findings": [
                    {
                        "severity": "low",
                        "category": "Input Validation",
                        "title": "No type check on x",
                        "line_start": 999,
                        "explanation": "Multiplying sequences repeats them.",
                        "suggestion": "Validate numeric input.",
                    }
                ]
            }
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

        bug_provider = OpenAICompatibleProvider(
            api_key="k", base_url="https://api.example.invalid/v1", model="m", max_retries=0,
            transport=httpx.MockTransport(bug_handler),
        )
        findings, cached, prov, _ = await BugDetectionAgent().run(bb, file_obj, provider=bug_provider)
        assert not cached and prov == "openai_compatible"
        assert findings[0].line_start == 2
        assert findings[0].snippet == "return x * 2"
        assert findings[0].verification_status == "ai_suggestion"

        # Chat agent strips hallucinated file paths not in fetched_files
        def chat_handler(request: httpx.Request) -> httpx.Response:
            payload = {
                "reply": "Use `src/app.py` to double values.",
                "cited_files": [
                    {"file_path": "src/app.py", "reason": "Defines run()", "line_hint": 1},
                    {"file_path": "src/does_not_exist.py", "reason": "Hallucinated"},
                ],
                "code_example": "run(2)",
            }
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

        chat_provider = OpenAICompatibleProvider(
            api_key="k", base_url="https://api.example.invalid/v1", model="m", max_retries=0,
            transport=httpx.MockTransport(chat_handler),
        )
        meta = RepoMetadata(
            repo_key="acme/demo", owner="acme", name="demo", full_name="acme/demo",
            url="https://github.com/acme/demo", language="Python",
        )
        reply, sources, code_ex, prov_c, verif, _, _ = await ResponseSynthesisAgent().run(
            bb, meta, "How does run work?", [file_obj], [], provider=chat_provider
        )
        assert prov_c == "openai_compatible" and verif == "ai_suggestion"
        assert [s.file_path for s in sources] == ["src/app.py"]
        assert code_ex == "run(2)"

        # Contribution agent strips hallucinated target_files not in real tree
        def contrib_handler(request: httpx.Request) -> httpx.Response:
            payload = {
                "recommendations": [
                    {
                        "title": "Add unit tests for run()",
                        "category": "Testing",
                        "difficulty": "beginner",
                        "impact": "high",
                        "rationale": "No tests exist yet.",
                        "target_files": ["src/app.py", "ghost/fake.py"],
                    }
                ],
                "roadmap": [],
            }
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

        contrib_provider = OpenAICompatibleProvider(
            api_key="k", base_url="https://api.example.invalid/v1", model="m", max_retries=0,
            transport=httpx.MockTransport(contrib_handler),
        )
        ideas, roadmap, prov_r, _ = await ContributionRecommendationAgent().run(
            bb, meta, [TreeNode(path="src/app.py", name="app.py", type="blob")], [
                GitHubIssue(number=1, title="Add tests", state="open", html_url="https://github.com/acme/demo/issues/1")
            ],
            provider=contrib_provider,
        )
        assert prov_r == "openai_compatible"
        assert ideas[0].target_files == ["src/app.py"]
        assert len(roadmap) >= 1  # Falls back cleanly to local roadmap when LLM roadmap is empty

        # CodeAnalysisAgent caches & returns AI output cleanly
        def exp_handler(request: httpx.Request) -> httpx.Response:
            payload = {
                "purpose": "Doubles input values.",
                "summary": "Defines run(x).",
                "execution_flow": ["Accept x", "Return x * 2"],
                "tips": ["Check types"],
                "referenced_symbols": ["run"],
            }
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

        exp_provider = OpenAICompatibleProvider(
            api_key="k", base_url="https://api.example.invalid/v1", model="m", max_retries=0,
            transport=httpx.MockTransport(exp_handler),
        )
        exp_res, exp_prov, exp_cached, _ = await CodeAnalysisAgent().run(
            bb, file_obj, "beginner", provider=exp_provider
        )
        assert not exp_cached and exp_prov == "openai_compatible"
        assert exp_res["verification_status"] == "ai_suggestion"
    finally:
        get_settings.cache_clear()
