"""Обикновен текст, спрял на изходния таван, минаваше за готов отговор с код 0,
а отказите на Ollama се виждаха като суров JSON (2026-12-26, e2e с фалшив Ollama)."""
from __future__ import annotations

import io
import json
import types
from collections import deque

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta
from genesis_agent import brain as brain_mod
from genesis_agent import headless


@pytest.fixture
def ask(monkeypatch, tmp_path, capsys):
    """`genesis -p` с истинския Brain, само HTTP е подменен."""
    monkeypatch.setattr(gs, "_WORKSPACE", tmp_path)
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    monkeypatch.setattr(brain_mod, "_ollama_installed", lambda: [brain_mod.LOCAL_MODEL])
    monkeypatch.setattr(gta, "count_usage", lambda *a, **k: None)

    def script(*replies: tuple[str, str]) -> dict:
        left, sent = deque(replies), []

        def post(url, *, json, **_):
            sent.append(json["messages"])
            text, finish = left.popleft()
            body = {"choices": [{"message": {"content": text}, "finish_reason": finish}]}
            return types.SimpleNamespace(status_code=200, text="{}", headers={}, json=lambda: body)
        # Локалният модел се пита поточно (2026-12-31).
        monkeypatch.setattr(brain_mod, "_post_stream_with_deadline", post)
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        code = headless.run(["обясни темата подробно", "--json", "--cwd", str(tmp_path)])
        return {**json.loads(capsys.readouterr().out), "rc": code, "sent": sent}
    return script


def test_a_cut_answer_is_continued_and_joined(ask):
    r = ask(("Първата част свършва насред ду", "length"), ("дума и край.", "stop"))
    assert (r["rc"], r["result"]) == (0, "Първата част свършва насред дума и край.")
    assert "свършва насред»" in r["sent"][1][-1]["content"]


def test_a_repeated_ending_is_not_doubled(ask):
    r = ask(("Едно две три четири пет ше", "length"), ("три четири пет шест.", "stop"))
    assert r["result"] == "Едно две три четири пет шест."


def test_an_answer_that_stays_cut_is_not_a_success(ask):
    r = ask(("Част едно и", "length"), ("част две и", "length"), ("част три и", "length"))
    assert r["rc"] == 1 and "таван" in r["error"]
    assert r["result"] == "Част едно част две част три и"


def test_a_finished_answer_is_not_continued(ask):
    r = ask(("Цял отговор.", "stop"))
    assert r["rc"] == 0 and len(r["sent"]) == 1


@pytest.mark.parametrize("error, hint", [
    ("HTTP_404: {\"error\": \"model 'm:1' not found\"}", "ollama pull m:1"),
    ("HTTP_400: the request exceeds the available context size", "OLLAMA_CONTEXT_LENGTH"),
    ("HTTP_500: model runner has unexpectedly stopped", "по-малък модел"),
    ("HTTP_500: model requires more system memory (5 GiB)", "по-малък модел"),
    ("NewConnectionError: [Errno 111] Connection refused", "ollama serve"),
    ("NewConnectionError: [WinError 10061] …", "ollama serve"),
])
def test_ollama_refusals_say_what_to_do(monkeypatch, error, hint):
    b = brain_mod.Brain()
    b.local = {"provider": "ollama_local", "model": "m:1"}

    def refuse(*a, **k):
        raise RuntimeError(error)
    monkeypatch.setattr(b, "_call", refuse)
    assert b._call_local([{"role": "user", "content": "q"}]) is None
    assert hint in b._last_local_error and error in b._last_local_error


def test_an_unknown_refusal_stays_as_it_is():
    assert brain_mod.local_error_hint("HTTP_500: нещо друго", "m") == ""


def test_a_missing_local_model_says_how_to_get_it(monkeypatch):
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    monkeypatch.setattr(brain_mod, "_ollama_installed", list)
    text = brain_mod.Brain().complete([{"role": "user", "content": "q"}]).raw_text
    assert f"ollama pull {brain_mod.LOCAL_MODEL}" in text
