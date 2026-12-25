"""OpenRouter reports cost in USD-denominated credits; no live requests."""
from __future__ import annotations

import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from genesis_agent import brain, budget, headless

_MISSING = object()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(("provider", "cost", "expected"), [
    ("openrouter", 0, 0), ("openrouter", 0.012345, 0.012345),
    ("openrouter", _MISSING, None), ("openrouter", None, None),
    ("openrouter", -1, None), ("openrouter", True, None),
    ("openrouter", "0.01", None), ("openrouter", float("nan"), None),
    ("openrouter", float("inf"), None), ("openrouter", 10**400, None),
    ("groq", 0.012345, None), ("openrouter-gateway", 0.012345, None),
])
def test_provider_cost_reaches_budget_and_headless(monkeypatch, tmp_path, stream, provider, cost, expected):
    gateway = provider == "openrouter-gateway"
    if gateway:
        provider = "openrouter"
    key_var = {"openrouter": "OPENROUTER_API_KEY", "groq": "GROQ_API_KEY"}[provider]
    url = {"openrouter": "https://openrouter.ai/api/v1", "groq": "https://api.groq.com/openai/v1"}[provider]
    monkeypatch.setattr(brain, "_load_chain", lambda: [
        {"provider": provider, "model": "fixture", "size_b": 120, "supports_tools": True}])
    monkeypatch.setattr(brain, "ENV_FILES", ())
    monkeypatch.setattr("genesis_agent.paths.ENV_FILES", ())
    monkeypatch.setattr(brain, "_EXHAUSTED", {})
    monkeypatch.setattr(brain, "_KEY_429_MODELS", {})
    monkeypatch.setattr(brain, "_local_available", lambda m: False)
    monkeypatch.setattr("genesis_agent.provider_stats.deprioritize_flaky", lambda c: c)
    monkeypatch.delenv("GENESIS_MODEL_GATEWAY", raising=False)
    if gateway:
        monkeypatch.setenv("GENESIS_MODEL_GATEWAY", "https://fixture.invalid")
        url = "https://fixture.invalid/openrouter"
    monkeypatch.setenv(key_var, "synthetic-test-key")
    log = tmp_path / "usage.jsonl"
    monkeypatch.setattr(budget, "LOG_PATH", log)
    usage = {"prompt_tokens": 12, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 3}}
    if cost is not _MISSING:
        usage["cost"] = cost
    calls = []

    def reply(request_url, **kwargs):
        calls.append(request_url)
        assert request_url == url + "/chat/completions"
        if stream:
            chunks = [
                {"choices": [{"index": 0, "delta": {"content": "ok"}, "finish_reason": "stop"}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": usage},
            ]
            return brain._sse_reply([*("data: " + json.dumps(c) for c in chunks), "data: [DONE]"], kwargs["write"])
        body = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": usage}
        return SimpleNamespace(status_code=200, json=lambda: body, text="ok")

    monkeypatch.setattr(brain, "_post_with_deadline", reply)
    monkeypatch.setattr(brain, "_post_stream_with_deadline", reply)
    with brain.stream_deltas(lambda *_: None) if stream else nullcontext():
        result = brain.Brain(use_local=False).complete([{"role": "user", "content": "hello"}])
    assert result.raw_text == "ok" and len(calls) == 1
    entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 1 and entries[0]["provider"] == provider
    assert entries[0]["prompt_tokens"] == 12 and entries[0]["cached_read_tokens"] == 3
    assert entries[0].get("cost_usd") == expected
    assert ("cost_usd" in entries[0]) == (expected is not None)
    _, totals, amount, coverage = headless._models_and_usage(entries, (0, 0))
    assert totals["input_tokens"] == 12 and totals["output_tokens"] == 7
    assert amount == expected
    assert coverage == {"recorded_entries": 1, "with_cost": int(expected is not None),
                        "without_cost": int(expected is None)}
