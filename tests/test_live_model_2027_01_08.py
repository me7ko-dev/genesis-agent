"""Тринадесета проба с жив qwen3:4b-instruct (2027-01-01): средна заплата 1.00 за всеки
отдел и въпрос към SQLite без инсталирана програма sqlite3."""
import re
import shutil
import sqlite3
from contextlib import closing

import pytest

import genesis_skills as gs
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
