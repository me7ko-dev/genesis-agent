"""Двадесет и девета проба с жив qwen3:4b (2027-01-02): скрипт от една команда и новият му вид без разделител."""
from __future__ import annotations

import pytest

import genesis_skills as gs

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
