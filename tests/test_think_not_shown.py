"""Размисълът на локален модел (`<think>…</think>` в самия текст) не е
отговор (2026-12-26): влизаше в чата, в `genesis -p`, в историята и гласът го
четеше на глас, а отговор само от размисъл минаваше за готов."""
from __future__ import annotations

import json
import types

import pytest

from genesis_agent import brain as brain_mod


def _http(monkeypatch, content: str, finish: str = "stop"):
    body = {"choices": [{"message": {"content": content}, "finish_reason": finish}]}
    monkeypatch.setattr(brain_mod, "_post_with_deadline", lambda *a, **k: types.SimpleNamespace(
        status_code=200, text=json.dumps(body), headers={}, json=lambda: body))
    return brain_mod.Brain()._http("http://x/v1", "k", "m", [{"role": "user", "content": "q"}], 5)


@pytest.mark.parametrize("tag", ["think", "thinking"])
def test_leading_thinking_is_not_part_of_the_answer(monkeypatch, tag):
    assert _http(monkeypatch, f"<{tag}>\nОбмислям…\n</{tag}>\n\nГотово.") == ("Готово.", None)


@pytest.mark.parametrize("text", ["Тагът е `<think>x</think>`.", "Без размисъл",
                                  "<think>незатворен, но модел е свършил"])
def test_other_text_is_untouched(monkeypatch, text):
    assert _http(monkeypatch, text)[0] == text


@pytest.mark.parametrize("text, finish", [("<think>само размисъл</think>\n", "stop"),
                                          ("<think>отрязан размисъл", "length")])
def test_only_thinking_is_an_empty_reply(monkeypatch, text, finish):
    """→ следващият модел от веригата, не „отговор“."""
    with pytest.raises(RuntimeError, match="празен отговор"):
        _http(monkeypatch, text, finish)


def _live(*parts: str) -> tuple[str, str]:
    shown: list[str] = []
    lines = [("data: " + json.dumps({"choices": [{"delta": {"content": p}}]})).encode() for p in parts]
    reply = brain_mod._sse_reply(lines, shown.append)
    return "".join(shown), reply.json()["choices"][0]["message"]["content"]


@pytest.mark.parametrize("parts, shown", [
    (("<th", "ink>\nоб", "мислям</thi", "nk>\n", "\nГот", "ово."), "Готово."),
    (("<think>а</think>Готово.",), "Готово."),
    (("Гот", "ово."), "Готово."),
    (("<", "b>удебелено</b>"), "<b>удебелено</b>"),
    (("<th",), "<th"),
    (("Кодът: ", "<think>x</think>"), "Кодът: <think>x</think>"),
    (("<think>още мисля",), ""),
])
def test_the_live_text_hides_thinking(parts, shown):
    live, raw = _live(*parts)
    assert live == shown and raw == "".join(parts)
