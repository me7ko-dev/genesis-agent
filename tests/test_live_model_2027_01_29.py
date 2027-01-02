"""Тридесет и трета проба с жив qwen3:4b (2027-01-02): проценти наум, преписан .gitignore, бутон без стария текст."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.list_check import IgnoreCheck, PercentCheck

PAGE = """<!DOCTYPE html>
<html lang="bg">
<head><link rel="stylesheet" href="s.css"></head>
<body>
<button>Купи</button>
<button id="x">Откажи</button>
</body>
</html>
"""
CSS = "body {\n  font-family: sans-serif;\n}\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def read(ws, name):
    return (ws / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("name, was, ask, want", [
    ("p.json", '{"a": [\n  {"name": "хляб", "price": 2.0, "qty": 3},\n  {"name": "сирене", "price": 12.0, "qty": 1}\n]}\n',
     "Увеличи всички цени в p.json с 10%.", '{"a": [\n  {"name": "хляб", "price": 2.2, "qty": 3},\n  {"name": "сирене", "price": 13.2, "qty": 1}\n]}\n'),
    ("p.csv", "name;цена;qty\nхляб;1,99;3\nмляко;3,50;1\n", "Намали цените в p.csv с 15 процента", "name;цена;qty\nхляб;1,69;3\nмляко;2,98;1\n"),
    ("t.csv", "day,temp\nпон,20\nвто,10\n", "Increase temp in t.csv by 5%", "day,temp\nпон,21\nвто,10.5\n")])
def test_the_percent_is_calculated(ws, name, was, ask, want):
    (ws / name).write_text(was, encoding="utf-8")
    c = PercentCheck(ask, ws)
    assert f"[WRITE_FILE: {name}]\n{want}[END_WRITE]" in c.after(gs.parse_and_execute_tools(f"[READ_FILE: {name}]"))
    assert c.wrong()
    gs.parse_and_execute_tools(f"[WRITE_FILE: {name}]\n{want}[END_WRITE]")
    assert read(ws, name) == want and not c.wrong()


@pytest.mark.parametrize("ask, was", [
    ("Увеличи цените над 5 в p.json с 10%.", '{"price": 2}'), ("Увеличи всички цени в p.json с 10%.", '{"price": 2, "old_price": 3}'),
    ("Увеличи цената на „хляб“ в p.json с 10%.", '{"price": 2}'), ("Колко е 10% от цените в p.json?", '{"price": 2}'),
    ("Увеличи всички цени в p.json с 10%.", '{"price": ')])
def test_unclear_percents_are_left_alone(ws, ask, was):
    (ws / "p.json").write_text(was, encoding="utf-8")
    assert not PercentCheck(ask, ws).wrong()


def test_the_old_ignore_lines_stay(ws):
    (ws / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    c = IgnoreCheck("Добави .env и node_modules в .gitignore.", ws)
    gs.parse_and_execute_tools("[READ_FILE: .gitignore]")
    gs.parse_and_execute_tools("[WRITE_FILE: .gitignore]\n.__pycache__/\n.node_modules/\n.env\n[END_WRITE]")
    assert "липсва node_modules; изчезна __pycache__/" in c.wrong()
    gs.parse_and_execute_tools(c.shown("Готово."))
    assert read(ws, ".gitignore") == "__pycache__/\n.env\nnode_modules\n" and not c.wrong()
    gs.parse_and_execute_tools("[WRITE_FILE: .gitignore]\n__pycache__/\nnode_modules/\n.env\n[END_WRITE]")
    assert not c.wrong()


@pytest.mark.parametrize("ask", ["Добави файловете от билда в .gitignore", "Какво има в .gitignore?", "Добави .env в .gitignore и го махни от git"])
def test_unclear_ignore_requests(ws, ask):
    (ws / ".gitignore").write_text("a\n", encoding="utf-8")
    assert not IgnoreCheck(ask, ws).wrong()


@pytest.mark.parametrize("body, old", [
    ('<button style="color: green">Купи</button>', "<button>Купи</button>"), ('<button id="x" class="r">Отказ</button>', '<button id="x">Откажи</button>'),
    ("<button>Плати</button>", ""), ("<p>Купи</p>", ""), ('<button id="y">Откажи</button>', "")])
def test_one_element_without_the_old_text(ws, body, old):
    (ws / "index.html").write_text(PAGE, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: index.html]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: index.html]\n{body}\n[END_EDIT]")
    assert read(ws, "index.html") == (PAGE.replace(old, body) if old else PAGE)


def test_new_rules_go_to_the_stylesheet(ws):
    (ws / "index.html").write_text(PAGE, encoding="utf-8")
    (ws / "s.css").write_text(CSS, encoding="utf-8")
    hint = local_hint("Бутонът в index.html да е зелен и да потъмнява при посочване.", ws)
    assert "са в s.css" in hint and "button:hover" in hint and "s.css" not in local_hint("Добави в index.html абзац", ws)
    rules = "button {\n  background: green;\n}\n\nbutton:hover {\n  background: darkgreen;\n}\n"
    gs.parse_and_execute_tools("[READ_FILE: s.css]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: s.css]\n{rules}[END_EDIT]")
    assert read(ws, "s.css") == CSS + "\n" + rules


TOWNS = "name,city,sum\nАна,Русе,10\nБоян,Варна,20\nВера,Русе,30\n"


@pytest.mark.parametrize("ask, want", [
    ("Увеличи sum с 10% за всички клиенти от Русе в c.csv.", "name,city,sum\nАна,Русе,11\nБоян,Варна,20\nВера,Русе,33\n"), ("Намали сумата на Боян с 50% в c.csv", "name,city,sum\nАна,Русе,10\nБоян,Варна,10\nВера,Русе,30\n"),
    ("Увеличи sum с 10% за всички клиенти в c.csv.", "name,city,sum\nАна,Русе,11\nБоян,Варна,22\nВера,Русе,33\n")])
def test_percent_only_for_the_rows_asked(ws, ask, want):
    """Genesis сам вдигна и сумите на Варна, а отговорът беше „за всички клиенти от Русе“ (2027-01-02)."""
    (ws / "c.csv").write_text(TOWNS, encoding="utf-8", newline="\n")
    c = PercentCheck(ask, ws)
    assert c.wrong()
    (ws / "c.csv").write_text(want, encoding="utf-8", newline="\n")
    assert not c.wrong()


@pytest.mark.parametrize("ask", ["Увеличи sum с 10% за клиентите от Бургас в c.csv", "Увеличи sum с 10% за редовните клиенти в c.csv", "Увеличи sum с 10% за Русе и Варна в c.csv", "Увеличи sum с 10% за новите в c.csv"])
def test_percent_with_an_unknown_condition_is_left(ws, ask):
    (ws / "c.csv").write_text(TOWNS, encoding="utf-8", newline="\n")
    assert not PercentCheck(ask, ws).wrong()
