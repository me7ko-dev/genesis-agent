"""Операторът вижда думите на модела, не суровите извиквания (проба 2026-12-30)."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs

CALL = '<tool_call>\n{"name": "READ_FILE", "arguments": {"path": "a.txt"}}\n</tool_call>'


@pytest.mark.parametrize("text, shown", [
    (CALL, ""),
    (f"Ще прочета файла.\n\n{CALL}\n", "Ще прочета файла."),
    ("Записвам.\n[WRITE_FILE: a.py]\nx = 1\n[END_WRITE]\nПосле тест:\n[RUN_CMD: pytest]", "Записвам.\n\nПосле тест:"),
    ("[EDIT_FILE: a.py]\nx\n---GENESIS-REPLACE-WITH---\ny\n[END_EDIT]", ""),
    ('[TOOL_CALLS][{"name": "READ_FILE", "arguments": {"path": "a"}}]', ""),
    ('<function_calls><invoke name="READ_FILE"><parameter name="path">a</parameter></invoke></function_calls>', ""),
    ("**[READ_FILE: a.txt]**", ""),
    ("Виж.\n[TASK_LIST]", "Виж."),
    # не е извикване → остава дословно
    ("Обикновен   отговор.\n\n\n\nКрай ", "Обикновен   отговор.\n\n\n\nКрай "),
    ("Ползвай `[READ_FILE: път]` за четене.", "Ползвай `[READ_FILE: път]` за четене."),
    ("[WRITE_FILE: a.py]\nx = 1\n", "[WRITE_FILE: a.py]\nx = 1\n"),
    ("", "")])
def test_only_the_words_are_shown(text, shown):
    assert gs.spoken_text(text) == shown


def test_an_example_beside_a_call_stays():
    text = f"Тагът е `[LIST_DIR: .]`:\n```\n[RUN_CMD: ls]\n```\n{CALL}"
    assert gs.spoken_text(text) == "Тагът е `[LIST_DIR: .]`:\n```\n[RUN_CMD: ls]\n```"


def test_showing_runs_nothing(monkeypatch, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", ws)
    gs.spoken_text("[WRITE_FILE: a.txt]\nx\n[END_WRITE]")
    gs.spoken_text("<tool_call>" + json.dumps({"name": "WRITE_FILE", "arguments": {
        "path": "b.txt", "content": "x"}}) + "</tool_call>")
    assert list(ws.iterdir()) == []


def test_the_turn_shows_the_words_and_the_model_keeps_its_call(monkeypatch, tmp_path):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    (tmp_path / "a.txt").write_text("7", encoding="utf-8")
    replies = [f"Гледам.\n{CALL}", "Вътре пише 7."]
    asked = []

    def model(messages, tools=None):
        asked.append([dict(m) for m in messages])
        return replies.pop(0), None

    monkeypatch.setattr(gta, "ask_genesis", model)
    seen = []
    real = headless.HeadlessUI.assistant
    monkeypatch.setattr(headless.HeadlessUI, "assistant", lambda s, t: seen.append(t) or real(s, t))
    monkeypatch.chdir(tmp_path)
    headless.run(["какво пише в a.txt", "--output-format", "json"])
    assert seen == ["Гледам.", "Вътре пише 7."]
    assert any(CALL in str(m["content"]) for m in asked[1])
