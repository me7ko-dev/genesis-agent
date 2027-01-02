"""Тридесет и втора проба с жив qwen3:4b (2027-01-02): сбор по клиент, меню на двете страници, номера от 10 цифри."""
from __future__ import annotations

import re

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.list_check import MenuCheck

ASK = "Направи about.html в същия вид като index.html, със заглавие „За нас“, и добави връзка към нея в менюто на двете страници."


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_totals_per_client(ws):
    (ws / "o.csv").write_text("client,sum\nАна,10\nБоян,5\nАна,7\nВера,1\nБоян,20\n", encoding="utf-8")
    hint = local_hint("Кой клиент в o.csv е похарчил най-много общо и колко?", ws)
    assert "от най-много към най-малко: Боян 25, Ана 17, Вера 1" in hint and "най-голямото е при" not in hint
    (ws / "o.csv").write_text("client,sum\nАна,10\nБоян,5\n", encoding="utf-8")
    assert "най-голямото е при client Ана" in local_hint("Кой клиент в o.csv е похарчил най-много общо и колко?", ws)


@pytest.mark.parametrize("menu, added", [
    ('<nav><a href="index.html">Начало</a></nav>', '<nav><a href="index.html">Начало</a><a href="about.html">За нас</a></nav>'),
    ('<nav>\n  <ul>\n    <li class="x"><a class="active" href="index.html">Начало</a></li>\n  </ul>\n</nav>',
     '<nav>\n  <ul>\n    <li class="x"><a class="active" href="index.html">Начало</a></li>\n    <li><a href="about.html">За нас</a></li>\n  </ul>\n</nav>')])
def test_the_link_is_in_both_menus(ws, menu, added):
    page = f"<!DOCTYPE html>\n<html lang=\"bg\">\n<body>\n{menu}\n<h1>Начало</h1>\n</body>\n</html>\n"
    (ws / "index.html").write_text(page, encoding="utf-8")
    c = MenuCheck(ASK, ws)
    gs.parse_and_execute_tools("[READ_FILE: index.html]")
    assert not c.wrong()
    about = page.replace("<h1>Начало", "<h1>За нас")
    result = gs.parse_and_execute_tools(f"[WRITE_FILE: about.html]\n{about}[END_WRITE]")
    assert "index.html — в менюто още няма връзка към about.html" in c.after(result)
    gs.parse_and_execute_tools(c.shown("Готово."))
    assert (ws / "index.html").read_text(encoding="utf-8") == page.replace(menu, added)
    gs.parse_and_execute_tools("[READ_FILE: about.html]")
    assert c.due()
    gs.parse_and_execute_tools(c.shown("Готово."))
    assert (ws / "about.html").read_text(encoding="utf-8") == about.replace(menu, added) and not c.wrong()


@pytest.mark.parametrize("ask, index", [
    ("Направи about.html като index.html.", "<nav><a href='index.html'>Н</a></nav>"), (ASK, "<h1>Без меню</h1>"),
    (ASK, "<nav><a href='./about.html'>За нас</a></nav>")])
def test_menus_that_are_left_alone(ws, ask, index):
    (ws / "index.html").write_text(index, encoding="utf-8")
    c = MenuCheck(ask, ws)
    (ws / "about.html").write_text("<nav><a href='about.html'>За нас</a></nav>", encoding="utf-8")
    assert not c.wrong() and not c.shown("Готово.")


@pytest.mark.parametrize("ask", ["phones да връща номера: 10 цифри, започват с 08.", "numbers with 10 digits that start with 08", "започват с 08 и са 10 цифри"])
def test_the_digits_are_counted(ws, ask):
    found = re.search(r"в текст — (\S+),", local_hint(ask, ws))[1]
    assert re.findall(found, "тел 0888123456, 088812345, 08881234567") == ["0888123456"]


def test_digits_without_a_start(ws):
    assert "regex" not in local_hint("Паролата да е поне 10 цифри", ws)
