"""Докато пристига, текстът не показва суровите извиквания (2026-12-31)."""
from __future__ import annotations

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta
from genesis_agent import brain as brain_mod
from genesis_agent.live_text import LiveText

CALL = '<tool_call>\n{"name": "READ_FILE", "arguments": {"path": "a.txt"}}\n</tool_call>'


def _live(text: str, size: int) -> str:
    shown = ""

    def sink(part: str, start: bool) -> None:
        nonlocal shown
        shown = part if start else shown + part
    live = LiveText(sink)
    for i in range(0, len(text), size):
        live(text[i:i + size], i == 0)
    return shown


@pytest.mark.parametrize("size", [1, 2, 3, 7, 1000])
@pytest.mark.parametrize("text, shown", [
    (f"Гледам.\n{CALL}", "Гледам.\n"),
    (CALL, ""),
    ("\n\n[READ_FILE: a.txt]", ""),
    ("Записвам.\n[WRITE_FILE: a.py]\nx = 1\n[END_WRITE]", "Записвам.\n"),
    ("Виж [read_file: a.txt]", "Виж "),
    ("Така:\n*** Begin Patch\n*** Update File: a\n", "Така:\n"),
    ('А <function_calls><invoke name="X">', "А "),
    ("А <|tool_calls_section_begin|>x", "А "),
    ("Тагът `[RUN_CMD: ls]` пуска.\n[RUN_CMD: pwd]", "Тагът `[RUN_CMD: ls]` пуска.\n"),
    ("```\n[RUN_CMD: ls]\n```\nСега:\n[RUN_CMD: ls]", "```\n[RUN_CMD: ls]\n```\nСега:\n"),
    ("Един ` знак\n[RUN_CMD: ls]", "Един ` знак\n"),
    ('{"name": "READ_FILE", "arguments": {}}', ""),
    ('```json\n{"tool": "READ_FILE"}\n```', ""),
    ('{"port": 1} е настройката.', '{"port": 1} е настройката.'),
    ('```json\n{"port": 1}\n```\nТова е.', '```json\n{"port": 1}\n```\nТова е.'),
    # не е извикване → нищо не се губи
    ("a[i] < b, [връзка](x), **дебело** и <b>x</b>.", "a[i] < b, [връзка](x), **дебело** и <b>x</b>."),
    ("```py\nd = a[0]\n```\nГотово.", "```py\nd = a[0]\n```\nГотово."),
])
def test_the_live_text_stops_before_a_call(text, shown, size):
    assert _live(text, size) == shown


def test_a_new_attempt_starts_clean():
    got = []
    live = LiveText(lambda t, s: got.append((t, s)))
    live("Едно " + CALL, True)
    live("Друго.", True)
    assert got == [("Едно ", True), ("Друго.", True)]


@pytest.mark.parametrize("name", sorted(gs._KNOWN_TAG_NAMES - {
    "REPO_MAP", "TASK_LIST", "BROWSER_READ"} - {n for n in gs._KNOWN_TAG_NAMES if n.startswith("END_")}))
def test_every_tool_tag_is_known(name):
    assert _live(f"А [{name}: x]", 1) == "А "


def test_the_turn_streams_words_only(monkeypatch):
    got, ended = [], []

    def model(messages, tools=None):
        write = brain_mod._delta_writer()
        for ch in reply:
            write(ch)
        return reply, None

    monkeypatch.setattr(gta, "_ask_genesis", model)
    monkeypatch.setattr(gta._TURN_STREAM, "sink", lambda t, s: got.append(t), raising=False)
    monkeypatch.setattr(gta._TURN_STREAM, "end", lambda: ended.append(1), raising=False)
    reply = f"Гледам.\n{CALL}"
    assert gta.ask_genesis([]) == (reply, None)     # моделът пази извикването си
    assert "".join(got) == "Гледам.\n" and not ended
    got.clear()
    reply = CALL
    gta.ask_genesis([])
    assert not got and ended            # балон от отказан опит не остава
