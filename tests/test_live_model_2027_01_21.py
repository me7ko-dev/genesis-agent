"""Двадесет и пета проба с жив qwen3:4b (2027-01-02): „изпълнено и проверено“ без нито един запис."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent.list_check import MoveDefCheck, PhoneCheck
from genesis_agent.unchanged_check import UnchangedCheck


@pytest.mark.parametrize("ask, change", [
    ("initials('Ана') в names.py гърми. Да работи и с едно име, и с три.", True),
    ("fetch в names.py да опитва до 3 пъти при ConnectionError.", True), ("Нека initials в names.py връща главни букви.", True),
    ("initials in names.py should accept one name.", True), ("initials('Ана') в names.py трябва да връща А.", True),
    ("Прочети names.py да видим какво прави.", False), ("Да видим names.py", False), ("Нека не пипаме names.py", False),
    ("Да работи ли names.py с едно име?", False), ("Искам да разбера names.py", False), ("names.py гърми", False),
    ("Отвори names.py. Да проверим дали е наред.", False), ("Кажи ми за names.py", False), ("Let me see names.py", False)])
def test_a_wish_is_also_a_change(tmp_path, ask, change):
    (tmp_path / "names.py").write_text("def initials(name):\n    return name[0]\n", encoding="utf-8")
    c = UnchangedCheck(ask, tmp_path)
    c.observe("[READ_FILE: names.py]\ndef initials(name): …")
    assert c.due("Това е изпълнено и проверено.") is change


MODELS = ("import json\n\n\nclass User:\n    def __init__(self, name):\n        self.name = name\n\n\n"
          "# Поръчка\nclass Order:\n    def __init__(self, user, total):\n        self.user = user\n        self.total = json.dumps(total)\n")
APP = "from models import Order, User\n\nprint(Order(User('Ана'), 5).user.name)\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "models.py").write_text(MODELS, encoding="utf-8")
    (tmp_path / "app.py").write_text(APP, encoding="utf-8")
    return tmp_path


def moved(ws):
    assert (ws / "app.py").read_text(encoding="utf-8") == APP.replace("from models import Order, User", "from models import User\nfrom orders import Order")
    assert (ws / "models.py").read_text(encoding="utf-8") == "class User:\n    def __init__(self, name):\n        self.name = name\n"
    text = (ws / "orders.py").read_text(encoding="utf-8")
    assert text.startswith("import json\n\n\n# Поръчка\nclass Order:") and "class User" not in text


ASK = "Премести класа Order от models.py в нов файл orders.py и оправи вноса в app.py."


@pytest.mark.parametrize("ask", [ASK, "Изнеси Order от models.py в orders.py", "Move the class Order from models.py to a new file orders.py"])
def test_a_class_is_moved_not_copied(ws, ask):
    c = MoveDefCheck(ask, ws)
    got = c.after(gs.parse_and_execute_tools("[READ_FILE: models.py]"))
    assert "[WRITE_FILE: orders.py]" in got and "[EDIT_FILE: app.py]" in got
    gs.parse_and_execute_tools(c.shown("Преместен е."))
    moved(ws)
    assert not c.wrong()


def test_the_copied_class_goes_back(ws):
    c = MoveDefCheck(ASK, ws)
    (ws / "orders.py").write_text(MODELS, encoding="utf-8")
    (ws / "app.py").write_text(APP.replace("models", "orders"), encoding="utf-8")
    assert all(n in c.wrong() for n in ("models.py", "orders.py", "app.py"))
    gs.parse_and_execute_tools("[READ_FILE: models.py]\n[READ_FILE: orders.py]")
    gs.parse_and_execute_tools(c.shown("Преместен е."))
    moved(ws)


def test_the_old_file_still_uses_it(ws):
    (ws / "models.py").write_text("def tax(x):\n    return x * 2\n\n\ndef bill(x):\n    return tax(x) + x\n", encoding="utf-8")
    (ws / "app.py").write_text("print(1)\n", encoding="utf-8")
    c = MoveDefCheck("Премести функцията tax от models.py в rates.py.", ws)
    gs.parse_and_execute_tools("[READ_FILE: models.py]")
    gs.parse_and_execute_tools(c.shown("Готово."))
    assert (ws / "models.py").read_text(encoding="utf-8") == "from rates import tax\n\n\ndef bill(x):\n    return tax(x) + x\n"
    assert (ws / "rates.py").read_text(encoding="utf-8") == "def tax(x):\n    return x * 2\n" and not c.wrong()


@pytest.mark.parametrize("ask, app", [
    ("Премести класа Order от models.py в началото на файла.", APP), ("Премести класа Missing от models.py в orders.py.", APP),
    (ASK, "import models\n\nprint(models.Order(1, 2).total)\n"), (ASK, "from models import *\n"), (ASK, "from models import (\n    Order,\n    User,\n)\n")])
def test_unclear_moves_are_left_alone(ws, ask, app):
    (ws / "app.py").write_text(app, encoding="utf-8")
    c = MoveDefCheck(ask, ws)
    assert not c.hint() and not c.wrong()


def test_moves_in_a_circle_are_left_alone(ws):
    (ws / "models.py").write_text("def a():\n    return b()\n\n\ndef b():\n    return a\n", encoding="utf-8")
    assert not MoveDefCheck("Премести a от models.py в orders.py", ws).wrong()


CARDS = ".cards {\n  display: grid;\n  grid-template-columns: repeat(3, 1fr);\n}\n"


def test_only_on_the_phone(ws):
    (ws / "s.css").write_text(CARDS, encoding="utf-8")
    c = PhoneCheck("На телефон картите в s.css да са една под друга.", ws)
    assert "@media" in c.hint() and "grid-template-columns: 1fr" in c.hint()
    (ws / "s.css").write_text(CARDS.replace("columns", "rows"), encoding="utf-8")
    assert "@media" in c.wrong() and c.due() and "repeat(3, 1fr)" in c.note() and "columns" in c.note()
    (ws / "s.css").write_text(CARDS.replace("columns", "rows") + "\n@media (max-width: 600px) {\n  .cards { grid-template-columns: 1fr; }\n}\n", encoding="utf-8")
    assert "columns" in c.wrong()
    (ws / "s.css").write_text(CARDS + "\n@media (max-width: 600px) {\n  .cards { grid-template-columns: 1fr; }\n}\n", encoding="utf-8")
    assert not c.wrong()


@pytest.mark.parametrize("ask", ["Добави телефон в s.css", "Направи бутона за телефон в s.css зелен", "Защо на телефон s.css не работи?",
                                 "На телефон и на компютър картите в s.css да са една под друга.",
                                 "Смени цвета на картите в s.css"])
def test_not_about_phones(ws, ask):
    (ws / "s.css").write_text(CARDS, encoding="utf-8")
    c = PhoneCheck(ask, ws)
    assert not c.hint() and not c.wrong()
