"""Заявката към локалния модел се събира в истинския му контекст (2026-12-31):
дотогава от задачата и файловете оставаха последните 400 знака, при всякакъв
контекст, а Ollama мълчаливо махаше задачата."""
from __future__ import annotations

import pytest

from genesis_agent import local_context as lc
from genesis_agent.brain import Brain

TASK = "Преправи app.py: ВАЖНО " + "подробност " * 60 + "КРАЙ"
RESULT = "[Резултат]:\n"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(lc, "_known", {})
    monkeypatch.setattr(lc, "_noted", set())
    monkeypatch.setattr(lc, "_pending", [])


@pytest.fixture
def system() -> str:
    """Истинският промпт на терминала за модел на текстови тагове."""
    import genesis_terminal_agent as gta
    return gta.build_system_prompt()[0] + "\n\n" + Brain._tool_tag_prompt()


def _turn(system: str, *sizes: int, task: str = TASK) -> list[dict]:
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": task}]
    for i, n in enumerate(sizes):
        msgs += [{"role": "assistant", "content": f"[READ_FILE: f{i}.py]"},
                 {"role": "system", "content": f"{RESULT}НАЧАЛО{i} " + "x = 1\n" * (n // 6) + f"КРАЙ{i}"}]
    return msgs


def _size(msgs) -> int:
    return sum(lc._tokens(m) for m in msgs)


class _Ollama:
    """/api/ps и /api/generate; моделът се вижда чак след зареждане."""
    def __init__(self, ctx, loaded=False):
        self.ctx, self.loaded, self.loads = ctx, loaded, 0

    def get(self, url, timeout=0):
        assert url.endswith("/api/ps")
        row = {"name": "qwen3:4b", "model": "qwen3:4b", **({"context_length": self.ctx} if self.ctx else {})}
        return type("R", (), {"json": lambda _s: {"models": [row] if self.loaded else []}})()

    def post(self, url, json=None, timeout=0):
        assert url.endswith("/api/generate") and json == {"model": "qwen3:4b"}
        self.loaded, self.loads = True, self.loads + 1


def _with(monkeypatch, ollama):
    monkeypatch.setattr(lc.requests, "get", ollama.get)
    monkeypatch.setattr(lc.requests, "post", ollama.post)
    return ollama


def test_the_real_context_is_asked_once_loaded(monkeypatch):
    ollama = _with(monkeypatch, _Ollama(16384))
    assert lc.context_for("qwen3:4b", 5) == lc.context_for("qwen3:4b", 5) == 16384
    assert ollama.loads == 1 and lc.take_note() == ""


def test_a_small_context_is_told_once(monkeypatch):
    _with(monkeypatch, _Ollama(4096, loaded=True))
    lc.context_for("qwen3:4b", 5)
    lc.context_for("qwen3:4b", 5)
    assert "4096" in (note := lc.take_note()) and "OLLAMA_CONTEXT_LENGTH" in note and lc.take_note() == ""


@pytest.mark.parametrize("ollama", [None, _Ollama(0)])
def test_an_unknown_context_is_the_default_and_claims_nothing(monkeypatch, ollama):
    if ollama:      # стара Ollama без context_length; None — не върви (conftest)
        _with(monkeypatch, ollama)
    assert lc.context_for("qwen3:4b", 5) == lc.context_for("qwen3:4b", 5) == lc.DEFAULT_CONTEXT
    assert lc.take_note() == "" and (not ollama or ollama.loads == 1)


def test_nothing_is_cut_when_it_fits(system):
    msgs = _turn(system, 6000, 6000, 300)
    assert lc.fit(msgs, 16384) == msgs


def test_the_last_call_stays_with_its_result(system):
    out = lc.fit(_turn(system, 8000), 4096)
    assert [m["role"] for m in out] == ["system", "user", "assistant", "system"]
    native = [{"role": "system", "content": system}, {"role": "user", "content": TASK},
              {"role": "assistant", "content": "", "tool_calls": [{"id": "1", "function": {"name": "A"}}]},
              {"role": "tool", "tool_call_id": "1", "content": "y" * 20000}]
    assert [m["role"] for m in lc.fit(native, 4096)] == ["system", "user", "assistant", "tool"]


@pytest.mark.parametrize("ctx", [4096, 6000, 8192, 16384])
def test_the_task_and_the_last_result_survive(system, ctx):
    msgs = _turn(system, *[8000] * 12)
    before = [dict(m) for m in msgs]
    out = lc.fit(msgs, ctx)
    assert msgs == before and _size(out) <= ctx - min(2048, ctx // 5)
    assert {"role": "user", "content": TASK} in out
    assert "НАЧАЛО11" in out[-1]["content"] and "КРАЙ11" in out[-1]["content"]
    assert out[0]["role"] == "system" and "[EDIT_FILE:" in out[0]["content"]


def test_old_results_go_before_the_new_one(system):
    out = lc.fit(_turn(system, 8000, 8000, 8000), 8192)
    assert len(out[-1]["content"]) > 7000 and len(out[3]["content"]) < 700


def test_short_instructions_keep_what_is_the_operators(system):
    own = system.replace("\nTOOLS — emit", "\n## ИНСТРУКЦИИ НА ПРОЕКТА\nпиши на 2 интервала\n\nTOOLS — emit")
    short = lc.short_instructions(own)
    assert len(short) < len(own) / 3 and "пиши на 2 интервала" in short and "## СРЕДАТА" in short
    for tag in ("READ_FILE", "WRITE_FILE", "EDIT_FILE", "RUN_CMD", "SEARCH_CODE", "ASK_USER", "END_WRITE"):
        assert f"[{tag}" in short
    assert lc.short_instructions("Моят промпт." + own) == "Моят промпт." + own


def test_a_task_longer_than_the_context_keeps_both_ends(system):
    out = lc.fit(_turn(system, 600, task="НАЧАЛО " + "много думи " * 3000 + "КРАЙ"), 4096)
    task = next(m["content"] for m in out if m["role"] == "user")
    assert task.startswith("НАЧАЛО") and task.endswith("КРАЙ") and _size(out) < 4096


def test_a_native_result_never_stays_without_its_call(system):
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": "x"}]
    for i in range(10):
        msgs += [{"role": "assistant", "content": "", "tool_calls": [{"id": str(i), "function": {"name": "A"}}]},
                 {"role": "tool", "tool_call_id": str(i), "content": "y" * 5000}]
    out = lc.fit(msgs, 4096)
    calls = {c["id"] for m in out for c in m.get("tool_calls") or []}
    assert all(m["tool_call_id"] in calls for m in out if m["role"] == "tool")


def test_the_brain_sends_the_fitted_request(monkeypatch, system):
    _with(monkeypatch, _Ollama(16384))
    sent = []
    monkeypatch.setattr(Brain, "_http", lambda self, b, k, m, messages, *a, **kw: sent.append(messages) or ("да", None))
    brain = Brain.__new__(Brain)
    brain.local = {"provider": "ollama_local", "model": "qwen3:4b"}
    msgs = _turn(system, 6000, 100)
    brain._call(brain.local["provider"], brain.local["model"], msgs)
    assert sent == [msgs]
