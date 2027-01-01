"""Тринадесета проба с жив qwen3:4b-instruct (2027-01-01): средна заплата 1.00 за всеки
отдел и въпрос към SQLite без инсталирана програма sqlite3."""
import json
import re
import shutil
import sqlite3
from contextlib import closing

import pytest

import genesis_skills as gs
from genesis_agent.code_check import SilentCheck
from genesis_agent.code_validate import self_division


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    with closing(sqlite3.connect(root / "shop.db")) as db:
        db.execute("create table orders (city text, amount real)")
        db.executemany("insert into orders values (?, ?)", [("София", 10), ("Varna", 5), ("София", 7)])
        db.commit()
    return root


@pytest.mark.parametrize("code, row", [
    ("s = {}\nfor d, t in s.items():\n    avg = t / s[d]\n", 3),
    ("s = {}\nprint({d: round(t / s[d], 2) for d, t in s.items()})\n", 2),
    ("def f(total):\n    return total / total\n", 2)])
def test_a_number_divided_by_itself(code, row):
    assert f"Ред {row}:" in self_division(code)


@pytest.mark.parametrize("code", [
    "s = n = {}\nfor d, t in s.items():\n    avg = t / n[d]\n",
    "s = {}\nfor d, t in s.items():\n    s[d] = t + 1\n    print(t / s[d])\n",
    "s = {}\nfor d, t in s.items():\n    t = t[0]\n    print(t / s[d])\n",
    "print(next(it) / next(it), 2 / 2, a / b)\n",
    "s = {}\nfor d, t in s.items():\n    print(sum(t) / len(t), t / s['all'])\n", "x = ("])
def test_ordinary_division_is_left_alone(code):
    assert self_division(code) == ""


def test_write_and_edit_say_it(ws):
    bad = "s = {'a': 4}\nfor d, t in s.items():\n    print(t / s[d])\n"
    assert "винаги дава 1" in gs.parse_and_execute_tools(f"[WRITE_FILE: avg.py]\n{bad}[END_WRITE]")[0]
    out = gs.parse_and_execute_tools("[EDIT_FILE: avg.py]\nprint(t / s[d])\n---GENESIS-REPLACE-WITH---\n"
                                     "print(-t / t / 1, t / t)\n[END_EDIT]")[0]
    assert "`t / t` дели" in out


def test_reading_a_database_shows_tables_and_a_working_query(ws):
    out = gs.parse_and_execute_tools("[READ_FILE: shop.db]")[0]
    assert "orders(city" in out.replace("TEXT", "text") and "amount" in out
    assert sorted(p.name for p in ws.iterdir()) == ["shop.db"]                # нищо ново до файла
    ready = re.search(r"\[RUN_CMD: .*\]$", out, re.MULTILINE)[0]
    assert "('Varna', 5.0)" in gs.parse_and_execute_tools(ready)[0]


@pytest.mark.skipif(shutil.which("sqlite3") is not None, reason="има програма sqlite3")
@pytest.mark.parametrize("sql, expected", [
    ("SELECT SUM(amount) FROM orders WHERE city = 'Varna';", "(5.0,)"), (".tables", "'orders'")])
def test_a_missing_sqlite3_program_gets_the_same_query_through_python(ws, sql, expected):
    out = gs.parse_and_execute_tools(f'[RUN_CMD: sqlite3 shop.db "{sql}"]')[0]
    ready = re.search(r"\[RUN_CMD: python.*\]$", out, re.MULTILINE)[0]
    assert expected in gs.parse_and_execute_tools(ready)[0]


@pytest.mark.parametrize("command", ["sqlite3 --version", "ls shop.db", 'sqlite3 shop.db "SELECT \\"a\\" FROM $X"'])
def test_no_sqlite_hint_when_it_cannot_be_exact(monkeypatch, command):
    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    assert gs._missing_sqlite_hint(command) == ""


ASK = "Направи avg.py, който печата средната заплата."
TWICE = ("import csv\nwith open('s.csv') as f:\n    reader = csv.DictReader(f)\n    n = [r for r in reader]\n"
         "    for r in reader:\n        print(r)\n")


def _silent(ws, request, source, *results, file="avg.py"):
    (ws / file).write_text(source, encoding="utf-8")
    c = SilentCheck(request, ws)
    c.observe(f"[WRITE_FILE: {ws / file}] ✓ записани 9 символа")
    for r in results:
        c.observe(r)
    return c


def test_a_program_asked_to_print_printed_nothing(ws):
    c = _silent(ws, ASK, TWICE, "[RUN_CMD: python3 avg.py]  (rc=0)")
    assert c.due() and "list(reader)" in c.note()
    assert not c.due() and c.still().startswith("⚠ Програмата не печата нищо")
    c.observe("[RUN_CMD: python3 avg.py]  (rc=0)\n3000.00")
    assert not c.still()


@pytest.mark.parametrize("request_text, source, result", [
    (ASK, TWICE, "[RUN_CMD: python3 avg.py]  (rc=0)\n5"),
    (ASK, TWICE, "[RUN_CMD: python3 avg.py > out.txt]  (rc=0)"),                # изходът е другаде
    (ASK, "def show():\n    print(1)\n", "[RUN_CMD: python3 avg.py]  (rc=0)"),   # само функции
    (ASK, TWICE, "[RUN_CMD: python3 other.py]  (rc=0)"),
    (ASK, TWICE, "[RUN_CMD: python3 avg.py]  (rc=1)"),
    ("Направи avg.py, който записва out.json.", TWICE, "[RUN_CMD: python3 avg.py]  (rc=0)"),
    ("Нека avg.py да не печата нищо.", TWICE, "[RUN_CMD: python3 avg.py]  (rc=0)")])
def test_silence_that_is_fine(ws, request_text, source, result):
    assert not _silent(ws, request_text, source, result).due()


def test_invented_results_are_not_ok(ws, monkeypatch, capsys):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    (ws / "s.csv").write_text("a\n1\n", encoding="utf-8")
    replies, asked = [f"[WRITE_FILE: avg.py]\n{TWICE}[END_WRITE]\n[RUN_CMD: python avg.py]"], []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return (replies.pop(0) if replies else "Изведе правилните резултати: 3000.00."), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([ASK, "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert rc == 1 and not out["ok"] and any("не печата нищо" in w for w in out["warnings"]), out["warnings"]
    assert sum("не отпечата НИЩО" in a for a in asked) == 1


AVG = ("import csv\n\nwith open('s.csv') as f:\n    reader = csv.DictReader(f)\n    total = {}\n    for r in reader:\n"
       "        total[r['d']] = 1\n    for d in total:\n        for r in reader:\n            print(d, r)\n")
BODY = AVG.split("\n\n", 1)[1].replace("    total = {}", "    rows = list(reader)\n    total = {}").replace("for r in reader", "for r in rows")


@pytest.mark.parametrize("body, taken", [
    (BODY, True),
    (BODY.replace("with open('s.csv')", "with open('other.csv')"), False),       # започва с друго
    ("with open('s.csv') as f:\n    print(f.read())\n", False)])                # откъс
def test_the_whole_file_without_its_imports(ws, body, taken):
    (ws / "avg.py").write_text(AVG, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: avg.py]")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: avg.py]\n{body}[END_EDIT]")[0]
    assert ("✓" in out) is taken, out
    assert (ws / "avg.py").read_text(encoding="utf-8") == ("import csv\n\n" + BODY if taken else AVG)
