"""Малка смяна в дълъг файл (жив qwen3:4b, 2027-01-02: 420 реда код — 2 от 6 задачи)."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.text_check import (
    KNOWN_CHECKS,
    DeleteDefCheck,
    RenameHereCheck,
    ReplaceCheck,
)

BIG = "".join(f'def f{i}(x):\n    """Стъпка {i}."""\n    y = x * {i}\n    return y + {i}\n\n\n' for i in range(40))
MAIN = "def main():\n    # f3 е третата\n    print(f3(1), f33(1), f'{f3(2)}')\n\n\nif __name__ == '__main__':\n    main()\n"
README = "# Проект\n\n" + "".join(f"## Раздел {i}\n\nТекст {i}. Версия 1.2.0 е тук.\n    отстъп  \n\n" for i in range(20)) + "Друга: 11.2.0 и 1.2.0.1, но v1.2.0 и 1.2.0.\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "README.md").write_text(README, encoding="utf-8")
    (tmp_path / "big.py").write_text(BIG + MAIN, encoding="utf-8")
    return tmp_path


def read(ws, name):
    return (ws / name).read_text(encoding="utf-8")


everything: list[str] = []


def _turn(monkeypatch, capsys, request, *replies):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    monkeypatch.setenv("GENESIS_DIRECT", "0")      # пътят през модела; прекият е в test_direct.py
    left, asked = list(replies), []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        everything[:] = [str(m["content"]) for m in messages]
        return (left.pop(0) if len(left) > 1 else left[0]), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([request, "--output-format", "json"])
    return rc, json.loads(capsys.readouterr().out.splitlines()[-1]), asked


@pytest.mark.parametrize("ask", ["Смени версията от 1.2.0 на 1.3.0 навсякъде в README.md.", "Replace all 1.2.0 with 1.3.0 in README.md", "Замени „1.2.0“ с „1.3.0“ в README.md навсякъде"])
def test_a_text_is_replaced_everywhere(ws, monkeypatch, capsys, ask):
    rc, out, asked = _turn(monkeypatch, capsys, ask, "Версията е сменена в README.md.")
    want = README.replace("Версия 1.2.0", "Версия 1.3.0").replace("и 1.2.0.\n", "и 1.3.0.\n")
    assert rc == 0 and out["ok"], out["warnings"]
    assert [ln.rstrip() for ln in read(ws, "README.md").splitlines()] == [ln.rstrip() for ln in want.splitlines()] and "се среща 21 пъти" in asked[0]


@pytest.mark.parametrize("ask", [
    "Смени версията от 1.2.0 на 1.3.0 в README.md", "Смени 1.2.0 на 1.3.0 навсякъде в README.md и добави раздел", "Смени 9.9.9 на 1.3.0 навсякъде в README.md",
    "Смени заглавието на Магазин в README.md", "Преименувай main на run в big.py и добави опция"])
def test_other_changes_are_left_to_the_model(ws, ask):
    assert not any(c(ask, ws).hint() or c(ask, ws).wrong() for c in KNOWN_CHECKS)


@pytest.mark.parametrize("ask, old, want", [
    ("смени x на 2 в a.py", "x = 1\n", ""), ("Смени DEBUG на False навсякъде в a.py", "DEBUG = True\n", ""), ("Смени port на 8080 в a.json", '{"port": 1}\n', ""),
    ("Смени заглавието на Магазин навсякъде в a.md", "# заглавието\n", ""), ("Смени порта от 8000 на 9000 в a.py", "PORT = 8000\nN = 80001\n", "PORT = 9000\nN = 80001"),
    ("Смени Иван на Петър навсякъде в a.md", "Иван и Иванка\nИван\n", "Петър и Иванка\nПетър"), ('Смени "hello" на "здравей" в a.py', "print('hello')\n", "print('здравей')")])
def test_a_value_is_not_a_text(ws, ask, old, want):
    name = ask.split(" в ")[-1]
    (ws / name).write_text(old, encoding="utf-8")
    c = ReplaceCheck(ask, ws)
    assert bool(c.wrong()) is bool(want) and (not want or want in c.note())


def test_a_half_done_replacement_is_seen_and_other_edits_stay(ws):
    c = ReplaceCheck("Смени 1.2.0 на 1.3.0 навсякъде в README.md", ws)
    assert "още стои на 21 места" in c.wrong()
    done = README.replace("Версия 1.2.0", "Версия 1.3.0").replace("и 1.2.0.\n", "и 1.3.0.\n")
    (ws / "README.md").write_text(done.replace("# Проект", "# Проектът"), encoding="utf-8")
    assert not c.wrong()
    (ws / "README.md").write_text("# Проект\n", encoding="utf-8")
    assert "не е на всички места" in c.wrong()


@pytest.mark.parametrize("ask", ["Преименувай f3 на step3 в big.py.", "Rename the function f3 to step3 in big.py", "Преименувай функцията f3 в big.py на step3 навсякъде"])
def test_a_function_is_renamed(ws, monkeypatch, capsys, ask):
    rc, out, _ = _turn(monkeypatch, capsys, ask, "f3 вече е step3 в big.py.")
    now = read(ws, "big.py")
    assert rc == 0 and out["ok"], out["warnings"]
    assert now == (BIG + MAIN).replace("f3(", "step3(").replace("# f3 ", "# step3 ")


@pytest.mark.parametrize("more, other", [
    ("def g(f3):\n    return f3\n", ""), ("NAMES = ['f3']\n", ""), ("class A:\n    def f3(self):\n        return 1\n", ""), ("step3 = 1\n", ""), ("", "from big import f3\n")])
def test_a_name_with_another_meaning(ws, more, other):
    (ws / "big.py").write_text(BIG + more + MAIN, encoding="utf-8")
    if other:
        (ws / "use.py").write_text(other, encoding="utf-8")
    assert not RenameHereCheck("Преименувай f3 на step3 в big.py", ws).wrong()


def test_a_new_function_without_the_whole_file(ws, monkeypatch, capsys):
    new = "[EDIT_FILE: big.py]\ndef avg(xs):\n    return sum(xs) / len(xs) if xs else 0\n[END_EDIT]"
    _, _, asked = _turn(monkeypatch, capsys, "Добави в края на big.py функция avg(xs), която връща средното, а при празен списък 0.", new, "Добавена е.")
    now = read(ws, "big.py")
    assert "Прати само новата функция" in asked[0] and now.startswith(BIG) and now.index("def avg") < now.index("if __name__")


def test_only_the_function_in_question_is_shown(ws):
    hint = local_hint("f25 в big.py връща грешно число, трябва да прибавя 26. Поправи я.", ws)
    assert "Ето f25 от него (ред 151–154)" in hint and "return y + 25" in hint and "return y + 24" not in hint
    assert "Ето" not in local_hint("f25 и f26 в big.py са грешни", ws)
    (ws / "small.py").write_text(MAIN, encoding="utf-8")
    assert "Ето" not in local_hint("main в small.py гърми", ws)


def test_a_file_genesis_knows_is_not_read_twice(ws, monkeypatch, capsys):
    """Целият файл влизаше в разговора два пъти: при четенето и при записа — 174 s вместо под 90."""
    rc, out, asked = _turn(monkeypatch, capsys, "Преименувай f3 на step3 в big.py", "[READ_FILE: big.py]", "f3 вече е step3.")
    assert rc == 0 and out["ok"] and "def step3(" in read(ws, "big.py"), out["warnings"]
    assert "Genesis ги знае" in asked[1] and not any("def f20(" in m for m in everything)
    assert any("Genesis записва big.py с готовото съдържание" in m for m in everything)


def test_a_long_file_is_outlined_once(ws, monkeypatch, capsys):
    _, _, asked = _turn(monkeypatch, capsys, "f25 в big.py трябва да прибавя 26. Поправи я.", "[READ_FILE: big.py]", "[READ_FILE: big.py]", "Не знам.")
    assert "показани са само имената" in asked[1] and "return y + 24" not in asked[1] and "return y + 25" in asked[1]
    assert "return y + 24" in asked[2]


def test_an_outlined_file_cannot_be_overwritten(ws, monkeypatch, capsys):
    _turn(monkeypatch, capsys, "f25 в big.py трябва да прибавя 26. Поправи я.", "[READ_FILE: big.py]", "[WRITE_FILE: big.py]\ndef f25(x):\n    return 1\n[END_WRITE]", "Готово.")
    assert read(ws, "big.py") == BIG + MAIN


def test_a_function_is_deleted(ws, monkeypatch, capsys):
    rc, out, asked = _turn(monkeypatch, capsys, "Изтрий функцията f20 от big.py.", "f20 е махната от big.py.")
    now = read(ws, "big.py")
    assert rc == 0 and out["ok"] and "Ако я сменяш" not in asked[0], out["warnings"]
    i = BIG.index("def f20(")
    assert now == BIG[:i] + BIG[BIG.index("def f21("):] + MAIN


@pytest.mark.parametrize("ask, other", [("Изтрий функцията f3 от big.py", ""), ("Изтрий функцията f20 от big.py", "from big import f20\n"), ("Изтрий функцията nope от big.py", ""),
                                        ("Изтрий функцията f20 от big.py и добави f99", "")])
def test_a_used_function_is_not_deleted(ws, ask, other):
    if other:
        (ws / "use.py").write_text(other, encoding="utf-8")
    assert not DeleteDefCheck(ask, ws).wrong()


CONFIG = {".json": "{\n" + "".join(f'  "option_{i}": {i},\n' for i in range(50)) + '  "timeout": 30,\n  "host": "a",\n  "debug": true\n}\n',
          ".py": "".join(f"OPTION_{i} = {i}\n" for i in range(50)) + "timeout = 30    # секунди\nhost = 'a'\ndebug = True\n",
          ".yml": "".join(f"option_{i}: {i}\n" for i in range(50)) + "timeout: 30\nhost: 'a'\ndebug: true\n"}


@pytest.mark.parametrize("suffix", [".json", ".py", ".yml"])
@pytest.mark.parametrize("ask, old, new", [("Направи timeout 60 в {f}.", "30", "60"), ("Change debug to false in {f}", "rue", "alse"), ("Смени host от a на b.bg в {f}", "a", "b.bg")])
def test_a_setting_is_changed(ws, monkeypatch, capsys, suffix, ask, old, new):
    (ws / f"conf{suffix}").write_text(CONFIG[suffix], encoding="utf-8")
    rc, out, _ = _turn(monkeypatch, capsys, ask.format(f=f"conf{suffix}"), f"Сменено е в conf{suffix}.")
    was, now = CONFIG[suffix].splitlines(), read(ws, f"conf{suffix}").splitlines()
    changed = [(a, b) for a, b in zip(was, now, strict=True) if a != b]
    assert rc == 0 and out["ok"] and len(changed) == 1 and old in changed[0][0] and new in changed[0][1], out["warnings"]
    assert changed[0][0].split("#")[1:] == changed[0][1].split("#")[1:]


@pytest.mark.parametrize("ask", ["Направи timeout една в conf.json", "Направи debug 5 в conf.json", "Смени timeout от 20 на 60 в conf.json", "Направи nope 60 в conf.json", "Направи timeout 60 и host b в conf.json"])
def test_an_unclear_setting_is_left_to_the_model(ws, ask):
    (ws / "conf.json").write_text(CONFIG[".json"], encoding="utf-8")
    assert not any(c(ask, ws).wrong() for c in KNOWN_CHECKS)


SHOP = "class Shop:\n" + "".join(f"    def m{i}(self):\n        return {i}\n\n" for i in range(60)) + "    def total(self, items):\n        s = 0\n        for i in items:\n            s = i\n        return s\n"
TOTAL = "def total(self, items):\n    return sum(items)\n"


@pytest.mark.parametrize("body, taken", [(TOTAL, True), ("    def total(self, items):\n        return sum(items)\n", True), (TOTAL.replace("total", "other"), False), (TOTAL.replace("return sum(items)", "…"), False)])
def test_one_method_alone(ws, body, taken):
    (ws / "shop.py").write_text(SHOP, encoding="utf-8")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: shop.py]\n{body}[END_EDIT]")[0]
    now = read(ws, "shop.py")
    assert ("✓" in out) is taken and (now == SHOP[:SHOP.index("    def total")] + "    def total(self, items):\n        return sum(items)\n" if taken else now == SHOP)


def test_a_method_of_two_classes_is_unclear(ws):
    two = SHOP + "\n\nclass Other:\n    def total(self, items):\n        return 0\n"
    (ws / "shop.py").write_text(two, encoding="utf-8")
    gs.parse_and_execute_tools(f"[EDIT_FILE: shop.py]\n{TOTAL}[END_EDIT]")
    assert read(ws, "shop.py") == two and "Ето total" not in local_hint("total в shop.py греши", ws)


def test_the_method_in_question_is_shown(ws):
    (ws / "shop.py").write_text(SHOP, encoding="utf-8")
    assert "Ето total от него (ред 182–186)" in local_hint("Методът total в shop.py връща грешна сума. Поправи го.", ws)
