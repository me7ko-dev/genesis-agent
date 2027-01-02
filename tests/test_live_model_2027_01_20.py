"""Двадесет и четвърта проба с жив qwen3:4b (2027-01-02): „добави“ изтри старите редове."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.file_facts import column_hint
from genesis_agent.list_check import AddCheck, ClassCheck, MutatesCheck


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


ASK = "Добави към n.txt числата от 4 до 20, по едно на ред."
NEW = "".join(f"{i}\n" for i in range(4, 21))


@pytest.mark.parametrize("ask", [ASK, "Допиши числата от 4 до 20 в n.txt", "Append the numbers 4 to 20 to n.txt"])
def test_added_rows_do_not_replace_the_old_ones(ws, ask):
    (ws / "n.txt").write_text("1\n2\n3\n", encoding="utf-8")
    c = AddCheck(ask, ws)
    assert not c.wrong() and not c.after(gs.parse_and_execute_tools("[READ_FILE: n.txt]"))
    got = c.after(gs.parse_and_execute_tools(f"[WRITE_FILE: n.txt]\n{NEW}[END_WRITE]"))
    assert "1 | 2 | 3" in c.wrong() and "[WRITE_FILE: n.txt]\n1\n2\n3\n4\n" in got
    gs.parse_and_execute_tools(c.shown("Добавени са, всички останали редове са запазени."))
    assert (ws / "n.txt").read_text(encoding="utf-8") == "1\n2\n3\n" + NEW and not c.wrong()


def test_one_lost_row_is_named_but_not_put_back_by_guess(ws):
    (ws / "n.txt").write_text("а\nб\nв\n", encoding="utf-8")
    c = AddCheck("Добави г в n.txt", ws)
    (ws / "n.txt").write_text("а\nв\nг\n", encoding="utf-8")
    assert "изчезнаха: б" in c.wrong() and c.shown("Готово.") == "" and "б" in c.note() and "[WRITE_FILE" not in c.note()


@pytest.mark.parametrize("name, was, now, ask", [
    ("n.txt", "а\nб\n", "а\nб\nв\n", "Добави в в n.txt"), ("n.txt", "а\nб\n", "в\n", "Добави в в n.txt и махни останалото"),
    ("t.csv", "n,v\nа,1\n", "n,v,w\nа,1,2\n", "Добави колона w в t.csv"), ("n.txt", "а\nб\n", "- а\n- б\n", "Добави тире пред всеки ред в n.txt"),
    ("n.txt", "б\nа\n", "а\nб\nв\n", "Добави в в n.txt и подреди по азбучен ред"), ("n.txt", "а\n", "а,\nб\n", "Смени n.txt"),
    ("n.txt", "x=1\n", "x=2\n", "Добави 1 към числото в n.txt"), ("a.py", "x = 1\n", "y = 1\n", "Добави y в a.py")])
def test_other_changes_are_not_lost_rows(ws, name, was, now, ask):
    (ws / name).write_text(was, encoding="utf-8")
    c = AddCheck(ask, ws)
    (ws / name).write_text(now, encoding="utf-8")
    assert not c.wrong()


MEDIAN = "def median(xs):\n    xs.sort()\n    return xs[len(xs) // 2]\n"


@pytest.mark.parametrize("code, ask, hint", [
    (MEDIAN, "median в st.py греши при четен брой числа и разбърква подадения списък. Поправи я.", "xs = sorted(xs)"),
    (MEDIAN, "median in st.py modifies its input list. Fix it.", "xs = sorted(xs)"),
    ("def last(xs):\n    return xs.pop()\n", "last в st.py променя входния списък. Поправи я.", "xs = list(xs)")])
def test_a_function_that_changes_its_argument(ws, code, ask, hint):
    (ws / "st.py").write_text(code, encoding="utf-8")
    c = MutatesCheck(ask, ws)
    assert hint in c.hint() and "ред 2" in c.hint() and c.due() and hint in c.note()
    name = code[4:code.index("(")]
    (ws / "st.py").write_text(code.replace("):\n", f"):\n    {hint}\n"), encoding="utf-8")
    assert not c.wrong(), name


@pytest.mark.parametrize("code, ask", [
    (MEDIAN, "median в st.py греши при четен брой числа. Поправи я."), (MEDIAN.replace("xs.sort()", "xs = sorted(xs)"), "median в st.py променя подадения списък?"),
    (MEDIAN, "Нека median в st.py подрежда подадения списък на място."), ("def f(a):\n    b = []\n    b.append(a)\n    return b\n", "f в st.py променя подадения списък. Поправи я.")])
def test_functions_that_may_change_their_argument(ws, code, ask):
    (ws / "st.py").write_text(code, encoding="utf-8")
    c = MutatesCheck(ask, ws)
    assert not c.hint() and not c.wrong()


NAV = ('<nav class="menu"><a href="index.html">Начало</a> <a href="about.html">За нас</a></nav>\n'
       '<link rel="stylesheet" href="s.css">\n')


@pytest.mark.parametrize("ask", ["Направи активната връзка „Начало“ в index.html удебелена чрез клас active в s.css.",
                                 'Make the link "Начало" in index.html bold with a class active in s.css'])
def test_a_css_class_must_be_on_the_element(ws, ask):
    (ws / "index.html").write_text(NAV, encoding="utf-8")
    (ws / "s.css").write_text(".menu a {\n  color: black;\n}\n", encoding="utf-8")
    c = ClassCheck(ask, ws)
    ready = '<a href="index.html" class="active">Начало</a>'
    assert ready in c.hint() and "index.html" in c.hint()
    (ws / "s.css").write_text(".menu a.active {\n  font-weight: bold;\n}\n", encoding="utf-8")
    assert "index.html" in c.wrong() and ready in c.note()
    gs.parse_and_execute_tools(c.shown("Класът е добавен."))
    assert (ws / "index.html").read_text(encoding="utf-8") == NAV.replace('<a href="index.html">Начало</a>', ready) and not c.wrong()
    (ws / "s.css").write_text(".menu a {\n  color: black;\n}\n.active-tab { top: 0; }\n", encoding="utf-8")
    assert "s.css" in c.wrong() and ".active" in c.note() and "[EDIT_FILE" not in c.note() and not c.shown("Готово.")


@pytest.mark.parametrize("html, ask", [
    (NAV.replace('"index.html">Н', '"index.html" class="active">Н'), "Направи „Начало“ в index.html удебелена чрез клас active в s.css."),
    (NAV + "<p>Начало</p>\n", "Направи „Начало“ в index.html удебелена чрез клас active в s.css."),
    (NAV, "Махни клас active от „Начало“ в index.html и s.css."), (NAV, "Обясни какво прави клас active на „Начало“ в index.html.")])
def test_unclear_classes_are_left_alone(ws, html, ask):
    (ws / "index.html").write_text(html, encoding="utf-8")
    (ws / "s.css").write_text(".active { color: red; }\n", encoding="utf-8")
    c = ClassCheck(ask, ws)
    assert not c.hint() and not c.wrong()


@pytest.mark.parametrize("ask, said", [
    ("valid_email в v.py приема 'a@' и '@b.bg'. Направи проверката истинска.", True),
    ("valid_email in v.py accepts 'a@'. Fix it.", True), ("Нека valid_email в v.py приема 'a@'.", False),
    ("valid_email в v.py трябва да приема 'a@'. Поправи я.", False), ("valid_email в v.py приема 'a@'. Поправи документацията.", False),
    ("valid_email в v.py не приема 'a+b@c.bg'. Поправи я.", False)])
def test_what_it_accepts_today_is_the_mistake(ws, ask, said):
    (ws / "v.py").write_text("def valid_email(s):\n    return '@' in s\n", encoding="utf-8")
    hint = local_hint(ask, ws)
    assert ("трябва да отхвърля" in hint and "'a@'" in hint) is said


@pytest.mark.parametrize("now, taken", [
    (NAV.replace('"index.html">', '"index.html" class="active">'), True),
    (NAV.splitlines()[0].replace("Начало", "Дом") + "\n", False), (NAV.replace(" <a href=\"about.html\">За нас</a>", "…"), False)])
def test_every_row_has_its_own_new_row(ws, now, taken):
    (ws / "index.html").write_text(NAV, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: index.html]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: index.html]\n{now}[END_EDIT]")
    assert (ws / "index.html").read_text(encoding="utf-8") == (now if taken else NAV)


CSS = ".menu a {\n  color: black;\n}\n"


@pytest.mark.parametrize("extra", [".menu a.active {\n  font-weight: bold;\n}\n", ""])
def test_the_new_text_on_both_sides(ws, extra):
    (ws / "s.css").write_text(CSS, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: s.css]")
    new = CSS + extra
    got = gs.parse_and_execute_tools(f"[EDIT_FILE: s.css]\n{new}---GENESIS-REPLACE-WITH---\n{new}[END_EDIT]")
    assert (ws / "s.css").read_text(encoding="utf-8") == new and ("✓" in "".join(got)) is bool(extra)


SUMS = "day,sum\n" + "".join(f"{i},{i * 7 % 50}\n" for i in range(1, 61))


@pytest.mark.parametrize("ask, said", [
    ("В кой ден от s.csv сборът е най-голям?", "най-голямото е при day 7, 57."), ("Which day in s.csv has the lowest sum?", "най-малкото е при day 50."),
    ("Каква е общата сума в s.csv?", "сума 1460")])
def test_the_row_with_the_largest_value_is_named(ws, ask, said):
    (ws / "s.csv").write_text(SUMS, encoding="utf-8")
    hint = "".join(column_hint(ask, ws))
    assert said in hint and ("при day" in hint) is ("day" in said)


def test_two_value_columns_stay_unclear(ws):
    (ws / "s.csv").write_text("day,a,b\n1,2,3\n2,3,4\n", encoding="utf-8")
    assert not column_hint("В кой ден от s.csv е най-голямо?", ws)
