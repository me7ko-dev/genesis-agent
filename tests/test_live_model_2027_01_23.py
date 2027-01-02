"""Двадесет и седма проба с жив qwen3:4b (2027-01-02): сгрешен номер на ред и изнесена, но невикана функция."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.list_check import CHECKS, ConstCheck, PulledCheck


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(gs, "CHANGED_NOW", set())
    return tmp_path


TODOS = "def a():\n    # TODO: кеш\n    return 1\n\n\ndef b():\n    return 2  # todo: грешки\n"


@pytest.mark.parametrize("ask, said", [
    ("Кои TODO има в w.py и на кои редове?", "TODO в w.py (2): ред 2: TODO: кеш; ред 7: todo: грешки."),
    ("List every FIXME in w.py", "FIXME в w.py (0): няма нито един."), ("Напиши кода за TODO в w.py", ""), ("Какво прави w.py?", "")])
def test_marks_have_exact_line_numbers(ws, ask, said):
    (ws / "w.py").write_text(TODOS, encoding="utf-8")
    hint = local_hint(ask, ws)
    assert said in hint and bool(said) is (" в w.py (" in hint)


REPORT = "def report(a, b):\n    print('----')\n    print('A:', a)\n    if b:\n        print('----')\n        print('B:', b)\n"
ASK = "Изнеси повтарящия се print('----') в r.py във функция line()."


@pytest.mark.parametrize("ask", [ASK, "Extract the repeated print('----') in r.py into a function line()."])
def test_the_extracted_function_is_called(ws, ask):
    (ws / "r.py").write_text(REPORT, encoding="utf-8")
    c = PulledCheck(ask, ws)
    assert "line()" in c.hint()
    ready = "def line():\n    print('----')\n\n\n" + REPORT.replace("print('----')", "line()")
    assert f"[WRITE_FILE: r.py]\n{ready}[END_WRITE]" in c.after(gs.parse_and_execute_tools("[READ_FILE: r.py]"))
    (ws / "r.py").write_text(REPORT + "\n\ndef line():\n    print('----')\n", encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: r.py]")
    assert "никъде не се вика" in c.wrong()
    gs.parse_and_execute_tools(c.shown("Добавена е."))
    assert (ws / "r.py").read_text(encoding="utf-8") == REPORT.replace("print('----')", "line()") + "\n\ndef line():\n    print('----')\n"
    assert not c.wrong()


@pytest.mark.parametrize("made", ["def line():\n    print(a)\n", "def line(x):\n    print('----')\n", "def line():\n    return '----'\n"])
def test_no_ready_file_when_it_is_not_word_for_word(ws, made):
    (ws / "r.py").write_text(REPORT, encoding="utf-8")
    c = PulledCheck(ASK, ws)
    (ws / "r.py").write_text(REPORT.replace("print('----')", "print(a)") + "\n\n" + made, encoding="utf-8")
    assert c.wrong() and not c.shown("Добавена е.") and "[WRITE_FILE" not in c.note()


def test_a_used_function_is_fine(ws):
    (ws / "r.py").write_text(REPORT, encoding="utf-8")
    c = PulledCheck(ASK, ws)
    (ws / "r.py").write_text("def line():\n    print('----')\n\n\n" + REPORT.replace("    print('----')", "    line()"), encoding="utf-8")
    assert not c.wrong() and not PulledCheck("Извади числата от r.py", ws).hint()


@pytest.mark.parametrize("old, taken", [(REPORT, True), (REPORT.replace("'A:'", "'Друго:'"), False)])
def test_the_old_version_before_the_new_one(ws, old, taken):
    (ws / "r.py").write_text(REPORT, encoding="utf-8")
    line, new = "def line():\n    print('----')\n", REPORT.replace("print('----')", "line()")
    gs.parse_and_execute_tools("[READ_FILE: r.py]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: r.py]\n{old}\n\n{line}\n\n{new}[END_EDIT]")
    text = (ws / "r.py").read_text(encoding="utf-8")
    if taken:
        assert text.count("def report") == 1 and text.count("line()") == 3 and "def line" in text
    else:
        assert "def line" not in text or "Друго" in text        # не е копие на сегашната — нищо не се маха мълком


def test_the_same_file_again_after_the_edit_is_not_an_error(ws):
    (ws / "n.txt").write_text("а\nб\n", encoding="utf-8")
    (ws / "r.py").write_text(REPORT, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: n.txt]\n[READ_FILE: r.py]")
    same = "[WRITE_FILE: n.txt]\nа\nб\n[END_WRITE]"
    first = "".join(gs.parse_and_execute_tools(same))
    assert "нищо не е сменено" in first and "отпреди малко" not in first       # още нищо не е правено
    new = REPORT.replace("'A:'", "'А:'")
    gs.parse_and_execute_tools(f"[WRITE_FILE: r.py]\n{new}[END_WRITE]")
    for again in (f"[WRITE_FILE: r.py]\n{new}[END_WRITE]", f"[EDIT_FILE: r.py]\n{new}[END_EDIT]"):
        said = "".join(gs.parse_and_execute_tools(again))
        assert "отпреди малко е записана" in said and "не е грешка" in said
    assert "отпреди малко" not in "".join(gs.parse_and_execute_tools(same))


def test_the_same_code_must_be_there_twice(ws):
    (ws / "r.py").write_text("def report():\n    print('----')\n", encoding="utf-8")
    c = PulledCheck(ASK, ws)
    assert not c.wrong() and not c.after(gs.parse_and_execute_tools("[READ_FILE: r.py]"))


@pytest.mark.parametrize("check", CHECKS)
@pytest.mark.parametrize("ask", ["", "здравей", "Какво прави r.py?", "смени x на 2 в r.py", "добави ред в няма.txt"])
def test_every_check_survives_a_request_that_is_not_for_it(ws, check, ask):
    """PulledCheck гърмеше точно тук (2027-01-02) и спираше хода — 26 паднали теста."""
    (ws / "r.py").write_text("x = 1\n", encoding="utf-8")
    c = check(ask, ws)
    assert not c.hint() and not c.wrong() and not c.due() and not c.warning()
    assert not c.shown("Готово.") and not c.after(["[READ_FILE: r.py]\nx = 1"])


PRICES = "def vat(x):\n    return x * 0.2\n\n\ndef total(x):\n    return x + x * 0.2, 'ДДС', 1.0, '0.2'\n"


@pytest.mark.parametrize("top, ask", [
    ("", "Изнеси 0.2 в p.py в константа VAT."), ("import json\n\n\n", "Изнеси 0.2 от p.py в константа VAT"),
    ('"""Цени."""\n\n\n', "Extract 0.2 in p.py into a constant VAT.")])
def test_a_constant_replaces_every_number(ws, top, ask):
    (ws / "p.py").write_text(top + PRICES, encoding="utf-8")
    c = ConstCheck(ask, ws)
    want = (top.strip() + "\n\n" if top else "") + "VAT = 0.2\n\n\n" + PRICES.replace("* 0.2", "* VAT")
    assert "VAT = 0.2" in c.hint() and f"[WRITE_FILE: p.py]\n{want}[END_WRITE]" in c.after(gs.parse_and_execute_tools("[READ_FILE: p.py]"))
    gs.parse_and_execute_tools(f"[WRITE_FILE: p.py]\n{top}{PRICES}\n\nVAT = 0.2\n[END_WRITE]")
    assert "0.2 още стои" in c.wrong()
    gs.parse_and_execute_tools(c.shown("Изнесена е."))
    assert (ws / "p.py").read_text(encoding="utf-8") == want and not c.wrong()


@pytest.mark.parametrize("ask, code", [
    ("Изнеси 0.3 в p.py в константа VAT.", PRICES), ("Изнеси 0.2 в p.py в константа VAT.", "VAT = 1\n" + PRICES),
    ("Изнеси 0.2 и 0.3 в p.py в константа VAT.", PRICES), ("Изнеси 0.2 в p.py в константа VAT.", "def f(x):\n    return f'{x * 0.2}'\n"),
    ("Каква е константата VAT в p.py?", PRICES)])
def test_unclear_constants_are_left_alone(ws, ask, code):
    (ws / "p.py").write_text(code, encoding="utf-8")
    c = ConstCheck(ask, ws)
    assert not c.hint() and not c.wrong()


def test_the_column_after_cyrillic(ws):
    (ws / "p.py").write_text("def f(x):\n    return ('ДДС', x * 0.2)\n", encoding="utf-8")
    c = ConstCheck("Изнеси 0.2 в p.py в константа VAT.", ws)
    assert "return ('ДДС', x * VAT)" in c.after(gs.parse_and_execute_tools("[READ_FILE: p.py]"))
