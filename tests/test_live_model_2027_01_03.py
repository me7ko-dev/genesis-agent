"""Седма проба с жив qwen3:4b-instruct (2027-01-01): „Напиши README.md“ даваше
текста само в чата, а преименуване в три файла губеше този с единствения импорт."""
import json

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import WANTED_FILE_WARNING, wanted_file


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    return root


B = "from a import old_name\n\nprint(old_name())\n"


def _edit(ws, source, body, name="b.py"):
    (ws / name).write_text(source, encoding="utf-8")
    gs.parse_and_execute_tools(f"[READ_FILE: {name}]")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: {name}]\n{body}\n[END_EDIT]")[0]
    return out, (ws / name).read_text(encoding="utf-8")


def test_a_rename_that_touches_every_line(ws):
    new = B.replace("old_name", "get_one")
    out, text = _edit(ws, B, new)
    assert "✓" in out and text == new


@pytest.mark.parametrize("body", [
    "from a import get_one\n\nprint(old_name())",       # само на едно място
    "from a import get_one\n\nprint(get_two())",        # две различни
    "from a import get_one",                            # откъс
    "from a import print\n\nprint(print())"])           # името вече значи друго
def test_not_a_clean_rename_changes_nothing(ws, body):
    out, text = _edit(ws, B, body)
    assert "❌" in out and text == B


@pytest.mark.parametrize("request_text, name", [
    ("Напиши README.md на български: какво прави app.py и как се пуска.", "README.md"),
    ("Прочети app.py и създай файл docs/plan.md.", "docs/plan.md"),
    ("write a new file `notes.txt` with the steps", "notes.txt"),
    ("Напиши функция, която чете data.csv", ""),
    ("Напиши тест за calc.py", ""),
    ("Как да напиша README.md?", ""),
    ("Обясни app.py", ""),
    ("Напиши here.py", "")])                             # вече го има
def test_which_file_was_asked_for(ws, request_text, name):
    (ws / "here.py").write_text("", encoding="utf-8")
    assert wanted_file(request_text, "Готово.", ws) == name


@pytest.mark.parametrize("answer", ["На кой език да е?", "Не мога да го запиша: отказано от sandbox-а."])
def test_a_question_or_a_refusal_is_an_honest_end(ws, answer):
    assert not wanted_file("Напиши README.md", answer, ws)


def _turn(monkeypatch, capsys, replies):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    monkeypatch.setattr(gta, "ask_genesis", lambda m, tools=None: (replies.pop(0), None))
    code = headless.run(["Напиши README.md за проекта.", "--output-format", "json"])
    return code, json.loads(capsys.readouterr().out.splitlines()[-1])


def test_the_text_in_the_chat_is_sent_to_the_file(ws, monkeypatch, capsys):
    replies = ["Проектът поздравява по име.",
               "[WRITE_FILE: README.md]\nПроектът поздравява по име.\n[END_WRITE]", "Описанието е в README.md."]
    code, out = _turn(monkeypatch, capsys, replies)
    assert code == 0 and out["ok"] and not replies
    assert "поздравява" in (ws / "README.md").read_text(encoding="utf-8")


def test_a_file_never_written_is_not_ok(ws, monkeypatch, capsys):
    code, out = _turn(monkeypatch, capsys, ["Проектът поздравява по име."] * 2)
    assert code == 1 and not out["ok"] and any(w.startswith(WANTED_FILE_WARNING) for w in out["warnings"])
