"""Двадесет и четвърта проба с жив qwen3:4b (2027-01-02): „добави“ изтри старите редове."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent.list_check import AddCheck


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


ASK = "Добави към n.txt числата от 4 до 20, по едно на ред."
NEW = "".join(f"{i}\n" for i in range(4, 21))


@pytest.mark.parametrize("ask", [ASK, "Допиши числата от 4 до 20 в n.txt", "Append the numbers 4 to 20 to n.txt"])
def test_added_rows_do_not_replace_the_old_ones(ws, ask):
    (ws / "n.txt").write_text("1\n2\n3\n", encoding="utf-8")
    c = AddCheck(ask, ws)
    assert not c.wrong() and not c.after(gs.parse_and_execute_tools("[READ_FILE: n.txt]"))
    got = c.after(gs.parse_and_execute_tools(f"[WRITE_FILE: n.txt]\n{NEW}[END_WRITE]"))
    assert "1 | 2 | 3" in c.wrong() and "[WRITE_FILE: n.txt]\n1\n2\n3\n4\n" in got
    gs.parse_and_execute_tools(c.shown("Добавени са, всички останали редове са запазени."))
    assert (ws / "n.txt").read_text(encoding="utf-8") == "1\n2\n3\n" + NEW and not c.wrong()


def test_one_lost_row_is_named_but_not_put_back_by_guess(ws):
    (ws / "n.txt").write_text("а\nб\nв\n", encoding="utf-8")
    c = AddCheck("Добави г в n.txt", ws)
    (ws / "n.txt").write_text("а\nв\nг\n", encoding="utf-8")
    assert "изчезнаха: б" in c.wrong() and c.shown("Готово.") == "" and "б" in c.note() and "[WRITE_FILE" not in c.note()


@pytest.mark.parametrize("name, was, now, ask", [
    ("n.txt", "а\nб\n", "а\nб\nв\n", "Добави в в n.txt"), ("n.txt", "а\nб\n", "в\n", "Добави в в n.txt и махни останалото"),
    ("t.csv", "n,v\nа,1\n", "n,v,w\nа,1,2\n", "Добави колона w в t.csv"), ("n.txt", "а\nб\n", "- а\n- б\n", "Добави тире пред всеки ред в n.txt"),
    ("n.txt", "б\nа\n", "а\nб\nв\n", "Добави в в n.txt и подреди по азбучен ред"), ("n.txt", "а\n", "а,\nб\n", "Смени n.txt"),
    ("n.txt", "x=1\n", "x=2\n", "Добави 1 към числото в n.txt"), ("a.py", "x = 1\n", "y = 1\n", "Добави y в a.py")])
def test_other_changes_are_not_lost_rows(ws, name, was, now, ask):
    (ws / name).write_text(was, encoding="utf-8")
    c = AddCheck(ask, ws)
    (ws / name).write_text(now, encoding="utf-8")
    assert not c.wrong()
