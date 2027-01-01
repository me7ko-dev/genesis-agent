"""Четиринадесета проба с жив qwen3:4b-instruct (2027-01-01): „подреди редовете“ върна
файла непроменен с отговор „вече са подредени“."""
import json

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.list_check import DupCheck, SortCheck
from genesis_agent.rename_check import RenameCheck

TODO = "3. Плащане\n1. Дизайн\n10. Пускане\n2. Код\n"
ASK = "Подреди редовете в todo.txt по номера отпред."


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    return root


def _sort(ws, request, text):
    (ws / "todo.txt").write_text(text, encoding="utf-8")
    return SortCheck(request, ws)


def test_sorting_is_checked_in_the_file(ws):
    c = _sort(ws, ASK, TODO)
    assert "[WRITE_FILE: todo.txt]\n1. Дизайн\n2. Код\n3. Плащане\n10. Пускане\n[END_WRITE]" in c.hint()
    assert c.due() and "не са подредени" in c.warning()
    gs.parse_and_execute_tools("[READ_FILE: todo.txt]")
    gs.parse_and_execute_tools(c.note())                                     # копирано дословно
    assert not c.warning()
    (ws / "todo.txt").write_text("1. Дизайн\n2. Код\n3. Плащане\n", encoding="utf-8")
    assert "изчезна 10. Пускане" in c.warning()


@pytest.mark.parametrize("request_text, text, first", [
    ("Сортирай todo.txt по азбучен ред", "Вера\nана\nБоян\n", "ана"),
    ("Подреди todo.txt по азбучен ред, в обратен ред", "ана\nВера\nБоян\n", "Вера"),
    ("Sort todo.txt alphabetically", "b\na\n", "a"),
    ("Подреди редовете в todo.txt по номер, низходящо", TODO, "10. Пускане")])
def test_the_key_and_direction(ws, request_text, text, first):
    assert f"[WRITE_FILE: todo.txt]\n{first}\n" in _sort(ws, request_text, text).hint()


@pytest.mark.parametrize("request_text, text", [
    (ASK, "1. а\n2. б\n"), (ASK, "Заглавие\n2. б\n1. а\n"),                    # вече е; не всеки ред има номер
    ("Подреди todo.txt по важност", TODO), ("Напиши функция, която сортира todo.txt по номер", TODO),
    ("Подреди todo.txt по азбучен ред и махни празните", TODO), ("В какъв ред са номерата в todo.txt?", TODO)])
def test_other_requests_are_left_alone(ws, request_text, text):
    c = _sort(ws, request_text, text)
    assert not c.hint() and not c.warning()


def test_the_ready_list_follows_the_read_file(ws):
    (ws / "n.txt").write_text("Ана\nБоян\nана\n", encoding="utf-8")
    c = DupCheck("Махни повторенията от n.txt без разлика на големи и малки букви", ws)
    assert "ред 3 „ана“" in c.hint()
    assert not c.after(["[READ_FILE: other.txt]\nn.txt"])
    got = c.after(["[READ_FILE: /x/n.txt]\nАна"])
    assert "още се повтаря ана" in got and "[WRITE_FILE: n.txt]\nАна\nБоян\n[END_WRITE]" in got
    assert c.after(["[EDIT_FILE: n.txt] ❌ Точно това вече е във файла"]) and not c.after(["[READ_FILE: n.txt]\n"])
    done = DupCheck("Махни повторенията от n.txt без разлика на големи и малки букви", ws)
    (ws / "n.txt").write_text("Ана\nБоян\n", encoding="utf-8")
    assert not done.after(["[WRITE_FILE: n.txt] ✓"])


@pytest.mark.parametrize("local", [True, False])
def test_the_ready_list_reaches_a_local_model(ws, monkeypatch, local):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    (ws / "n.txt").write_text("Ана\nБоян\nАна\n", encoding="utf-8")
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1" if local else "0")
    replies, asked = ["[READ_FILE: n.txt]", "[WRITE_FILE: n.txt]\nАна\nБоян\n[END_WRITE]"], []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return (replies.pop(0) if replies else "Готово."), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    headless.run(["Махни повторенията от n.txt", "--output-format", "json"])
    assert ("Прати точно това:\n[WRITE_FILE: n.txt]" in asked[1]) is local
    assert "Прати точно това" not in asked[2]


def test_an_untouched_file_is_not_sorted(ws, monkeypatch, capsys):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    (ws / "todo.txt").write_text(TODO, encoding="utf-8")
    asked = []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return "Няма нужда от промяна — редовете вече са подредени.", None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([ASK, "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert rc == 1 and not out["ok"] and any("Редовете не са подредени" in w for w in out["warnings"]), out["warnings"]
    assert sum("Прати точно това" in a for a in asked) == 1


CSV = "name,phone,city\nАна,0888,София\n\"Б, Б\",0899,Варна\n"


@pytest.mark.parametrize("name, source, body, taken", [
    ("todo.txt", TODO, "1. Дизайн\n2. Код\n3. Плащане\n10. Пускане\n", True),
    ("todo.txt", TODO, "1. Дизайн\n2. Код\n3. Друго\n10. Пускане\n", False),                 # сменен ред
    ("todo.txt", TODO, "1. Дизайн\n2. Код\n", False),                                       # откъс
    ("data.csv", CSV, "name,city\nАна,София\n\"Б, Б\",Варна\n", True),
    ("data.csv", CSV, "name,phone,city,age\nАна,0888,София,3\n\"Б, Б\",0899,Варна,4\n", True),
    ("data.csv", CSV, "name,city\nАна,Бургас\n\"Б, Б\",Варна\n", False),                     # и стойност е друга
    ("data.csv", CSV, "name,city\nАна,София\n", False)])
def test_reordered_rows_and_a_dropped_column_are_the_whole_file(ws, name, source, body, taken):
    (ws / name).write_text(source, encoding="utf-8")
    gs.parse_and_execute_tools(f"[READ_FILE: {name}]")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: {name}]\n{body}[END_EDIT]")[0]
    assert ("✓" in out) is taken, out
    assert (ws / name).read_text(encoding="utf-8") == (body if taken else source)


def test_python_lines_are_not_shuffled(ws):
    (ws / "a.py").write_text("x = 1\ny = 2\nprint(x)\n", encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: a.py]")
    gs.parse_and_execute_tools("[EDIT_FILE: a.py]\nprint(x)\ny = 2\nx = 1\n[END_EDIT]")
    assert (ws / "a.py").read_text(encoding="utf-8") == "x = 1\ny = 2\nprint(x)\n"


def test_asked_removal_is_not_called_a_loss(ws, monkeypatch):
    import genesis_terminal_agent as gta
    from genesis_agent import headless

    def results(request):
        (ws / "data.csv").write_text("name,phone\nАна,0888\nБоян,0899\nВера,0877\n", encoding="utf-8")
        replies, asked = ["[READ_FILE: data.csv]", "[EDIT_FILE: data.csv]\nname,phone\nАна,0888\nВера,0877\n[END_EDIT]"], []

        def ask(messages, tools=None):
            asked.append(str(messages[-1]["content"]))
            return (replies.pop(0) if replies else "Сменено е."), None
        monkeypatch.setattr(gta, "ask_genesis", ask)
        headless.run([request, "--output-format", "json"])
        return "\n".join(asked)
    assert "Вече ги няма във файла: Боян,0899" in results("Оправи data.csv, нещо не е наред")
    assert "Вече ги няма" not in results("Махни Боян от data.csv")


@pytest.mark.parametrize("code, noted", [
    ("def days(m):\n    return 28\nprint(days(2))", True), ("from m import days\nprint(days(2))", False),
    ("def other(m):\n    return 28\nprint(other(2))", False)])
def test_a_copy_inside_the_command(ws, code, noted):
    (ws / "m.py").write_text("def days(m):\n    return 29\n", encoding="utf-8")
    assert ("копие" in gs._copied_in_command(f'python3 -c "{code}"')) is noted


LOG = "".join(f"user{i % 7} login {i * 3 % 11}s\n" for i in range(120)) + "user30 x\n"


@pytest.mark.parametrize("request_text, hint", [
    ("Колко пъти се среща user3 в log.txt?", "„user3“ се среща в log.txt 17 пъти; като част от по-дълга дума — общо 18"),
    ("How many times does user3 appear in log.txt?", "17 пъти"), ("Колко реда има в log.txt?", "има 121 реда"),
    ("Колко пъти се среща „login 5s“ в log.txt?", "„login 5s“ се среща в log.txt 11 пъти"),
    ("Колко пъти се среща User в log.txt?", "без разлика на големи и малки букви — общо 121"),
    ("Колко потребители има в log.txt?", ""), ("Колко пъти се среща user3 в none.txt?", ""),
    ("Колко пъти се среща user3 в ../ws2/log.txt?", "")])
def test_counting_is_done_by_genesis(ws, request_text, hint):
    (ws.parent / "ws2").mkdir()
    for folder in (ws, ws.parent / "ws2"):
        (folder / "log.txt").write_text(LOG, encoding="utf-8")
    got = local_hint(request_text, ws)
    assert (hint in got) if hint else "Genesis" not in got


@pytest.mark.parametrize("request_text, old", [
    ("Преименувай функцията total в shop.py на subtotal", "total"),
    ("Преименувай ключа user_name във shop.py на username", "user_name"),
    ("Преименувай total в shop.py на subtotal", "")])                # без „функцията“ е и обикновена дума
def test_a_rename_that_names_the_file(ws, request_text, old):
    (ws / "shop.py").write_text("def total(user_name): pass\n", encoding="utf-8")
    assert RenameCheck(request_text, ws).old == old
