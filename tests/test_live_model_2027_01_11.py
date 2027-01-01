"""Петнадесета проба с жив qwen3:4b-instruct (2027-01-01): „извади ERROR редовете“ записа
само заглавие, а WRITE_FILE остави два интервала след всяко име."""
import json

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.code_check import PYTHON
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


@pytest.mark.parametrize("request_text, hint", [
    ("Коя е най-дългата дума в words.txt и колко букви има?", "най-дългата дума в words.txt — „костенурка“, 10 знака"),
    ("Коя е най-късата дума в words.txt?", "„и“, 1 знака"), ("What is the longest word in words.txt?", "„костенурка“, 10"),
    ("Кой е най-дългият ред в words.txt?", "най-дългият ред в words.txt — „слон и хипопотам“, 16 знака"),
    ("Кое е най-дългото име в c.csv?", ""), ("Коя е най-дългата дума в words.txt спрямо c.csv?", ""),
    ("Поправи функцията за най-дългата дума в words.txt", "")])
def test_the_longest_word_is_measured(ws, request_text, hint):
    (ws / "words.txt").write_text("котка\nслон и хипопотам\nкостенурка\nлъв\n", encoding="utf-8")
    (ws / "c.csv").write_text("name,x\nАна,1\n", encoding="utf-8")
    got = local_hint(request_text, ws)
    assert (hint in got) if hint else "Genesis" not in got


def test_a_missing_import_comes_with_the_ready_command(ws):
    (ws / "greet.py").write_text("def greet(name):\n    return f'Hello, {name}!'\n", encoding="utf-8")
    command = f'{PYTHON} -c "print(greet(\'Ana\'))"'
    got = str(gs.parse_and_execute_tools(f"[RUN_CMD: {command}]"))
    fixed = f'{PYTHON} -c "from greet import greet; print(greet(\'Ana\'))"'
    assert "липсва импортът" in got and fixed in got.replace("\\", "")
    assert "Hello, Ana!" in str(gs.parse_and_execute_tools(f"[RUN_CMD: {fixed}]"))
    error = "NameError: name 'greet' is not defined"
    loop = gs._not_imported_in_command(f'{PYTHON} -c "for i in greet(1): pass"', error)
    assert "RUN_CMD" not in loop and "from greet import greet" in loop
    assert not gs._not_imported_in_command(f"{PYTHON} app.py", error)
    assert not gs._not_imported_in_command(command, "NameError: name 'other' is not defined")


@pytest.mark.parametrize("request_text, hint", [
    ("Нека greet в greet.py приема и lang='bg'; при lang='en' да връща Hello, <име>!.", "def greet(name, lang='bg'): без lang"),
    ("Make greet in greet.py accept limit = 5", "def greet(name, limit=5)"),
    ("Добави на area в greet.py параметър unit='cm'", "def area(w, h=2, unit='cm')"),
    ("Нека greet в greet.py приема и name='x'", ""), ("Нека many в greet.py приема и lang='bg'", ""),
    ("Извикай greet от greet.py при lang='en'", ""), ("Нека greet приема и lang='bg'", "")])
def test_the_new_signature_is_ready(ws, request_text, hint):
    (ws / "greet.py").write_text("def greet(name):\n    return name\n\n\ndef area(w, h=2):\n    return w * h\n\n\n"
                                 "def many(*a):\n    return a\n", encoding="utf-8")
    got = local_hint(request_text, ws)
    assert (hint in got) if hint else "Подписът" not in got
