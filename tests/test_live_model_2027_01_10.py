"""Четиринадесета проба с жив qwen3:4b-instruct (2027-01-01): „подреди редовете“ върна
файла непроменен с отговор „вече са подредени“."""
import json

import pytest

import genesis_skills as gs
from genesis_agent.list_check import DupCheck, SortCheck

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
    assert "1. Дизайн | 2. Код | 3. Плащане | 10. Пускане" in c.hint()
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
    assert f"Верният ред на редовете: {first}" in _sort(ws, request_text, text).hint()


@pytest.mark.parametrize("request_text, text", [
    (ASK, "1. а\n2. б\n"), (ASK, "Заглавие\n2. б\n1. а\n"),                    # вече е; не всеки ред има номер
    ("Подреди todo.txt по важност", TODO), ("Напиши функция, която сортира todo.txt по номер", TODO),
    ("Подреди todo.txt по азбучен ред и махни празните", TODO), ("В какъв ред са номерата в todo.txt?", TODO)])
def test_other_requests_are_left_alone(ws, request_text, text):
    c = _sort(ws, request_text, text)
    assert not c.hint() and not c.warning()


def test_duplicates_hint_shows_what_stays(ws):
    (ws / "n.txt").write_text("Ана\nБоян\nана\n", encoding="utf-8")
    assert "Остават: Ана | Боян)" in DupCheck("Махни повторенията от n.txt без разлика на големи и малки букви", ws).hint()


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
