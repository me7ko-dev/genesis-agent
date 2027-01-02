"""„Защо words('a  b') връща 3?“ се смята от Genesis (жив qwen3:4b, 2027-01-02: 130 s и „функцията връща 2“)."""
from __future__ import annotations

import runpy

import pytest

from genesis_agent.call_trace import call_hint
from genesis_agent.claim_check import local_hint

CODE = '''import os


def sum(xs):
    return 7


def words(text):
    return len(text.split(" "))


def avg(xs):
    s = 0
    for x in xs:
        s += x
    return s / len(xs)


def mid(xs):
    xs.sort()
    return xs[len(xs) // 2]


def up(t, n=2):
    return [w.upper() for w in t.split() if len(w) > n]


def big(n):
    return "a" * n


def pad(n):
    return "%99999999d" % n


def ran(t):
    return os.system(t)


def ev(t):
    return eval(t)


def dunder(t):
    return t.__class__


def mine(xs):
    return sum(xs)


def keep(x, seen=[]):
    seen.append(x)
    return seen


def order(t):
    return list(set(t))


def spin(n):
    while True:
        n += 1


def rows(n):
    return [0 for a in range(n)]
'''


@pytest.mark.parametrize("ask, said", [
    ("Защо words('a  b') в t.py връща 3?", "→ 3. Стъпките: text.split(' ') → ['a', '', 'b']; len(text.split(' ')) → 3."),
    ("Какво връща avg([1, 2, 6]) в t.py?", "→ 3.0. Стъпките: след цикъла s = 9;"),
    ("Защо avg([]) в t.py гърми?", "→ грешка ZeroDivisionError: division by zero."),
    ("Why does mid([4, 1, 3, 2]) in t.py return 3?", "→ 3. Стъпките: след xs.sort() xs = [1, 2, 3, 4];"),
    ("Какво дава up('ab abc d') в t.py", "→ ['ABC'].")])
def test_the_call_is_worked_out(tmp_path, ask, said):
    (tmp_path / "t.py").write_text(CODE, encoding="utf-8")
    assert said in local_hint(ask, tmp_path)


@pytest.mark.parametrize("call", ["big(10000000)", "pad(1)", "ran('ls')", "ev('1+1')", "dunder('a')", "mine([1, 2])", "keep(1)", "order('abc')", "spin(1)", "rows(99999999)",
                                  "words(name)", "words()", "words('a', 'b')", "nope(1)"])
def test_what_is_not_surely_known_is_not_told(tmp_path, call):
    (tmp_path / "t.py").write_text(CODE, encoding="utf-8")
    assert call_hint(f"Какво връща {call} в t.py?", tmp_path) == []


def test_only_for_a_question(tmp_path):
    (tmp_path / "t.py").write_text(CODE, encoding="utf-8")
    assert call_hint("Добави в t.py тест за words('a  b')", tmp_path) == []


@pytest.mark.parametrize("name, args", [("words", ["a  b", "", " x "]), ("avg", [[1, 2, 6], [0.5]]), ("mid", [[4, 1, 3, 2]]), ("up", ["ab abc d", "", "hello big world"])])
def test_the_same_as_python(tmp_path, name, args):
    (tmp_path / "t.py").write_text(CODE, encoding="utf-8")
    real = runpy.run_path(str(tmp_path / "t.py"))
    for arg in args:
        hint = call_hint(f"Какво връща {name}({arg!r}) в t.py?", tmp_path)[0]
        assert f"→ {real[name](arg)!r}." in hint


@pytest.mark.parametrize("ask, told", [
    ("words в t.py брои грешно при двойни интервали. Поправи я.", ".split()` без аргумент"), ("slug в t.py да маха и препинателните знаци", "re.sub(r\"[^\\w\\s]\""),
    ("words в t.py брои грешно. Поправи я.", ""), ("Добави препинателните знаци в t.py", "")])
def test_the_ready_expression(tmp_path, ask, told):
    from genesis_agent.file_facts import text_recipe_hint
    (tmp_path / "t.py").write_text(CODE, encoding="utf-8")
    hint = " ".join(text_recipe_hint(ask, tmp_path))
    assert told in hint and bool(hint) is bool(told)
