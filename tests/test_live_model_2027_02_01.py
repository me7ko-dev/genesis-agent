"""Тридесет и шеста проба с жив qwen3:4b (2027-01-02): сгрешено име във внос, бутон за тема, вече добавена функция."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint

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
