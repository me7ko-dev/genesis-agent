"""Двадесет и първа проба с жив qwen3:4b (2027-01-01): грешна сметка, .gitignore, място на раздел, скоби в -c."""
from __future__ import annotations

import json
import sys

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta
from genesis_agent import headless
from genesis_agent.list_check import SectionCheck
from genesis_agent.math_check import wrong_sums

PYTHON = "python" if sys.platform == "win32" else "python3"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.mark.parametrize("reply, right", [
    ("Процентът е:\n\n(30 / (30 + 10 + 10)) * 100 = 75%", "60"), ("20.50 + 15.25 + 30 = 65,80 лв.", "65.75"),
    ("- 12 × 3 = 38", "36"), ("**2 + 2 = 5**", "4"), ("1 000 + 500 = 1 600", "1500"), ("30 / 50 = 0,75", "0.6")])
def test_a_wrong_sum_in_the_answer_is_caught(reply, right):
    assert [s.partition(" = ")[2].split(",")[0] for s in wrong_sums(reply)] == [right]


@pytest.mark.parametrize("reply", [
    "(30 / 50) * 100 = 60%", "30 / 50 = 60%", "10 / 3 = 3.33", "10 / 3 ≈ 3", "10 / 3 = 3", "2 / 3 = 0.67", "1,500 + 500 = 2,000",
    "1,5 + 1,5 = 3", "2**3 = 8", "x + 2 + 3 = 7", "12.5 лв. * 3 + 2 = 39.5", "10:30 - 9:00 = 1:30", "200 + 10% = 220",
    "`2 + 2 = 5` е грешно", "Не 2 + 2 = 5, а 4.", "```python\nx = 1 + 1\nassert 2 + 2 = 5\n```", "a[1] - 2 == 5", "5 - 3 = 2 = 4 - 2",
    "2026-12-30 = 5", "1 / 0 = 0", "v1.2 - 3 = x", "3 - 5 = -2", "3 - 5 = 2 по-малко", "`1 + 1 = 11` печата JavaScript", "1.2.3 + 1 = 9",
    "20% * 50 = 10", "9 ** 9 ** 9 = 1", "7 / 2 = 3 (цяло делене)", "100 - 20 = 80 - 30", "1568×882 = 1795 токена"])
def test_right_or_unclear_sums_are_left_alone(reply):
    assert wrong_sums(reply) == []


@pytest.mark.parametrize("second, ok", [("60%", True), ("(30 / 50) * 100 = 75%", False)])
def test_the_model_is_told_the_right_sum_once(ws, monkeypatch, capsys, second, ok):
    replies, asked = ["(30 / 50) * 100 = 75%", second], []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return replies.pop(0), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    headless.run(["Колко процента са 30 от 50?", "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert len(asked) == 2 and "= 60" in asked[1] and out["ok"] is ok
    assert any("не излиза: " in w and "= 60" in w for w in out["warnings"]) is not ok


@pytest.mark.parametrize("was, body, now", [
    ("__pycache__/\n", "__pycache__/\n*.log\nbuild/", "__pycache__/\n*.log\nbuild/\n"),
    ("__pycache__/\n", "*.log\n__pycache__/", "*.log\n__pycache__/\n"),
    ("__pycache__/\n", "*.log\nbuild/", "__pycache__/\n"), ("a = 1\n", "a = 1\n...\nb = 2", "a = 1\n")])
def test_one_line_file_with_rows_added(ws, was, body, now):
    (ws / ".gitignore").write_text(was, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: .gitignore]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: .gitignore]\n{body}\n[END_EDIT]")
    assert (ws / ".gitignore").read_text(encoding="utf-8") == now


DOC = "# Проект\n\nТекст.\n\n## Инсталация\n\npip install x\n\n## Лиценз\n\nMIT\n"
ASK = "Добави в README.md раздел „Употреба“ след „Инсталация“ с пример python app.py."
USE = "## Употреба\n\n```bash\n# старт\npython app.py\n```\n"


@pytest.mark.parametrize("ask", [ASK, "Add a section \"Употреба\" after \"Инсталация\" in README.md",
                                 "Добави раздел Употреба преди Лиценз в README.md"])
def test_a_section_in_the_wrong_place_is_moved(ws, ask):
    (ws / "README.md").write_text(DOC, encoding="utf-8")
    c = SectionCheck(ask, ws)
    assert not c.wrong()                                    # още го няма: друга проверка го казва
    (ws / "README.md").write_text(DOC + "\n" + USE, encoding="utf-8")
    assert "Употреба" in c.wrong()
    gs.parse_and_execute_tools("[READ_FILE: README.md]")
    gs.parse_and_execute_tools(c.shown("Разделът е добавен."))
    assert (ws / "README.md").read_text(encoding="utf-8") == DOC.replace("## Лиценз", USE + "\n## Лиценз")
    assert not c.wrong()


@pytest.mark.parametrize("doc, ask", [
    (DOC.replace("## Лиценз", USE + "\n## Лиценз"), ASK), (DOC + "\n" + USE, "Добави раздел „Употреба“ в README.md"),
    (DOC + "\n" + USE, ASK.replace("Инсталация", "Тестове")), (DOC + "\n" + USE + "\n" + USE, ASK)])
def test_a_section_in_place_or_unclear_is_left_alone(ws, doc, ask):
    (ws / "README.md").write_text(DOC, encoding="utf-8")
    c = SectionCheck(ask, ws)
    (ws / "README.md").write_text(doc, encoding="utf-8")
    assert not c.wrong()


@pytest.mark.parametrize("code, said", [
    ("print([1, [2, 3], [4, [5, 6]], 7]])", "closing parenthesis ']' does not match"), ("print([1, 7]])", "closing parenthesis ']' does not match"),
    ("print([1, [2, [3, [4]]]])", "[1, [2, [3, [4]]]]"), ("print('[a]')", "[a]")])
def test_brackets_inside_a_quoted_command(ws, code, said):
    got = gs.parse_and_execute_tools(f'[RUN_CMD: {PYTHON} -c "{code}"]')
    assert len(got) == 1 and said in got[0] and f'-c "{code}"]' in got[0]


def test_two_quoted_commands_stay_two(ws):
    got = gs.parse_and_execute_tools(f'[RUN_CMD: {PYTHON} -c "print(1)"]\n[RUN_CMD: {PYTHON} -c "print([2])"]')
    assert len(got) == 2 and "\n1" in got[0] and "\n[2]" in got[1]


TEST = "def test_flatten():\n    assert flatten([1, [2]]) == [1, 2]\n"
FL = "def flatten(xs):\n    out = []\n    for x in xs:\n        out += flatten(x) if isinstance(x, list) else [x]\n    return out\n"


@pytest.mark.parametrize("code, start", [
    (TEST, "from fl import flatten\n\n\ndef test_flatten"), ("import json\n\n\n" + TEST, "from fl import flatten\nimport json\n\n\ndef"),
    ('"""Тест."""\n' + TEST, '"""Тест."""\nfrom fl import flatten\n\n\ndef test_flatten')])
def test_the_missing_import_of_a_test_is_written(ws, code, start):
    (ws / "fl.py").write_text(FL, encoding="utf-8")
    got = gs.parse_and_execute_tools(f"[WRITE_FILE: test_fl.py]\n{code}[END_WRITE]")[0]
    assert (ws / "test_fl.py").read_text(encoding="utf-8").startswith(start)
    assert "from fl import flatten" in got and "добавен" in got and "F821" not in got


@pytest.mark.parametrize("name, files", [("app.py", ["fl.py"]), ("test_fl.py", ["fl.py", "other.py"]), ("test_fl.py", [])])
def test_an_unclear_import_is_not_written(ws, name, files):
    for f in files:
        (ws / f).write_text(FL, encoding="utf-8")
    gs.parse_and_execute_tools(f"[WRITE_FILE: {name}]\n{TEST}[END_WRITE]")
    assert "import" not in (ws / name).read_text(encoding="utf-8")


@pytest.mark.parametrize("command, fixed", [
    ("import fl; print(fl.flatten([[1, 2], [3]], [4, [5, 6]]))", "import fl; print(fl.flatten([[[1, 2], [3]], [4, [5, 6]]]))"),
    ("from fl import flatten; print(flatten(1, [2]))", "from fl import flatten; print(flatten([1, [2]]))")])
def test_a_list_without_its_outer_brackets(ws, command, fixed):
    (ws / "fl.py").write_text(FL, encoding="utf-8")
    got = gs.parse_and_execute_tools(f'[RUN_CMD: {PYTHON} -c "{command}"]')[0]
    assert "flatten(xs)" in got and f'[RUN_CMD: {PYTHON} -c "{fixed}"]' in got
    assert "(rc=0)" in gs.parse_and_execute_tools(f'[RUN_CMD: {PYTHON} -c "{fixed}"]')[0]


def test_other_wrong_calls_only_show_the_signature(ws):
    (ws / "m.py").write_text("def area(w):\n    return w\n", encoding="utf-8")
    got = gs.parse_and_execute_tools(f'[RUN_CMD: {PYTHON} -c "import m; print(m.area(2, 3))"]')[0]
    assert "area(w)" in got and "Пусни точно" not in got
