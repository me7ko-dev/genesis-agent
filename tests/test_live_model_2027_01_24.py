"""Двадесет и осма проба с жив qwen3:4b (2027-01-02): бързата функция връща друго, а грешката в самата команда се брои за кода."""
from __future__ import annotations

import shutil

import pytest

import genesis_skills as gs
from genesis_agent.code_check import MismatchCheck, RunCheck
from genesis_agent.list_check import CacheCheck

FIB = "def fib(n):\n    if n < 2:\n        return n\n    return fib(n - 1) + fib(n - 2)\n"
WRONG = "def fib(n):\n    if n < 2:\n        return n\n    a, b = 0, 1\n    for _ in range(n - 1):\n        a, b = b, a + b\n    return a\n"
ASK = "fib(35) в f.py е много бавна. Направи я бърза."


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def turn(ws, ask, name, old, new):
    (ws / name).write_text(old, encoding="utf-8")
    c, m = RunCheck(ask, ws, brief=True), MismatchCheck()
    gs.parse_and_execute_tools(f"[READ_FILE: {name}]")
    for r in gs.parse_and_execute_tools(f"[WRITE_FILE: {name}]\n{new}[END_WRITE]"):
        c.observe(r)
    note = c.note()
    for r in gs.parse_and_execute_tools(note):
        c.observe(r)
        m.observe(r)
    return c, m, note


@pytest.mark.parametrize("ask, name, old, wrong, right", [
    (ASK, "f.py", FIB, WRONG, WRONG.replace("return a\n", "return b\n")),
    ("Optimize uniq in u.py", "u.py", "def uniq(items):\n    out = []\n    for x in items:\n        if x not in out:\n            out.append(x)\n    return out\n",
     "def uniq(items):\n    return sorted(set(items))\n", "def uniq(items):\n    return list(dict.fromkeys(items))\n"),
    ("Опрости pal в p.py", "p.py", "def pal(s):\n    for i in range(len(s)):\n        if s[i] != s[len(s) - 1 - i]:\n            return False\n    return True\n",
     "def pal(s):\n    return s != s[::-1]\n", "def pal(s):\n    return s == s[::-1]\n")])
def test_the_faster_function_returns_the_same(ws, ask, name, old, wrong, right):
    c, m, note = turn(ws, ask, name, old, wrong)
    assert "същото като старата" in note and m.due("Готово, бързо и точно.") and "expected" in m.note()
    shutil.rmtree(ws / "__pycache__", ignore_errors=True)     # същата дължина в същата секунда
    c, m, note = turn(ws, ask, name, old, right)
    assert "същото като старата" in note and not m.due("Готово.") and not c.due()


def test_the_comparison_is_run_once_without_the_model(ws):
    (ws / "f.py").write_text(FIB, encoding="utf-8")
    c = RunCheck(ASK, ws, brief=True)
    assert not c.shown()
    c.observe("[WRITE_FILE: f.py] ✓ записани 10 символа")
    (ws / "f.py").write_text(WRONG, encoding="utf-8")
    ran = gs.parse_and_execute_tools(c.shown())
    assert "3: expected 2, got 1" in ran[0] and not c.shown()
    c.observe(ran[0])
    c.observe("[EDIT_FILE: f.py] ✓ f.py — 1 замяна(и), +1/-1 реда")
    assert c.shown()                     # поправената се сравнява пак


@pytest.mark.parametrize("ask, old", [
    ("fib в f.py да връща 0 при отрицателно n", FIB), (ASK, FIB.replace("fib(n)", "fib(n, m)")), (ASK, FIB.replace("return n\n", 'return "$n"\n')),
    ("Направи f.py бърз", FIB)])
def test_no_comparison_when_it_is_unclear(ws, ask, old):
    (ws / "f.py").write_text(old, encoding="utf-8")
    c = RunCheck(ask, ws, brief=True)
    c.observe("[WRITE_FILE: f.py] ✓ записани 10 символа")
    assert "същото като старата" not in c.note()


RUN = '[RUN_CMD: python3 -c "{}print(fmt(1234.5))"]  (rc={})\n{}'


@pytest.mark.parametrize("first, still", [
    ("NameError: name 'fmt' is not defined", False),
    ('File "/w/m.py", line 2, in fmt\nTypeError: bad', True)])
def test_a_command_that_failed_by_itself_is_not_the_last_word(ws, first, still):
    (ws / "m.py").write_text("def fmt(x):\n    return str(x) + ' €'\n", encoding="utf-8")
    c = RunCheck("fmt(1234.5) в m.py да връща „1 234,50 €“.", ws, brief=True)
    c.observe("[EDIT_FILE: m.py] ✓ m.py — 1 замяна(и), +8/-1 реда")
    c.observe(RUN.format("", 1, first))
    assert c.due()
    c.observe('[RUN_CMD: python3 -c "print(1)"]  (rc=0)\n1')
    assert c.due()
    c.observe(RUN.format("from m import fmt; ", 0, "1 234,50 €"))
    assert c.due() is still


PATHS = "def paths(r, c):\n    if r == 1 or c == 1:\n        return 1\n    return paths(r - 1, c) + paths(r, c - 1)\n"


@pytest.mark.parametrize("ask, top, code", [
    (ASK, "", FIB), (ASK, '"""Числа."""\n\n\n', FIB), (ASK, "import math\n\n\n", FIB), ("Speed up paths in f.py", "", PATHS)])
def test_the_slow_recursion_remembers(ws, ask, top, code):
    (ws / "f.py").write_text(top + code, encoding="utf-8")
    c = CacheCheck(ask, ws)
    head = {"": "", "i": "import math\n", '"': top.rstrip() + "\n\n"}[top[:1]]
    want = f"{head}from functools import lru_cache\n\n\n@lru_cache(maxsize=None)\n{code}"
    assert "lru_cache" in c.hint() and f"[WRITE_FILE: f.py]\n{want}[END_WRITE]" in c.after(gs.parse_and_execute_tools("[READ_FILE: f.py]"))
    last = code.splitlines()[-1].split("return ")[1]
    fake = code.replace(f"    return {last}\n", f"    memo = {{}}\n    memo[1] = {last}\n    return memo[1]\n")
    gs.parse_and_execute_tools(f"[WRITE_FILE: f.py]\n{top}{fake}[END_WRITE]")
    assert "не помни" in c.wrong()
    gs.parse_and_execute_tools(c.shown("Вече е бърза."))
    assert (ws / "f.py").read_text(encoding="utf-8") == want and not c.wrong()


@pytest.mark.parametrize("new", [
    WRONG, "memo = {}\n\n\ndef fib(n):\n    if n < 2:\n        return n\n    if n not in memo:\n        memo[n] = fib(n - 1) + fib(n - 2)\n    return memo[n]\n",
    FIB.replace("fib(n):", "fib(n, memo={}):")])
def test_other_fast_versions_are_accepted(ws, new):
    (ws / "f.py").write_text(FIB, encoding="utf-8")
    c = CacheCheck(ASK, ws)
    (ws / "f.py").write_text(new, encoding="utf-8")
    assert c.name and not c.wrong()


@pytest.mark.parametrize("ask, code", [
    ("Какво прави fib в f.py?", FIB), (ASK, WRONG),
    (ASK, "def fib(n):\n    print(n)\n    return fib(n - 1) + fib(n - 2)\n"),
    (ASK, "def fib(xs, n):\n    return fib(xs, n - 1) + fib(xs, n - 2)\n"),
    (ASK, "def fib(n):\n    return [n] if n < 2 else fib(n - 1) + fib(n - 2)\n"), (ASK, "def fib(n:\n")])
def test_the_cache_is_only_for_plain_numbers(ws, ask, code):
    (ws / "f.py").write_text(code, encoding="utf-8")
    c = CacheCheck(ask, ws)
    assert not c.hint() and not c.wrong()
