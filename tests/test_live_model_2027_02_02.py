"""Тридесет и девета проба с жив qwen3:4b (2027-01-02): дати в друг формат, таблица от CSV в страница."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent.list_check import DatesCheck, PageTableCheck

PEOPLE = "name,born\nАна,15.03.1990\nБоян,1.12.1985\n"
ISO = "name,born\nАна,1990-03-15\nБоян,1985-12-01\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def read(ws, name):
    return (ws / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("new, taken", [
    (ISO, True), (ISO.rsplit("Боян", 1)[0], False), (ISO.replace("Ана", "Вера"), False), (ISO.replace("1985-12-01", "…"), False)])
def test_a_table_with_one_new_column(ws, new, taken):
    (ws / "p.csv").write_text(PEOPLE, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: p.csv]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: p.csv]\n{new}[END_EDIT]")
    assert read(ws, "p.csv") == (new if taken else PEOPLE)


@pytest.mark.parametrize("ask, was, want", [
    ("Смени датите в p.csv във формат ГГГГ-ММ-ДД.", PEOPLE, ISO), ("Convert the dates in p.csv to YYYY-MM-DD", PEOPLE, ISO),
    ("Датите в p.csv да са ДД.ММ.ГГГГ", ISO, PEOPLE.replace(",1.12", ",01.12")), ("Датите в p.csv да са във формат ISO", "x\n31.02.2026 и 1.2.2026\n", "x\n31.02.2026 и 2026-02-01\n")])
def test_the_dates_are_converted(ws, ask, was, want):
    (ws / "p.csv").write_text(was, encoding="utf-8")
    c = DatesCheck(ask, ws)
    assert "датите още не са" in c.after(gs.parse_and_execute_tools("[READ_FILE: p.csv]"))
    gs.parse_and_execute_tools(c.shown("Сменени са."))
    assert read(ws, "p.csv") == want and not c.wrong()


@pytest.mark.parametrize("ask", ["Датите в p.csv след 1.1.1990 да са ГГГГ-ММ-ДД", "Смени само първата от датите в p.csv на YYYY-MM-DD", "Кои дати в p.csv са ГГГГ-ММ-ДД?",
                                 "Напиши функция, която да направи датите от p.csv в YYYY-MM-DD"])
def test_other_requests_about_dates(ws, ask):
    (ws / "p.csv").write_text(PEOPLE, encoding="utf-8")
    assert not DatesCheck(ask, ws).wrong()


PAGE = '<!DOCTYPE html>\n<html lang="bg">\n<body>\n<h1>Цени</h1>\n</body>\n</html>\n'
SHOW = "Покажи данните от c.csv като таблица в index.html."


def _shop(ws, page: str = PAGE) -> None:
    (ws / "index.html").write_text(page, encoding="utf-8")
    (ws / "c.csv").write_text("Стока,Цена\nХляб,1.50\nСол & пипер,2.80\n", encoding="utf-8")


def test_the_table_is_in_the_page(ws):
    _shop(ws)
    c = PageTableCheck(SHOW, ws)
    assert "прочети c.csv и index.html" in c.hint()
    assert "още няма таблица" in c.after(gs.parse_and_execute_tools("[READ_FILE: index.html]"))
    gs.parse_and_execute_tools(c.shown("Съдържа таблицата."))
    now = read(ws, "index.html")
    assert "<td>Сол &amp; пипер</td><td>2.80</td>" in now and now.count("<h1>Цени</h1>") == 1 and not c.wrong()
    (ws / "index.html").write_text(now.replace("<td>1.50</td>", "<td>1.60</td>"), encoding="utf-8")
    assert "липсват: 1.50" in c.wrong()


@pytest.mark.parametrize("ask, page", [
    (SHOW, PAGE.replace("<h1>", "<table></table><h1>")), ("Покажи само първите 3 реда от c.csv като таблица в index.html", PAGE), ("Какво има в c.csv и index.html?", PAGE)])
def test_pages_that_are_left_alone(ws, ask, page):
    _shop(ws, page)
    assert not PageTableCheck(ask, ws).wrong()


def test_a_table_filled_by_a_script(ws):
    _shop(ws)
    c = PageTableCheck(SHOW, ws)
    (ws / "index.html").write_text(PAGE.replace("</body>", "<script>fetch('c.csv')</script></body>"), encoding="utf-8")
    assert not c.wrong()
