"""Девета проба с жив qwen3:4b-instruct (2027-01-01), по-трудни задачи: „какво съм
променил“ → „нямам достъп“; --reverse, който не прави нищо → „коректно“; собствен
грешен тест → „поправка“ на верния код."""
import json

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.code_check import OptionCheck, RunCheck


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    return root


@pytest.mark.parametrize("request_text, hinted", [
    ("Какво съм променил от последния комит? Кажи накратко.", True), ("Какво е сменено днес?", True),
    ("what did I change?", True), ("направи commit", True),
    ("Какво е променлива?", False), ("Какво прави a.py?", False)])
def test_changes_are_read_with_git(ws, request_text, hinted):
    assert "git diff" not in local_hint(request_text, ws)        # няма хранилище
    (ws / ".git").mkdir()
    assert ("git diff" in local_hint(request_text, ws)) is hinted


def test_the_git_folder_points_to_git(ws):
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    out = gs.parse_and_execute_tools("[READ_FILE: .git/commits/main]")[0]
    assert "git diff HEAD" in out and "a.py" not in out


@pytest.mark.parametrize("request_text, hinted", [
    ("Напиши тестове за calc.py и ги пусни.", True), ("write unit tests for calc.py", True),
    ("Добави функция mul и напиши тест за нея.", False), ("Тестовете падат, поправи кода", False)])
def test_own_tests_do_not_rewrite_the_code(ws, request_text, hinted):
    assert ("поправи теста" in local_hint(request_text, ws)) is hinted


def _run(command, output, rc=0):
    return f"[RUN_CMD: {command}]  (rc={rc})\n{output}"


TASK = "Добави на conv.py опция --reverse, която превръща мили в километри."


def test_an_option_that_changes_nothing():
    c = OptionCheck(TASK)
    c.observe(_run("python3 conv.py 5", "3.11"))
    assert not c.due()
    c.observe(_run("python3 conv.py --reverse 5", "3.11"))
    assert c.due()
    note = c.note()
    assert "ЕДНО И СЪЩО" in note and "--reverse не прави нищо" in note
    assert not c.due() and "един и същ" in c.still_bad()
    c.observe("[EDIT_FILE: conv.py] ✓ conv.py — 1 замяна(и)")
    c.observe(_run("python3 conv.py --reverse 5", "8.05"))
    c.observe(_run("python3 conv.py 5", "3.11"))
    assert not c.still_bad()


@pytest.mark.parametrize("task, runs", [
    (TASK, [("python3 conv.py 5", "3.11"), ("python3 conv.py --reverse 5", "8.05")]),
    (TASK, [("python3 conv.py 5", "3.11"), ("python3 conv.py --reverse 8", "3.11")]),      # друг вход
    (TASK, [("python3 conv.py 5", ""), ("python3 conv.py --reverse 5", "")]),              # нищо не печата
    (TASK, [("python3 conv.py 5", "8.0"), ("python3 conv.py --reverse 5", "3.0"),
            ("python3 conv.py 0", "0"), ("python3 conv.py --reverse 0", "0")]),            # при 0 е редно
    ("Оправи conv.py", [("python3 conv.py 5", "3"), ("python3 conv.py --reverse 5", "3")])])
def test_a_working_option_is_left_alone(task, runs):
    c = OptionCheck(task)
    for command, output in runs:
        c.observe(_run(command, output))
    assert not c.due()


def test_an_option_that_crashes():
    c = OptionCheck(TASK)
    c.observe(_run("python3 conv.py 5", "3.11"))
    c.observe(_run("python3 conv.py 5 --reverse", "Traceback\nValueError: '--reverse'", 1))
    note = c.note()
    assert "ГЪРМИ (rc=1): «ValueError" in note and "if a != '--reverse'" in note
    c.observe("[EDIT_FILE: conv.py] ✓ conv.py — 1 замяна(и)")
    assert "грешка" in c.still_bad()                    # сменено, но непоказано, че работи
    c.observe(_run("python3 conv.py 5 --reverse", "8.05"))
    c.observe(_run("python3 conv.py 5", "3.11"))
    assert not c.still_bad()
    c = OptionCheck(TASK)                              # и без опцията гърми: входът е виновен
    c.observe(_run("python3 conv.py x", "ValueError", 1))
    c.observe(_run("python3 conv.py x --reverse", "ValueError", 1))
    assert not c.due()


def test_a_fix_tried_with_another_number_is_not_called_broken():
    c = OptionCheck(TASK)
    c.observe(_run("python3 conv.py 5", "3.11"))
    c.observe(_run("python3 conv.py --reverse 5", "3.11"))
    c.note()
    c.observe("[EDIT_FILE: conv.py] ✓ conv.py — 1 замяна(и)")
    c.observe(_run("python3 conv.py 5", "3.11"))
    assert c.still_bad()
    c.observe(_run("python3 conv.py --reverse 3.11", "5.0"))
    assert not c.still_bad()


def test_another_number_without_a_fix_does_not_hide_it():
    c = OptionCheck(TASK)
    c.observe("[EDIT_FILE: conv.py] ✓ conv.py — 1 замяна(и)")       # самото добавяне на опцията
    c.observe(_run("python3 conv.py 5", "3.11"))
    c.observe(_run("python3 conv.py --reverse 5", "3.11"))
    c.note()
    c.observe(_run("python3 conv.py --reverse 10", "6.21"))
    assert c.still_bad()


@pytest.mark.parametrize("source, hinted", [
    ("import sys\nprint(sys.argv[1])\n", True), ("import argparse, sys\nsys.argv\n", False),
    ("import sys\nif '--reverse' in sys.argv: pass\n", False), ("print(1)\n", False)])
def test_how_to_read_a_new_option(ws, source, hinted):
    (ws / "conv.py").write_text(source, encoding="utf-8")
    assert ("'--reverse' in sys.argv" in local_hint(TASK, ws)) is hinted
    assert "sys.argv" not in local_hint("Какво прави --reverse в conv.py?", ws)


def test_the_turn_asks_once_and_tells_the_operator(ws, monkeypatch, capsys):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    (ws / "conv.py").write_text("print(3)\n", encoding="utf-8")
    replies = ["[RUN_CMD: python conv.py 5]\n[RUN_CMD: python conv.py --reverse 5]", "Добавена е.", "Такава е."]
    asked = []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return replies.pop(0), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    headless.run([TASK, "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert not replies and "ЕДНО И СЪЩО" in asked[2]
    assert any("С --reverse и без нея изходът е един и същ" in w for w in out["warnings"])


def test_spaces_after_the_tag_are_not_a_line(ws):
    gs.parse_and_execute_tools("[WRITE_FILE: a.py]  \ndef f():\n    return 1\n[END_WRITE]")
    assert (ws / "a.py").read_text(encoding="utf-8") == "def f():\n    return 1\n"
    gs.parse_and_execute_tools("[EDIT_FILE: a.py]  \ndef f():\n    return 2\n[END_EDIT]")
    assert (ws / "a.py").read_text(encoding="utf-8") == "def f():\n    return 2\n"


def test_a_script_with_arguments_is_not_tried_without_them(tmp_path):
    path = tmp_path / "todo.py"
    path.write_text("import sys\nprint(sys.argv[1])\n", encoding="utf-8")
    c = RunCheck("", tmp_path, brief=True)
    c.observe(f"[WRITE_FILE: {path}] ✓ записани 9 символа")
    assert "todo.py <аргументи>]" in c.note()
    c = RunCheck("добави опция --all", tmp_path, brief=True)
    c.observe(f"[WRITE_FILE: {path}] ✓ записани 9 символа")
    assert "todo.py --all <същия вход>]" in c.note()


SMALL = "import sys\n\nkm = float(sys.argv[1])\nprint(round(km * 0.62, 2))\n"
GROWN = ("import sys\n\nx = float(sys.argv[-1])\nif '--reverse' in sys.argv:\n    print(round(x / 0.62, 2))\n"
         "else:\n    print(round(x * 0.62, 2))\n")


@pytest.mark.parametrize("source, body, taken", [
    (SMALL, GROWN, True),
    (SMALL, "import sys\n\nprint(1)", False),                                      # по-къс: откъс
    (SMALL, GROWN.replace("else:", "else"), False),                               # невалиден
    (SMALL.replace("km = ", "def f():\n    pass\n\n\nkm = "), GROWN, False),      # функция изчезва
    (SMALL + "".join(f"a{i} = {i}\n" for i in range(12)), GROWN + "".join(f"b{i} = {i}\n" for i in range(12)), False)])
def test_a_small_script_may_be_rewritten(ws, source, body, taken):
    (ws / "conv.py").write_text(source, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: conv.py]")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: conv.py]\n{body.rstrip()}\n[END_EDIT]")[0]
    assert ("✓" in out) is taken
    assert (ws / "conv.py").read_text(encoding="utf-8") == (body if taken else source)


@pytest.mark.parametrize("body, own", [
    ("with open(sys.argv[1], 'r', encoding='utf-8') as f:\n    print(len(f.read().replace('a', 'b')))\n", True),
    ("from pathlib import Path\nprint(Path(sys.argv[1]).read_text())\n", True),
    ("name = sys.argv[1]\ntext = open(name).read()\nopen(name, 'w').write(text.upper())\n", False),     # презаписва го
    ("from pathlib import Path\np = Path(sys.argv[1])\np.write_text(p.read_text())\n", False),
    ("import os\nos.remove(sys.argv[1]); open(sys.argv[2])\n", False),
    ("from pathlib import Path\np = Path(sys.argv[1])\np.read_text(); p.replace('b')\n", False),
    ("print(open('data.txt').read(), sys.argv[1])\n", False)])                                        # не аргументът
def test_a_program_that_reads_a_file_is_tried_on_itself(tmp_path, body, own):
    path = tmp_path / "wc.py"
    path.write_text("import sys\n" + body, encoding="utf-8")
    c = RunCheck("", tmp_path, brief=True)
    c.observe(f"[WRITE_FILE: {path}] ✓ записани 9 символа")
    assert ("wc.py wc.py]" in c.note()) is own


@pytest.mark.parametrize("request_text, hinted", [
    ("Напиши wc.py: чете файл и печата броя на редовете и думите.", True), ("write wc.py that counts the lines", True),
    ("Колко реда е a.txt?", False), ("Напиши wc.py, който брои думите", False)])
def test_lines_are_counted_without_an_extra_one(ws, request_text, hinted):
    assert ("splitlines" in local_hint(request_text, ws)) is hinted
