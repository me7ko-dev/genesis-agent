"""Двадесет и втора проба с жив qwen3:4b (2027-01-01): кой е под средната, „Защо…? Поправи го“, поискана функция."""
from __future__ import annotations

import sys

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import LOST_LINES, local_hint
from genesis_agent.unchanged_check import UnchangedCheck


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


GRADES = "name,grade\nАна,5.50\nБоян,4.00\nВера,6.00\nГео,3.50\n"


@pytest.mark.parametrize("ask, said", [
    ("Каква е средната оценка в g.csv и кой е под нея?", "под средното: Боян (4.00), Гео (3.50)"),
    ("Кои са над средната оценка в g.csv?", "над средното: Ана (5.50), Вера (6.00)"),
    ("Who is below the average grade in g.csv?", "под средното: Боян (4.00), Гео (3.50)"),
    ("Каква е средната оценка в g.csv?", "средно 4.75"), ("Каква е средната оценка над 4 в g.csv?", ""),
    ("Каква е средната оценка за Ана в g.csv?", "")])
def test_who_is_below_the_average(ws, ask, said):
    (ws / "g.csv").write_text(GRADES, encoding="utf-8")
    hint = local_hint(ask, ws)
    assert (said in hint) if said else "Сметнато" not in hint
    assert "средното:" not in hint or "средното:" in said


@pytest.mark.parametrize("head, rows", [("name,a,b", "Ана,1,2\nБоян,3,4"), ("name,year", "Ана,2020\nБоян,2022"), ("id,name", "1,Ана\n2,Боян")])
def test_an_unnamed_column_is_not_guessed(ws, head, rows):
    (ws / "g.csv").write_text(f"{head}\n{rows}\n", encoding="utf-8")
    assert "Сметнато" not in local_hint("Каква е средната стойност в g.csv?", ws)


TOTAL = "def total(items):\n    s = 0\n    for i in range(1, len(items)):\n        s += items[i]\n    return s\n"


@pytest.mark.parametrize("ask, due", [
    ("Защо total([1, 2, 3]) в s.py връща 5, а не 6? Поправи го.", True), ("Why does total in s.py return 5? Fix it.", True),
    ("Защо total в s.py връща 5? Как да го поправя?", False), ("Какво прави s.py? Не го променяй.", False),
    ("Ще поправиш ли s.py?", False), ("Защо s.py връща 5? Само обясни, без да променяш.", False)])
def test_a_question_followed_by_a_fix(ws, monkeypatch, ask, due):
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    (ws / "s.py").write_text(TOTAL, encoding="utf-8")
    c = UnchangedCheck(ask, ws)
    fixed = TOTAL.replace("range(1, ", "range(")
    reply = f"Започва от 1. Поправя се:\n\n```python\n{fixed}```\n"
    assert c.due(reply) is due
    gs.parse_and_execute_tools("[READ_FILE: s.py]")
    gs.parse_and_execute_tools(c.shown(reply))
    assert ((ws / "s.py").read_text(encoding="utf-8") == fixed) is due


@pytest.mark.parametrize("ask, told", [
    ("flatten в fl.py да работи и с по-дълбоко вложени списъци.", False), ("Добави docstring на flatten в fl.py", True),
                                       ("other в fl.py да връща 2", True), ("", True)])
def test_rows_of_the_asked_function_are_expected_to_go(ws, monkeypatch, ask, told):
    was = "def flatten(xs):\n    out = []\n    for x in xs:\n        out += x\n    return out\n\n\ndef other():\n    return 1\n"
    (ws / "fl.py").write_text(was, encoding="utf-8")
    monkeypatch.setattr(gs, "ASKED_ABOUT", ask)
    gs.parse_and_execute_tools("[READ_FILE: fl.py]")
    got = gs.parse_and_execute_tools("[EDIT_FILE: fl.py]\n" + was.replace(
        "        out += x\n", "        if isinstance(x, list):\n            out.extend(flatten(x))\n        else:\n            out.append(x)\n") + "[END_EDIT]")[0]
    assert "✓" in got and (LOST_LINES in got) is told


PYTHON = "python" if sys.platform == "win32" else "python3"


@pytest.mark.parametrize("command, ready", [
    ("def total(items): s = 0; for i in items: s += i; return s; print(total([1, 2, 3]))", "from s import total; print(total([1, 2, 3]))"),
    ("def total(items): return 1", "")])
def test_a_copied_function_comes_with_the_ready_command(ws, command, ready):
    (ws / "s.py").write_text(TOTAL.replace("range(1, ", "range("), encoding="utf-8")
    got = gs.parse_and_execute_tools(f'[RUN_CMD: {PYTHON} -c "{command}"]')[0]
    assert "е копие" in got and (f'[RUN_CMD: {PYTHON} -c "{ready}"]' in got if ready else "Пусни истинската: from s import total" in got)
    if ready:
        assert "(rc=0)\n6" in gs.parse_and_execute_tools(f'[RUN_CMD: {PYTHON} -c "{ready}"]')[0]
