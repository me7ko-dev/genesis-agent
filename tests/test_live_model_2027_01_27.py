"""Тридесет и първа проба с жив qwen3:4b (2027-01-02): опция на грешното място и числа от CSV, сравнени като текст."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.code_check import RunCheck

ALL = """def read(p):
    return open(p).read()


def count(t):
    return len(t.split())


if __name__ == '__main__':
    import sys
    print(count(read(sys.argv[1])))
"""
REP = """import csv

with open('s.csv', encoding='utf-8') as f:
    rows = list(csv.DictReader(f))
print(max(rows, key=lambda r: r['sum'])['name'])
"""


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "all.py").write_text(ALL, encoding="utf-8")
    (tmp_path / "s.csv").write_text("name,sum\nАна,90\nБоян,1200\n", encoding="utf-8")
    return tmp_path


def test_the_option_goes_where_the_arguments_are_read(ws):
    ask = "Добави в all.py опция --lines, която брои редовете вместо думите."
    assert "ред 11: `print(count(read(sys.argv[1])))`" in local_hint(ask, ws)
    c = RunCheck(ask, ws, brief=True)
    c.observe("[EDIT_FILE: all.py] ✓ all.py — 1 замяна(и), +4/-1 реда")
    assert "all.py all.py] и" in (said := c.note()) and "all.py --lines all.py]" in said
    (ws / "all.py").write_text(ALL.replace("open(p).read()", "open(p, 'w').write('')"), encoding="utf-8")
    c = RunCheck(ask, ws, brief=True)
    c.observe("[EDIT_FILE: all.py] ✓ all.py — 1 замяна(и), +4/-1 реда")
    assert "all.py all.py" not in c.note()          # би презаписал себе си


@pytest.mark.parametrize("code, told", [
    (REP, True), (REP.replace("max(", "sorted(").replace(")['name']", ")[0]['name']"), True),
    (REP.replace("r['sum']", "int(r['sum'])"), False), (REP.replace("r['sum']", "r['name']"), False),
    (REP.replace("'s.csv'", "'няма.csv'"), False), ("def (:\n", False)])
def test_numbers_from_a_csv_are_text(ws, code, told):
    (ws / "rep.py").write_text(code, encoding="utf-8")
    hint = local_hint("rep.py трябва да казва кой има най-голяма сума, а казва Ана. Оправи го.", ws)
    assert ("Трябва float(r['sum'])" in hint) == told


@pytest.mark.parametrize("old, new, said", [
    ("r['sum'])['name'])", "float(r['sum'])['name'])", "ред 5: `print(max(rows, key=lambda r: float(r['sum'])['name'])`"),
    ("as f:", "as f", "ред 3: `with open"), ("import csv\n", "", "Липсва разделителят")])
def test_the_missing_bracket_is_named(ws, old, new, said):
    (ws / "rep.py").write_text(REP, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: rep.py]")
    body = REP.replace(old, new) if new else "    rows = list(csv.DictReader(f)\n"
    result = gs.parse_and_execute_tools(f"[EDIT_FILE: rep.py]\n{body}[END_EDIT]")[0]
    assert said in result and ("Липсва разделителят" in result) == (not new)
    assert (ws / "rep.py").read_text(encoding="utf-8") == REP
