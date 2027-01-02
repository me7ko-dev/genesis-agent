"""Тридесет и шеста проба с жив qwen3:4b (2027-01-02): сгрешено име във внос, бутон за тема, вече добавена функция, CSV към JSON."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.list_check import CsvJsonCheck

GREAT = "def great(name):\n    return f'Здравей, {name}'\n"
GREET = "def greet(name):\n    return f'Здравей, {name}!'\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_the_misspelled_import_is_named(ws):
    (ws / "run.py").write_text("from helper import greet\n\nprint(greet('Ана'))\n", encoding="utf-8")
    (ws / "helper.py").write_text(GREAT, encoding="utf-8")
    hint = local_hint("python run.py не тръгва. Оправи го.", ws)
    assert "внася greet от helper.py" in hint and "преименувай great на greet" in hint
    assert "внася" not in local_hint("Какво прави run.py?", ws)


@pytest.mark.parametrize("helper", [GREET, "from other import *\n", "greet = print\n", "from other import greet\n",
                                    "def __getattr__(n):\n    return print\n", "if 1:\n    def greet(n): ...\n", "def (:\n", None])
def test_an_import_that_is_there(ws, helper):
    (ws / "run.py").write_text("from helper import greet\nfrom os import path\n", encoding="utf-8")
    if helper is not None:
        (ws / "helper.py").write_text(helper, encoding="utf-8")
    assert "внася" not in local_hint("run.py гърми, оправи го", ws)


def test_a_function_that_is_already_there(ws):
    (ws / "helper.py").write_text(GREAT + "\n\n" + GREET, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: helper.py]")
    out = "".join(gs.parse_and_execute_tools(f"[EDIT_FILE: helper.py]\n{GREET}[END_EDIT]"))
    assert "вече е във файла (от ред 5)" in out and "разделител" not in out
    assert (ws / "helper.py").read_text(encoding="utf-8") == GREAT + "\n\n" + GREET


@pytest.mark.parametrize("ask, said", [
    ("Добави в index.html бутон, който превключва тъмна и светла тема.", True), ("Add a dark mode toggle to index.html", True),
    ("Добави тъмна тема в s.css", False), ("Бутонът в index.html да е тъмносин", False)])
def test_the_theme_button_switches_a_class(ws, ask, said):
    assert ("classList.toggle" in local_hint(ask, ws)) is said


ASK = "Направи от u.csv файл u.json — списък от обекти, id и age да са числа."
USERS = [{"id": 1, "name": "Ана", "age": 30}, {"id": 2, "name": "Боян", "age": 25}]


def _csv(ws) -> None:
    (ws / "u.csv").write_text("id,name,age\n1,Ана,30\n2,Боян,25\n", encoding="utf-8")


@pytest.mark.parametrize("body, why", [
    ('{"id": 1, "name": "Ана", "age": 30}', "не е списък"), ('{"id": 1}, {"id": 2}', "не е валиден"), (json.dumps(USERS[:1]), "има 1 записа"),
    (json.dumps([{**u, "age": str(u["age"])} for u in USERS]), "age е текст"), (json.dumps([USERS[0], {**USERS[1], "age": 26}]), "запис 2")])
def test_every_row_is_in_the_json(ws, body, why):
    _csv(ws)
    c = CsvJsonCheck(ASK, ws)
    assert not c.wrong()
    result = gs.parse_and_execute_tools(f"[WRITE_FILE: u.json]{body}[END_WRITE]")
    assert why in c.wrong() and "Прати точно това" in c.after(result)
    gs.parse_and_execute_tools(c.shown("Съдържа двата записа."))
    assert json.loads((ws / "u.json").read_text(encoding="utf-8")) == USERS and not c.wrong()


@pytest.mark.parametrize("ask, body", [
    (ASK, json.dumps({"users": USERS})), ("Направи от u.csv файл u.json само с хората над 26", "[]"), ("Направи u.json по id от u.csv", "{}"),
    ("Напиши скрипт, който прави от u.csv файл u.json", "[]"), ("Превърни u.csv в u.json", json.dumps([{k: str(v) for k, v in u.items()} for u in USERS]))])
def test_another_shape_is_not_touched(ws, ask, body):
    _csv(ws)
    c = CsvJsonCheck(ask, ws)
    (ws / "u.json").write_text(body, encoding="utf-8")
    assert not c.wrong()


def test_a_block_closed_with_a_slash(ws):
    gs.parse_and_execute_tools("[WRITE_FILE: a.txt]едно[/WRITE_FILE]")
    assert (ws / "a.txt").read_text(encoding="utf-8").strip() == "едно" and not gs.unfinished_block("[WRITE_FILE: a.txt]едно[/WRITE_FILE]")
    gs.parse_and_execute_tools("[WRITE_FILE: b.txt]таг [/WRITE_FILE] в текста\n[END_WRITE]")
    assert "[/WRITE_FILE] в текста" in (ws / "b.txt").read_text(encoding="utf-8")
    assert gs.unfinished_block("[WRITE_FILE: a.txt]едно") == "WRITE_FILE"
