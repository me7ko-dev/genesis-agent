"""Строгият безплатен режим в самия чат (преглед на PR #144, 2026-12-25).

Режимът беше пробван само през Brain с модел на OpenRouter. В чата стартовият
модел е на Groq: „здрасти“ минаваше по лекия път, а всяка истинска задача
връщаше „избраният модел не е потвърден безплатен вариант“ без нито една заявка.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import genesis_terminal_agent as gta
from genesis_agent import brain, free_models, paths, research, search_engines

FREE = "fixture/zero-70b:free"
TASK = [{"role": "system", "content": "s"},
        {"role": "user", "content": "Поправи грешката в src/app.py и пусни тестовете с pytest"}]


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    for key in ("GENESIS_STRICT_FREE_CLOUD", "GENESIS_LOCAL_ONLY", "GENESIS_MODEL_GATEWAY"):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / "settings.env"
    monkeypatch.setattr(paths, "ENV_FILES", (str(path),))
    return lambda text: path.write_text(text, encoding="utf-8")


@pytest.fixture
def sent(tmp_path, monkeypatch):
    """Потвърден каталог с един модел; връща моделите, до които е стигнала заявка."""
    monkeypatch.setattr(free_models, "CACHE_PATH", tmp_path / "free.json")
    monkeypatch.setattr(free_models, "_fetch_catalog", lambda: [
        {"id": FREE, "pricing": {"prompt": "0", "completion": "0"}}])
    assert free_models.refresh()[0] == 1
    monkeypatch.setattr(brain, "_dead_models", lambda: set())
    monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-only")
    monkeypatch.setattr(gta, "_CODING_MODE", False)
    calls: list[tuple[str, str]] = []

    def http(self, base_url, key, model, messages, *args, **kwargs):
        calls.append((base_url, model))
        self._last_usage = None
        return "готово", None
    monkeypatch.setattr(brain.Brain, "_http", http)
    return calls


@pytest.mark.parametrize("provider, model", [
    ("groq", "openai/gpt-oss-120b"),       # стартовият модел от config.yaml
    ("claude_cli", "sonnet"), ("anthropic", "claude-opus-5-5"),
])
def test_a_real_task_reaches_the_verified_free_model(env_file, sent, monkeypatch, provider, model):
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    monkeypatch.setattr(gta, "current_provider", provider)
    monkeypatch.setattr(gta, "current_model_id", model)
    assert gta.ask_genesis(TASK) == ("готово", None)
    assert sent == [("https://openrouter.ai/api/v1", FREE)]


def test_an_unverified_openrouter_choice_is_still_refused(env_file, sent, monkeypatch):
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    monkeypatch.setattr(gta, "current_provider", "openrouter")
    monkeypatch.setattr(gta, "current_model_id", "fixture/paid-70b")
    text, _ = gta.ask_genesis(TASK)
    assert "не е потвърден безплатен" in text and sent == []


# ── ~/.genesis/.env ─────────────────────────────────────────────────────────
def test_strict_mode_from_env_file_is_on_everywhere(env_file, monkeypatch):
    """Ред в .env, който не прави нищо, е по-лош от липсващ: човекът мисли, че
    е защитен от разход (същото като GENESIS_STRICT_AUTHORITY на 22.12)."""
    env_file("GENESIS_STRICT_FREE_CLOUD=1\n")
    assert brain.Brain().strict_free_cloud

    def paid(*args, **kwargs):
        pytest.fail("платена услуга в строг безплатен режим")
    monkeypatch.setattr(search_engines, "_key", paid)
    monkeypatch.setattr(search_engines, "FREE_ENGINES", [])
    search_engines.multi_search("q", timeout=1)
    assert research._groq_web_answer("q") == ""

    seen: dict = {}
    monkeypatch.setattr(brain.Brain, "compact_chat_history",
                        staticmethod(lambda messages, **kw: seen.update(kw) or messages))
    gta._compact_messages([])
    assert seen["preserve_on_failure"] is True


def test_the_real_environment_can_switch_the_file_setting_off(env_file, monkeypatch):
    env_file("GENESIS_STRICT_FREE_CLOUD=1\n")
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "0")
    assert not brain.Brain().strict_free_cloud


# ── списъкът от преди проверката на цените ──────────────────────────────────
@pytest.mark.parametrize("payload, expected", [
    (None, False),                                                  # не е сканирано никога
    ({"models": [{"provider": "openrouter", "model": FREE}]}, True),  # старият формат
    ({"price_validation_version": free_models._PRICE_VALIDATION_VERSION, "models": []}, False),
])
def test_only_an_outdated_free_list_is_renewed_in_the_background(tmp_path, monkeypatch, payload, expected):
    monkeypatch.setattr(free_models, "CACHE_PATH", tmp_path / "free.json")
    if payload is not None:
        free_models.CACHE_PATH.write_text(json.dumps(payload), encoding="utf-8")
    ran: list = []
    monkeypatch.setattr(free_models, "refresh", lambda: ran.append(1))
    monkeypatch.setattr(gta.threading, "Thread", lambda target, **kw: SimpleNamespace(start=target))
    gta._renew_outdated_free_list()
    assert bool(ran) is expected


@pytest.mark.parametrize("provider, model", [
    ("github", "gpt-4o"), ("llmstudio", "example-model"), ("ollama", "example-model"),
])
@pytest.mark.parametrize("setting", ["process", "file"])
@pytest.mark.parametrize("available", [True, False])
def test_strict_chat_never_dispatches_legacy_provider(
    env_file, sent, monkeypatch, provider, model, setting, available
):
    if setting == "file":
        env_file("GENESIS_STRICT_FREE_CLOUD=1\n")
    else:
        monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    if not available:
        monkeypatch.setattr(free_models, "cached", list)
    monkeypatch.setattr(gta, "current_provider", provider)
    monkeypatch.setattr(gta, "current_model_id", model)
    legacy_calls = []

    def legacy(prov, model_id, *args, **kwargs):
        legacy_calls.append((prov, model_id))
        return "legacy reply", None

    monkeypatch.setattr(gta, "_call_provider", legacy)
    text, _ = gta.ask_genesis(TASK)
    assert legacy_calls == []
    if available:
        assert text == "готово"
        assert sent == [("https://openrouter.ai/api/v1", FREE)]
    else:
        assert text.startswith("[Грешка: безплатен облак")
        assert sent == []


@pytest.mark.parametrize("provider", ["github", "llmstudio", "ollama"])
def test_ordinary_manual_legacy_route_is_unchanged(env_file, sent, monkeypatch, provider):
    env_file("GENESIS_STRICT_FREE_CLOUD=0\n")
    monkeypatch.setattr(gta, "current_provider", provider)
    monkeypatch.setattr(gta, "current_model_id", "example-model")
    legacy_calls = []

    def legacy(prov, model_id, *args, **kwargs):
        legacy_calls.append((prov, model_id))
        return "legacy reply", None

    monkeypatch.setattr(gta, "_call_provider", legacy)
    assert gta.ask_genesis(TASK) == ("legacy reply", None)
    assert legacy_calls == [(provider, "example-model")]
    assert sent == []


@pytest.mark.parametrize("provider", ["groq", "claude_cli"])
def test_strict_preflight_leaves_the_decision_to_strict_brain(env_file, monkeypatch, provider):
    env_file("GENESIS_STRICT_FREE_CLOUD=1\n")
    monkeypatch.setattr(gta, "current_provider", provider)
    probes = []
    monkeypatch.setattr(brain, "any_model_reachable", lambda: probes.append("ordinary") or True)
    from genesis_agent import claude_cli
    monkeypatch.setattr(claude_cli, "available", lambda: probes.append("claude") or True)
    assert gta._no_model_guard() is False
    assert probes == []
