"""Двадесет и девета проба с жив qwen3:4b (2027-01-02): скрипт от една команда и новият му вид без разделител."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint

HI = "print('Здравей, Иван')\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def edit(ws, body):
    (ws / "hi.py").write_text(HI, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: hi.py]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: hi.py]\n{body}[END_EDIT]")
    return (ws / "hi.py").read_text(encoding="utf-8")


ONE = "print('Здравей, свят') if len(sys.argv) == 1 else print(f'Здравей, {sys.argv[1]}')\n"
MORE = "import sys\n\nif len(sys.argv) == 1:\n    print('Здравей, свят')\nelse:\n    print(f'Здравей, {sys.argv[1]}')\n"


@pytest.mark.parametrize("body, want", [(ONE, "import sys\n\n" + ONE), (MORE, MORE)])
def test_the_new_shape_of_a_one_line_script(ws, body, want):
    assert edit(ws, body) == want


@pytest.mark.parametrize("body", [
    "print('Край на програмата, довиждане')\n", "name = input()\n", "if x:\n    print('Здравей, свят'\n",
    "import sys\n...\nprint('Здравей, свят', sys.argv)\n"])
def test_a_line_to_add_does_not_replace_the_script(ws, body):
    assert edit(ws, body) == HI


MAIN = "from shop import old_price, total\n\nprint(total([1, 2]))\n"


@pytest.mark.parametrize("body, taken", [
    ("from shop import total\n\nprint(total([1, 2]))\n\n\n", True),
    ("from shop import old_price\n\nprint(total([1, 2]))\n", False),       # total още трябва
    ("print(total([1, 2]))\n", False)])
def test_the_file_with_one_import_less(ws, body, taken):
    (ws / "main.py").write_text(MAIN, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: main.py]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: main.py]\n{body}[END_EDIT]")
    assert (ws / "main.py").read_text(encoding="utf-8") == (body.rstrip() + "\n" if taken else MAIN)


def project(ws):
    (ws / "a.py").write_text("import b\n\n\ndef run():\n    return b.load() + b.load()\n", encoding="utf-8")
    (ws / "b.py").write_text("def load():\n    return 1\n\n\ndef spare():\n    return 2\n", encoding="utf-8")
    (ws / "c.py").write_text("from b import load\n\nx = load()\ny = load\n", encoding="utf-8")


@pytest.mark.parametrize("ask, want", [
    ("Къде се вика load? Кажи файл и ред.", "b.py ред 1 и се вика на 2 места: a.py ред 5: return b.load() + b.load(); c.py ред 3: x = load()."),
    ("Where is load called?", "на 2 места"), ("Къде се използва load?", "c.py ред 4: y = load."),
    ("Къде се вика spare?", "b.py ред 5 и не се вика никъде")])
def test_where_a_function_is_called(ws, ask, want):
    project(ws)
    assert want in local_hint(ask, ws)


@pytest.mark.parametrize("ask, extra", [
    ("Къде се вика load?", "def load():\n    return 3\n"), ("Къде се вика load?", "def (:\n"), ("Къде се вика няма?", ""), ("Какво прави load?", "")])
def test_no_guess_about_the_calls(ws, ask, extra):
    project(ws)
    (ws / "d.py").write_text(extra, encoding="utf-8")
    assert "дефинирана" not in local_hint(ask, ws)
