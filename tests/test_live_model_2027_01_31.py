"""Тридесет и пета проба с жив qwen3:4b (2027-01-02): „изтрити са“ без изтриване, команда от заявката само с упътване."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

import genesis_skills as gs
from genesis_agent.code_check import CrashCheck, TrialDataCheck
from genesis_agent.list_check import ArgvCheck, DeleteCheck

ALL = "Изтрий всички .tmp файлове тук."


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    for name in ("a.tmp", "b.tmp", "keep.txt"):
        (tmp_path / name).write_text("x\n", encoding="utf-8")
    return tmp_path


def _rm(*names: str) -> str:
    return f"[RUN_CMD: {'del' if os.name == 'nt' else 'rm'} {' '.join(names)}]"


@pytest.mark.parametrize("ask, files", [(ALL, ["a.tmp", "b.tmp"]), ("изтрий a.tmp и keep.txt", ["a.tmp", "keep.txt"]),
                                        ("Delete all *.tmp files in this folder", ["a.tmp", "b.tmp"]), ("Remove the file keep.txt.", ["keep.txt"])])
def test_an_emptied_file_is_not_deleted(ws, ask, files):
    c = DeleteCheck(ask, ws)
    assert _rm(*files) in c.hint()
    result = gs.parse_and_execute_tools(f"[READ_FILE: {files[0]}]\n[WRITE_FILE: {files[0]}]\n[]\n[END_WRITE]")
    assert not c.after(result) and c.due() and not c.waits("Изтрити са.") and not c.shown("Изтрити са.")
    assert _rm(*files) in c.note() and not c.due() and "още" in c.warning()
    for f in files:
        (ws / f).unlink()
    assert not c.wrong() and not c.warning()


def test_a_question_or_a_refusal_is_not_pushed(ws):
    c = DeleteCheck(ALL, ws)
    assert c.waits("Да изтрия ли a.tmp и b.tmp?") and not c.warning()
    c = DeleteCheck(ALL, ws)
    c.after(["[RUN_CMD: rm a.tmp b.tmp] [SANDBOX DECLINED] отказано"])
    assert not c.due() and c.warning()


@pytest.mark.parametrize("ask", ["Изтрий функцията run от a.py", "Изтрий последния ред от keep.txt", "Изтрий няма.tmp", "Изтрий ../keep.txt",
                                 "Премахни празните редове в keep.txt", "Изтрий всички .log файлове", "Кои .tmp файлове да изтрия?"])
def test_other_deletions_are_left_alone(ws, ask):
    c = DeleteCheck(ask, ws)
    assert not c.hint() and not c.wrong()


def test_files_in_subfolders_are_the_operators_choice(ws):
    (ws / "sub").mkdir()
    (ws / "sub" / "c.tmp").write_text("", encoding="utf-8")
    assert not DeleteCheck("Изтрий всички .tmp файлове", ws).hint() and DeleteCheck(ALL, ws).hint()


ASK = ("Направи expenses.py: python expenses.py add 12.50 храна записва разход в expenses.json, "
       "python expenses.py total показва общата сума.")
WROTE = "[WRITE_FILE: /w/expenses.py] ✓ записани 1432 символа"
USAGE = "Използване: python expenses.py add <сума> <категория>"


def _run(args: str, out: str, rc: int = 1) -> str:
    return f"[RUN_CMD: python3 expenses.py {args}]  (rc={rc})\n{out}"


def test_a_command_from_the_request_that_shows_only_its_usage():
    c = CrashCheck(ASK)
    c.observe(WROTE)
    c.observe(_run("total", USAGE))
    c.observe(_run("add 12.50 храна", "Записано", 0))             # друга команда върви
    assert c.due() and "expenses.py total` показва само упътването" in c.note() and "гърми" not in c._crash[1]
    assert "expenses.py total" in c.still()
    c.observe(WROTE)
    c.observe(_run("total", "12.5", 0))
    assert not c.still()


@pytest.mark.parametrize("ask, args, out", [
    (ASK, "add", USAGE), (ASK, "add 12.50", USAGE), (ASK, "", USAGE), (ASK, "total", "Няма разходи"), ("Направи expenses.py", "total", USAGE)])
def test_a_proper_usage_message(ask, args, out):
    c = CrashCheck(ask)
    c.observe(WROTE)
    c.observe(_run(args, out))
    assert not c.due()


PROGRAM = """import sys

kept = [12.5]


def main():
    if len(sys.argv) < 3:
        print("Използване: add <сума> <категория> или total")
        sys.exit(1)
    if sys.argv[1] == "add":
        print("записано", sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "total":
        print(sum(kept))


if __name__ == "__main__":
    main()
"""
OWN = PROGRAM.replace("    if len(sys.argv) < 3:", "    args = sys.argv[1:]\n    if len(args) < 2:")


@pytest.mark.parametrize("program", [PROGRAM, OWN, PROGRAM.replace("< 3", "!= 4"), PROGRAM.replace("< 3", "<= 2")])
def test_the_check_lets_the_asked_command_through(ws, program):
    c = ArgvCheck(ASK, ws)
    result = gs.parse_and_execute_tools(f"[WRITE_FILE: expenses.py]\n{program}[END_WRITE]")
    assert "отказва `expenses.py total`" in c.after(result)
    gs.parse_and_execute_tools(c.shown("Готово е."))

    def run(*args: str) -> str:
        return subprocess.run([sys.executable, "expenses.py", *args], cwd=ws, capture_output=True, encoding="utf-8", check=False,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"}).stdout.strip()
    assert run("total") == "12.5" and run("add", "5", "x") == "записано 5 x" and run().startswith("Използване") and not c.wrong()
    assert run("add").startswith("Използване")


@pytest.mark.parametrize("ask, program", [
    ("Направи expenses.py: expenses.py add 5 храна записва", PROGRAM), (ASK, PROGRAM.replace("< 3", "< 2")), (ASK, PROGRAM.replace("sys.exit(1)", "pass"))])
def test_a_check_that_is_right(ws, ask, program):
    (ws / "expenses.py").write_text(program, encoding="utf-8")
    assert not ArgvCheck(ask, ws).wrong()


def test_the_data_of_the_trial_is_said(ws):
    c = TrialDataCheck(ASK, ws)
    c.observe(WROTE)
    (ws / "expenses.json").write_text("[]\n", encoding="utf-8")
    c.observe(_run("total", "0", 0))
    assert not c.still()                                # празен — нищо не е останало
    (ws / "expenses.json").write_text('[{"amount": 12.5}]', encoding="utf-8")
    c.observe(_run("add 12.50 храна", "Записано", 0))
    assert "В expenses.json останаха данните от пробите" in c.still()
    (ws / "expenses.json").unlink()
    assert not c.still()


def test_data_that_is_not_from_a_trial(ws):
    (ws / "expenses.json").write_text('[{"amount": 1}]', encoding="utf-8")
    had = TrialDataCheck(ASK, ws)
    had.observe(WROTE)
    had.observe(_run("total", "1", 0))
    assert not had.still()                              # имало го е преди хода
    (ws / "expenses.json").unlink()
    asked = TrialDataCheck("Направи expenses.json с два разхода и expenses.py", ws)
    asked.observe(WROTE)
    asked.observe("[WRITE_FILE: /w/expenses.json] ✓ записани 20 символа")
    (ws / "expenses.json").write_text('[{"amount": 1}]', encoding="utf-8")
    asked.observe(_run("total", "1", 0))
    assert not asked.still()
