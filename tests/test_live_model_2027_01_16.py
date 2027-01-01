"""Двадесета проба с жив qwen3:4b (2027-01-01): import-и, преименуван файл, клас под ползването си."""
from __future__ import annotations

import runpy
import sys

import pytest

import genesis_skills as gs
from genesis_agent.list_check import FileMoveCheck, ImportCheck

PYTHON = "python" if sys.platform == "win32" else "python3"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


CODE = "import json\nimport os\nimport sys\nfrom re import I, sub\n\n\ndef load(p):\n    return sub('a', 'b', json.load(open(p)))\n"


@pytest.mark.parametrize("ask", ["Махни неизползваните import-и от t.py.", "Изтрий излишните импорти в t.py",
                                 "Remove the unused imports from t.py"])
def test_unused_imports_are_known_from_the_file(ws, ask):
    (ws / "t.py").write_text(CODE, encoding="utf-8")
    c = ImportCheck(ask, ws)
    assert "os, sys, I" in c.wrong()
    half = CODE.replace("import sys\n", "") + "\n\nX = 1\n"        # махнат е само един (както на живо)
    (ws / "t.py").write_text(half, encoding="utf-8")
    assert "os, I" in c.wrong() and c.due()
    ready = c.shown("Неизползваните import-и са премахнати.")
    gs.parse_and_execute_tools("[READ_FILE: t.py]")
    gs.parse_and_execute_tools(ready)
    now = (ws / "t.py").read_text(encoding="utf-8")
    assert now == half.replace("import os\n", "").replace("import I, sub", "import sub")
    assert not c.wrong() and not c.warning()


@pytest.mark.parametrize("name, code, ask", [
    ("t.py", "import json\n\nprint(json)\n", "Махни неизползваните import-и от t.py"),
    ("t.py", "import os  # noqa: F401\n", "Махни неизползваните import-и от t.py"),
    ("t.py", "import os\n\n__all__ = ['os']\n", "Махни неизползваните import-и от t.py"),
    ("t.py", "import os\n\n\ndef f(x: 'os.PathLike'):\n    return x\n", "Махни неизползваните import-и от t.py"),
    ("t.py", "from __future__ import annotations\n\nx = 1\n", "Махни неизползваните import-и от t.py"),
    ("t.py", "try:\n    import os\nexcept ImportError:\n    pass\n", "Махни неизползваните import-и от t.py"),
    ("__init__.py", "from .a import b\n", "Махни неизползваните import-и от __init__.py"),
    ("t.py", CODE, "Има ли неизползвани import-и в t.py?"), ("t.py", CODE, "Махни import-а на json от t.py")])
def test_needed_imports_are_left_alone(ws, name, code, ask):
    (ws / name).write_text(code, encoding="utf-8")
    assert not ImportCheck(ask, ws).wrong()


@pytest.mark.parametrize("ask", ["Преименувай helpers.py на tools.py и оправи main.py.", "Rename helpers.py to tools.py"])
def test_a_renamed_file_is_moved_and_its_imports_follow(ws, ask):
    (ws / "helpers.py").write_text("def hi():\n    return 'hi'\n", encoding="utf-8")
    (ws / "main.py").write_text("from helpers import hi\n\nprint(hi())\n", encoding="utf-8")
    c = FileMoveCheck(ask, ws)
    assert "helpers.py tools.py]" in c.hint() and "from helpers import hi" in c.hint()
    (ws / "tools.py").write_text("def hi():\n    return 'hi'\n", encoding="utf-8")
    assert "старото място" in c.wrong()
    (ws / "helpers.py").unlink()
    assert "main.py" in c.wrong()
    (ws / "main.py").write_text("from tools import hi\n\nprint(hi())\n", encoding="utf-8")
    assert not c.wrong()


def test_a_file_renamed_inside_a_folder_stays_there(ws):
    (ws / "src").mkdir()
    (ws / "src" / "a.txt").write_text("x\n", encoding="utf-8")
    assert "b.txt" in (hint := FileMoveCheck("Преименувай src/a.txt на b.txt", ws).hint()) and "mkdir" not in hint
    assert (ws / "src").name in hint.split("b.txt")[0].rsplit(" ", 1)[-1]
    assert not FileMoveCheck("Преименувай name на title в src/a.txt", ws).hint()


POINT = "def make_point(x, y):\n    return {'x': x, 'y': y}\n\n\ndef dist(p):\n    return p['x'] + p['y']\n"
NEW = ("from dataclasses import dataclass\n\n@dataclass\nclass Point:\n    x: float\n    y: float\n\n\n"
       "def dist(p: Point) -> float:\n    return p.x + p.y\n")


def test_a_new_class_goes_above_the_function_that_needs_it(ws):
    (ws / "point.py").write_text(POINT, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: point.py]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: point.py]\n{NEW}[END_EDIT]")
    code = (ws / "point.py").read_text(encoding="utf-8")
    assert code.index("import dataclass") < code.index("@dataclass") < code.index("def dist") and "def make_point" in code
    space = runpy.run_path(str(ws / "point.py"))        # гърмеше с NameError: Point
    assert space["dist"](space["Point"](3, 4)) == 7


LATE = "def dist(p: Point):\n    return p.x\n\n\nclass Point:\n    x = 1\n"


def test_a_class_defined_too_late_is_not_a_missing_import(ws):
    (ws / "point.py").write_text(LATE, encoding="utf-8")
    got = "".join(gs.parse_and_execute_tools(f"[RUN_CMD: {PYTHON} -c \"import point; print(point.dist(point.Point()))\"]"))
    assert "липсва импортът" not in got and "ред 5" in got and "ред 1" in got


@pytest.mark.parametrize("command, fixed", [
    ("import d; print(d.age(date(2000, 1, 1)))", "from datetime import date; import d; "),
    ("from datetime import date; print(d.age(date(2000, 1, 1)))", "import d; from datetime import date; ")])
def test_the_missing_name_comes_from_the_module_itself(ws, command, fixed):
    (ws / "d.py").write_text("from datetime import date\n\n\ndef age(b):\n    return date(2001, 1, 1).year - b.year\n",
                             encoding="utf-8")
    got = "".join(gs.parse_and_execute_tools(f'[RUN_CMD: {PYTHON} -c "{command}"]'))
    assert f'[RUN_CMD: {PYTHON} -c "{fixed}' in got
    assert "(rc=0)" in "".join(gs.parse_and_execute_tools(got[got.rindex("[RUN_CMD"):].split("]")[0] + "]"))
