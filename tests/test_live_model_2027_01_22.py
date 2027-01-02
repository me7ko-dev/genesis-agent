"""Двадесет и шеста проба с жив qwen3:4b (2027-01-02): бутон без код и призната, но оставена грешка."""
from __future__ import annotations

import pytest

from genesis_agent.claim_check import local_hint, unfinished_promise
from genesis_agent.code_check import RunCheck
from genesis_agent.list_check import ButtonCheck

PAGE = '<html lang="bg">\n<body>\n<p id="n">0</p>\n<button id="b">+1</button>\n<script src="app.js"></script>\n</body>\n</html>\n'
JS = "let n = 0;\ndocument.getElementById('b').onclick = () => {\n  n += 1;\n};\n"
ASK = "Добави бутон „Нулирай“ в index.html, който връща брояча на 0."


def page(ws, ask=ASK, js=JS):
    (ws / "index.html").write_text(PAGE, encoding="utf-8")
    (ws / "app.js").write_text(js, encoding="utf-8")
    return ButtonCheck(ask, ws)


def put(ws, button):
    (ws / "index.html").write_text(PAGE.replace("<script", button + "\n<script"), encoding="utf-8")


@pytest.mark.parametrize("ask", [ASK, "Add a Reset button in index.html that sets the counter to 0."])
def test_a_button_needs_its_code(tmp_path, ask):
    c = page(tmp_path, ask)
    assert "app.js" in c.hint() and not c.wrong()
    put(tmp_path, '<button id="reset">Нулирай</button>')
    assert c.due() and "app.js" in c.note() and "getElementById('reset')" in c.note()
    (tmp_path / "app.js").write_text(JS + "document.getElementById('reset').onclick = () => { n = 0; };\n", encoding="utf-8")
    assert not c.wrong()


@pytest.mark.parametrize("button, js", [
    ('<button onclick="n = 0">Нулирай</button>', JS), ('<form action="/r"><button>Нулирай</button></form>', JS),
    ('<button id="reset">Нулирай</button>', JS + "document.querySelectorAll('button').forEach(b => b.onclick = go);\n"),
    ('<button id="reset">Нулирай</button>', JS + "document.body.onclick = e => go(e.target);\n"),
    ('<button id="reset">Нулирай</button><script src="https://cdn.example.com/x.js"></script>', JS),
    ('<button id="r">Нулирай</button><script>r.onclick = () => { n = 0; };</script>', JS)])
def test_buttons_that_may_work(tmp_path, button, js):
    c = page(tmp_path, js=js)
    put(tmp_path, button)
    assert not c.wrong()


def test_only_its_looks(tmp_path):
    c = page(tmp_path, "Добави бутон „Купи“ в index.html.")
    put(tmp_path, "<button>Купи</button>")
    assert not c.wrong()


@pytest.mark.parametrize("text, said", [
    ("За `fmt(3665)` се получава `61:05`, което е грешно. Имаме грешка. 🚨\n\nТрябва да се промени функцията.  \nЩе се промени `d.py`.", True),
    ("The result is wrong. I will fix d.py now.", True), ("Готово. След рестарт темата ще се смени.", False),
    ("Има грешка в d.py. Ако искаш, ще я поправя.", False), ("Имаше грешка в d.py. Ще се промени само при нов запис. Вече работи.", False)])
def test_an_admitted_mistake_is_not_the_end(text, said):
    assert bool(unfinished_promise(text)) is said


@pytest.mark.parametrize("ask, said", [
    ("fmt(65) в d.py дава 1:5, а трябва 1:05. Над час да е 1:01:05.", "65 секунди → 1:05; 3665 секунди → 1:01:05"),
    ("fmt in d.py: seconds to 2:00:09", "7209 секунди → 2:00:09"), ("Срещата в d.py е в 10:30, до час.", ""),
    ("Лог от d.py в 10:02:33 гърми", ""), ("Колко секунди са 1:01:05?", "")])
def test_lengths_of_time_are_counted(tmp_path, ask, said):
    (tmp_path / "d.py").write_text("def fmt(seconds):\n    return str(seconds)\n", encoding="utf-8")
    hint = local_hint(ask, tmp_path)
    assert said in hint and ("секунди →" in hint) is bool(said)
    assert ("1:05, не 0:01:05" in hint) is ("1:05;" in said)


def test_reading_the_new_code_again_offers_the_run(tmp_path):
    file = tmp_path / "d.py"
    file.write_text("def fmt(seconds):\n    return str(seconds)\n", encoding="utf-8")
    read, edit = f"[READ_FILE: {file}]\ndef fmt(seconds): …", f"[EDIT_FILE: {file}] ✓ {file} — 1 замяна(и), +1/-1 реда"
    for brief in (True, False):
        c = RunCheck("fmt в d.py", tmp_path, brief=brief)
        assert not c.after([read])                      # още нищо не е записано
        c.observe(edit)
        assert bool(c.after([edit])) is brief           # от 2027-01-02 още със записа: „готово“ преди пробата струваше 21 s
        assert ("import d; print(d.fmt(" in c.after([read])) is brief
        assert c.due()                                  # и в края пак се пита, ако не го пусне
        c.observe('[RUN_CMD: python3 -c "import d; print(d.fmt(65))"]  (rc=0)\n1:05')
        assert not c.after([read])
