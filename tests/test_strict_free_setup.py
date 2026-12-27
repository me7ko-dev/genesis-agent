"""Public setup wizard must not send unverified inference probes in strict mode."""
from __future__ import annotations

import pytest

from genesis_agent import paths
from genesis_agent import setup_wizard as sw


@pytest.mark.parametrize("setting", ["process", "file"])
@pytest.mark.parametrize("choice", ["keep", "replace", "missing", "invalid"])
def test_strict_setup_keeps_only_openrouter_prompt(setting, choice, tmp_path, monkeypatch, capsys):
    env_file = tmp_path / ".env"
    monkeypatch.setattr(paths, "ENV_FILES", (str(env_file),))
    monkeypatch.setattr(sw, "ENV_FILE", env_file)
    monkeypatch.setattr(sw, "ensure_genesis_home", lambda: None)
    for var, *_ in sw.PROVIDERS + sw.PAID_PROVIDERS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("GENESIS_STRICT_FREE_CLOUD", raising=False)
    initial = "GROQ_API_KEY=fixture-groq\nOPENAI_API_KEY=fixture-openai\nCUSTOM=preserve\n"
    if setting == "file":
        initial += "GENESIS_STRICT_FREE_CLOUD=1\n"
    else:
        monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    if choice in ("keep", "replace", "invalid"):
        initial += "OPENROUTER_API_KEY=fixture-old\n"
    env_file.write_text(initial, encoding="utf-8")
    keys = {"keep": "", "replace": "fixture-new", "missing": "", "invalid": "невалиден"}
    prompts = []
    calls = []
    def prompt_key(message):
        prompts.append(message)
        return keys[choice] if len(prompts) == 1 else ""
    def probe(*args):
        calls.append(True)
        return True, "fixture"
    monkeypatch.setattr(sw, "_prompt_key", prompt_key)
    monkeypatch.setattr(sw, "_prompt", lambda _: "n")
    monkeypatch.setattr(sw, "_test_key", probe)
    monkeypatch.setattr(sw, "_test_anthropic_key", probe)
    assert sw.run() == (0 if choice in ("keep", "replace") else 1)
    assert calls == []
    assert len(prompts) == 1 and "OpenRouter" in prompts[0]
    output = capsys.readouterr().out
    assert "без проверка" in output or "непроверен" in output
    assert "работещи доставчика" not in output
    if choice == "replace":
        saved = env_file.read_text(encoding="utf-8")
        assert "OPENROUTER_API_KEY=fixture-new" in saved
        assert "GROQ_API_KEY=fixture-groq" in saved and "OPENAI_API_KEY=fixture-openai" in saved
        assert "CUSTOM=preserve" in saved
        if setting == "file":
            assert "GENESIS_STRICT_FREE_CLOUD=1" in saved
        assert len(list(tmp_path.glob(".env.backup-*"))) == 1
    else:
        assert env_file.read_text(encoding="utf-8") == initial
        assert not list(tmp_path.glob(".env.backup-*"))


def test_strict_setup_keeps_external_key_without_copying_it(tmp_path, monkeypatch, capsys):
    env_file = tmp_path / ".env"
    monkeypatch.setattr(paths, "ENV_FILES", (str(env_file),))
    monkeypatch.setattr(sw, "ENV_FILE", env_file)
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-external")
    monkeypatch.setattr(sw, "_prompt_key", lambda _: "")
    assert sw.run() == 0
    assert not env_file.exists()
    assert "fixture-external" not in capsys.readouterr().out


def test_process_off_overrides_strict_file_and_retains_ordinary_probe(tmp_path, monkeypatch, capsys):
    env_file = tmp_path / ".env"
    env_file.write_text("GENESIS_STRICT_FREE_CLOUD=1\nOPENROUTER_API_KEY=fixture-key\n", encoding="utf-8")
    monkeypatch.setattr(paths, "ENV_FILES", (str(env_file),))
    monkeypatch.setattr(sw, "ENV_FILE", env_file)
    monkeypatch.setattr(sw, "ensure_genesis_home", lambda: None)
    for var, *_ in sw.PROVIDERS + sw.PAID_PROVIDERS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "0")
    calls = []
    def probe(base, key, model):
        calls.append((base, key, model))
        return True, "fixture"
    monkeypatch.setattr(sw, "_test_key", probe)
    monkeypatch.setattr(sw, "_prompt_key", lambda _: "")
    monkeypatch.setattr(sw, "_prompt", lambda _: "n")
    assert sw.run() == 0
    assert len(calls) == 1 and calls[0][0] == "https://openrouter.ai/api/v1"
    assert "1 работещи доставчика" in capsys.readouterr().out
