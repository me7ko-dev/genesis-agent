"""Петнадесета проба с жив qwen3:4b-instruct (2027-01-01): „извади ERROR редовете“ записа
само заглавие, а WRITE_FILE остави два интервала след всяко име."""
import json

import pytest

import genesis_skills as gs
from genesis_agent.list_check import ExtractCheck

LOG = "1 INFO старт\n2 ERROR диск\n3 INFO ок\n4 ERROR мрежа\n"
ASK = "Извади всички ERROR редове от app.log в errors.txt, app.log да остане както е."


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "app.log").write_text(LOG, encoding="utf-8")
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    return root


def test_extracted_lines_are_compared_with_the_source(ws):
    c = ExtractCheck(ASK, ws)
    assert "са 2." in c.hint() and "2 ERROR диск\n4 ERROR мрежа\n[END_WRITE]" in c.hint()
    (ws / "errors.txt").write_text("Error lines from app.log:\n", encoding="utf-8")
    assert "липсват 2 от 2" in c.warning()
    gs.parse_and_execute_tools("[READ_FILE: errors.txt]")
    gs.parse_and_execute_tools(c.note())                                     # копирано дословно
    assert not c.warning()
    (ws / "errors.txt").write_text("Грешки:\n" + LOG, encoding="utf-8")
    assert "има и редове без ERROR, напр. 3 INFO ок" in c.warning()


def test_many_lines_come_as_a_command(ws):
    (ws / "app.log").write_text(LOG * 50, encoding="utf-8")
    c = ExtractCheck(ASK, ws)
    assert c.due()
    gs.parse_and_execute_tools(c.note())
    assert (ws / "errors.txt").read_text(encoding="utf-8").count("ERROR") == 100 and not c.warning()


@pytest.mark.parametrize("request_text, count", [
    ("Запиши редовете с „диск“ от app.log в d.txt", 1), ("Copy the lines containing ERROR from app.log to e.txt", 2),
    ("Копирай редовете, които съдържат ERROR, от app.log в e.txt", 2),
    ("Извади редовете без ERROR от app.log в e.txt", 0), ("Извади ERROR и INFO редовете от app.log в e.txt", 0),
    ("Напиши скрипт, който вади ERROR редове от app.log в e.txt", 0), ("Извади последните ERROR редове от app.log в e.txt", 0),
    ("Извади старите редове от app.log в e.txt", 0), ("Извади ERROR редове от none.log в e.txt", 0),
    ("Колко ERROR редове има в app.log спрямо b.log?", 0)])
def test_what_is_an_extract_request(ws, request_text, count):
    c = ExtractCheck(request_text, ws)
    assert (f"са {count}." in c.hint()) if count else not c.hint() and not c.warning()


@pytest.mark.parametrize("name, kept", [("names.txt", False), ("notes.md", True)])
def test_markdown_breaks_in_a_written_list(ws, name, kept):
    gs.parse_and_execute_tools(f"[WRITE_FILE: {name}]\nАна  \nБоян  \n[END_WRITE]")
    assert ("  " in (ws / name).read_text(encoding="utf-8")) is kept


def test_an_empty_extract_is_not_ok(ws, monkeypatch, capsys):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    replies, asked = ["[WRITE_FILE: errors.txt]\nError lines from app.log:\n[END_WRITE]"], []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return (replies.pop(0) if replies else "Редовете са извадени."), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([ASK, "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert rc == 1 and not out["ok"] and any("Не всички търсени редове" in w for w in out["warnings"]), out["warnings"]
    assert sum("Заявката не е изпълнена" in a for a in asked) == 1
