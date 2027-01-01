"""Деветнадесета проба с жив qwen3:4b-instruct (2027-01-01): „запиши във висока.csv“ → high_salary.csv,
„вдигни заплатите в emp.csv“ → emp_modified.csv, а emp.csv си остана; и двете „успешно“."""
import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint, wanted_file
from genesis_agent.unchanged_check import UnchangedCheck

EMP = "name,salary\nАна,1000\nБоян,1500\n"


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    (root / "emp.csv").write_text(EMP, encoding="utf-8")
    return root


@pytest.mark.parametrize("ask, name", [
    ("Запиши във висока.csv само хората със заплата над 1490 от emp.csv.", "висока.csv"),
    ("Извади имената от emp.csv в имена.txt.", "имена.txt"), ("Copy the names from emp.csv into names.txt", "names.txt"),
    ("Извади имената от emp.csv във файла out/names.txt", "out/names.txt"),
    ("Напиши функция, която чете ред от data.csv", ""), ("Копирай emp.csv в emp.csv", ""), ("Добави в emp.csv Вера", ""),
    ("Напиши скрипт, който записва резултата в out.txt", ""), ("Запиши какво прави. Грешката е в none.txt", ""),
    ("Защо не може да запише в none.txt?", "")])
def test_the_target_has_the_asked_name(ws, ask, name):
    assert wanted_file(ask, "Готово.", ws) == name
    if name:
        assert f"[WRITE_FILE: {name}]" in local_hint(ask, ws)


@pytest.mark.parametrize("ask, wrote, due", [
    ("Вдигни всички заплати в emp.csv с 10%.", "emp_modified.csv", True), ("Вдигни заплатите в emp.csv с 10%.", "new-emp.csv", True),
    ("Закръгли заплатите в emp.csv и запиши в нов файл.", "emp_new.csv", False), ("Направи копие на emp.csv с по-големи заплати.", "emp_2.csv", False),
    ("Поправи emp.csv", "fix.py", False), ("Вдигни заплатите в emp.csv с 10%.", "emp.py", False)])
def test_a_copy_beside_the_file_is_not_the_change(ws, ask, wrote, due):
    c = UnchangedCheck(ask, ws)
    c.observe(f"[WRITE_FILE: {ws / wrote}] ✓ записани 40 символа")
    assert c.due("Готово.") is due
    if due:
        assert wrote in c.note() and "emp.csv" in c.note()


BAG = "def add(item, bag=[]):\n    bag.append(item)\n    return bag\n"


@pytest.mark.parametrize("ask, source, said", [
    ("add в bag.py помни нещата от предишното извикване. Поправи я.", BAG, True),
    ("Поправи bag.py: add пази старите неща", BAG.replace("bag=[]", "*, bag=dict()"), True),
    ("Fix add in bag.py, it remembers previous items", BAG, True),
    ("add в bag.py помни нещата от предишното извикване. Поправи я.", BAG.replace("[]", "None"), False),
    ("Добави коментар в bag.py", BAG, False), ("Поправи sub в bag.py", BAG + "\n\ndef sub(a, b):\n    return b - a\n", False)])
def test_a_list_as_a_default_is_named(ws, ask, source, said):
    (ws / "bag.py").write_text(source, encoding="utf-8")
    hint = local_hint(ask, ws)
    assert ("помни между извикванията" in hint and "if bag is None:" in hint and "bag=None" in hint) is said


PAGE = ('<html>\n<body>\n<nav>\n  <a href="index.html">Начало</a>\n  <a href="about.html">За нас</a>\n</nav>\n'
        "<h1>Начало</h1>\n<ul>\n  <li>а</li>\n</ul>\n<ul>\n  <li>б</li>\n</ul>\n</body>\n</html>\n")
NAV = '<nav>\n  <a href="index.html">Начало</a>\n  <a href="about.html">За нас</a>\n  <a href="contact.html">Контакти</a>\n</nav>'


def _page(ws, body):
    (ws / "index.html").write_text(PAGE, encoding="utf-8")
    gs.parse_and_execute_tools(f"[EDIT_FILE: index.html]\n{body}\n[END_EDIT]")
    return (ws / "index.html").read_text(encoding="utf-8")


def test_a_block_with_known_ends_is_replaced(ws):
    gs.parse_and_execute_tools("[READ_FILE: index.html]")
    added = '  <a href="contact.html">Контакти</a>\n'
    assert _page(ws, NAV) == PAGE.replace("</nav>", added + "</nav>")
    assert _page(ws, f"```html\n{NAV}\n```") == PAGE.replace("</nav>", added + "</nav>")


def test_rows_of_a_list_are_not_a_block(ws):
    (ws / "t.txt").write_text("а\nб\nв\nг\n", encoding="utf-8")
    gs.parse_and_execute_tools("[EDIT_FILE: t.txt]\nа\nб\nд\nв\n[END_EDIT]")
    assert (ws / "t.txt").read_text(encoding="utf-8") == "а\nб\nв\nг\n"


@pytest.mark.parametrize("body", [
    NAV.replace('  <a href="about.html">За нас</a>\n', ""), "<ul>\n  <li>а</li>\n  <li>в</li>\n</ul>", NAV.replace("</nav>", "</div>"),
    "<nav>\n  ...\n  <a>Контакти</a>\n</nav>", "<nav>\n</nav>"])
def test_an_unclear_block_is_refused(ws, body):
    assert _page(ws, body) == PAGE


TOP = "import re\n\nwords = re.findall(r'\\b[a-zA-Z]+\\b', open('words.txt', encoding='utf-8').read())\nprint(words)\n"


@pytest.mark.parametrize("data, code, said", [
    ("котка куче\n", TOP, True), ("cat dog\n", TOP, False), ("котка\n", TOP.replace("[a-zA-Z]+", "\\w+"), False),
    ("котка\n", TOP.replace("[a-zA-Z]+", "[a-zA-Zа-яА-Я]+"), False), ("котка\n", TOP.replace("[a-zA-Z]+\\b", "[a-zA-Z]+@x"), False),
    ("котка\n", TOP.replace("words.txt", "other.txt"), False)])
def test_latin_letters_do_not_match_cyrillic_data(ws, data, code, said):
    (ws / "words.txt").write_text(data, encoding="utf-8")
    wrote = "".join(gs.parse_and_execute_tools(f"[WRITE_FILE: top.py]\n{code}[END_WRITE]"))
    assert ("не хваща кирилица" in wrote and "ред 3" in wrote and r"\b\w+\b" in wrote) is said


INI = "[server]\nhost = localhost\nport = 80\n\n[db]\nhost = db1\nport = 5432\n"
YML = "web:\n  image: nginx\n  port: 80\ndb:\n  image: postgres\n  port: 5432\n"


@pytest.mark.parametrize("name, text, ask, where", [
    ("app.ini", INI, "В app.ini смени host на базата на db2.", "[db], ред 6"),
    ("app.ini", INI, "Change host in the database section of app.ini to db2", "[db], ред 6"),
    ("app.ini", INI, "В app.ini смени host в server на x.", "[server], ред 2"),
    ("c.yml", YML, "Смени port на базата в c.yml на 5433", "db, ред 6"),
    ("app.ini", INI, "В app.ini смени host на x.", "ред 2 ([server]), ред 6 ([db])"),
    ("app.ini", INI, "Какво прави host в app.ini?", ""), ("app.ini", "[db]\nhost = a\n", "Смени host в app.ini на b", "")])
def test_which_of_two_same_keys_is_meant(ws, name, text, ask, where):
    (ws / name).write_text(text, encoding="utf-8")
    hint = local_hint(ask, ws)
    assert (where in hint) if where else ("ред " not in hint)
