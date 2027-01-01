"""Десета проба с жив qwen3:4b-instruct (2027-01-01): „Комитът е изпълнен“ без комит;
преместена функция, която остава на старото място; измислено име на файл."""
import json
import subprocess
import sys

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import left_behind, local_hint
from genesis_agent.commit_check import CommitCheck, asks_commit


def _git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root, check=True,
                          capture_output=True, text=True).stdout


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def repo(ws):
    (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(ws, "init", "-q")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-qm", "init")
    (ws / "a.py").write_text("x = 5\n", encoding="utf-8")
    return ws


ASK = "Направи комит на промените с подходящо съобщение."


@pytest.mark.parametrize("request_text, asked", [
    (ASK, True), ("Поправи a.py и направи един commit", True), ("комитни го", True), ("commit the changes", True),
    ("Какво съм променил от последния комит?", False), ("Поправи a.py, но не го комитвай", False),
    ("Поправи a.py и не прави комит", False), ("напиши commit съобщение", False), ("направи комит съобщение", False)])
def test_what_asks_for_a_commit(request_text, asked):
    assert asks_commit(request_text) is asked


def test_a_commit_is_seen_in_the_repository(repo):
    c = CommitCheck(ASK, repo)
    assert "git add a.py]" in c.hint() and "git commit -m" in c.hint()
    assert c.due("Комитът е изпълнен.")
    assert "нов комит няма" in c.note()
    assert not c.due("Комитът е изпълнен.") and c.missing("Комитът е изпълнен.")     # веднъж
    assert not c.missing("Не успях: git commit падна.")
    assert c.missing("Няма промени в a.py, не е нужно да се прави комит.")
    assert c.missing("Не е изпълнена команда за комит, защото няма промени.")
    _git(repo, "commit", "-qam", "x")
    assert not c.missing("Комитът е изпълнен.")


def test_nothing_to_commit_is_not_a_missing_commit(repo):
    _git(repo, "checkout", "-q", "a.py")
    assert not CommitCheck(ASK, repo).missing("Готово.")
    assert not CommitCheck("Какво прави a.py?", repo).hint()


def test_odd_names_and_secrets_are_not_put_in_the_command(repo):
    (repo / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    assert ".env" not in CommitCheck(ASK, repo).hint()
    (repo / "b c.py").write_text("", encoding="utf-8")
    assert "git add <файловете>" in CommitCheck(ASK, repo).hint()


def test_the_turn_fails_without_the_commit(repo, monkeypatch, capsys):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    replies = ["Комитът е изпълнен с успешен резултат.", "Комитът вече е изпълнен."]
    asked = []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return (replies.pop(0) if replies else "Комитът вече е изпълнен."), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([ASK, "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert rc == 1 and out["ok"] is False
    assert any("нов комит няма" in a for a in asked)
    assert any("Поисканият комит го няма:" in w for w in out["warnings"])


APP = "import math\n\n\ndef area(r):\n    return math.pi * r * r\n\n\nprint(round(area(2), 2))\n"


def test_moving_a_function_names_all_three_steps(ws):
    (ws / "app.py").write_text(APP, encoding="utf-8")
    hint = local_hint("Премести area в нов файл geometry.py и го внасяй оттам в app.py.", ws)
    assert "from geometry import area" in hint and "Първо прочети app.py" in hint
    assert "geometry.py и започва с `import math`" in hint
    assert "import area" in local_hint("Move area from app.py to lib/geo.py please", ws)
    assert "import" not in local_hint("Премести папката old в app.py и geometry.py", ws)     # няма такава функция


def test_trailing_markdown_spaces_are_not_a_change(ws):
    (ws / "app.py").write_text(APP, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: app.py]")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: app.py]  \n{APP.rstrip()}  \n[END_EDIT]")[0]
    assert "вече е във файла" in out and "✓" not in out
    gs.parse_and_execute_tools("[WRITE_FILE: g.py]\ndef f():  \n    return 1\n[END_WRITE]")
    assert (ws / "g.py").read_text(encoding="utf-8") == "def f():\n    return 1\n"
    text = 'T = """a  \nb"""  \n'                                   # в низ — съдържание
    gs.parse_and_execute_tools(f"[WRITE_FILE: t.py]\n{text}[END_WRITE]")
    assert (ws / "t.py").read_text(encoding="utf-8") == text


def test_an_unnamed_file_comes_with_the_list(ws):
    (ws / "bank.py").write_text("x = 1\n", encoding="utf-8")
    ask = "Тегленето от Account трябва да вдига ValueError при отрицателна сума."
    assert "Файлове в проекта: bank.py." in local_hint(ask, ws)
    assert "Файлове" not in local_hint("Здравей, как си?", ws)
    assert "Файлове" not in local_hint("Тегленето в bank.py трябва да вдига ValueError.", ws)


def test_a_moved_function_leaves_the_old_file(ws):
    (ws / "app.py").write_text(APP.replace("print(", "def greet():\n    return 1\n\n\nprint("), encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: app.py]")
    new = "import math\nfrom geometry import area\n\n\ndef greet():\n    return 1\n\n\nprint(round(area(2), 2))"
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: app.py]\n{new}\n[END_EDIT]")[0]
    assert "✓" in out and "Вече ги няма" not in out
    text = (ws / "app.py").read_text(encoding="utf-8")
    assert "def area" not in text and "from geometry import area" in text and "def greet" in text
    assert text.index("import area") < text.index("def greet")


def test_a_function_left_out_without_an_import_stays(ws):
    (ws / "app.py").write_text(APP.replace("print(", "def greet():\n    return 1\n\n\nprint("), encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: app.py]")
    gs.parse_and_execute_tools("[EDIT_FILE: app.py]\nfrom os import path\n\n\ndef greet():\n    return 2\n[END_EDIT]")
    text = (ws / "app.py").read_text(encoding="utf-8")
    assert "def area" in text and "return 2" in text


GREET = "def greet():\n    return 1\n\n\n"


@pytest.mark.parametrize("app", [APP.replace("print(", GREET + "print("), GREET + APP[13:].replace("math.pi", "3"),
                                 APP.replace("import math\n", "import math\nfrom geometry import area\n")])
def test_a_function_in_both_files_is_finished_with_a_ready_edit(ws, app):
    ask = "Премести area в нов файл geometry.py и го внасяй оттам в app.py."
    (ws / "app.py").write_text(app, encoding="utf-8")
    assert left_behind(ask, ws) == ("", "")                            # още няма нов файл
    (ws / "geometry.py").write_text("import math\n\n\ndef area(r):\n    return math.pi * r * r\n", encoding="utf-8")
    warning, note = left_behind(ask, ws)
    assert "area още е и в app.py" in warning
    gs.parse_and_execute_tools("[READ_FILE: app.py]")
    gs.parse_and_execute_tools(note[note.index("[EDIT_FILE"):])        # копирано дословно, върши работа
    text = (ws / "app.py").read_text(encoding="utf-8")
    assert "def area" not in text and text.count("from geometry import area") == 1
    assert left_behind(ask, ws) == ("", "")
    assert subprocess.run([sys.executable, "app.py"], cwd=ws, check=True, capture_output=True, text=True).stdout.startswith("12")


def test_from_says_which_file_is_the_old_one(ws):
    for name in ("a.py", "b.py"):
        (ws / name).write_text("def f():\n    return 1\n", encoding="utf-8")
    assert "в a.py" in left_behind("Премести f от a.py в b.py", ws)[0]
    assert "в b.py" in left_behind("Премести f в a.py, сега е в b.py", ws)[0]
    assert left_behind("Какво прави f в a.py и b.py?", ws) == ("", "")


MAIN = "if __name__ == '__main__':\n    print(greet())\n    print(round(area(2), 2))\n"


@pytest.mark.parametrize("head, call, taken", [
    ("import geometry", "geometry.area(2)", True), ("import math\nimport geometry", "geometry.area(2)", True),
    ("from geometry import area", "area(2)", True),
    ("import geometry", "area(2)", False)])                 # никой не внася area: не е преместена
def test_the_whole_file_after_a_move(ws, head, call, taken):
    source = APP.split("print(", 1)[0] + GREET + MAIN
    (ws / "app.py").write_text(source, encoding="utf-8")
    (ws / "geometry.py").write_text("import math\n\n\ndef area(r):\n    return math.pi * r * r\n", encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: app.py]")
    new = f"{head}\n\n\n{GREET}{MAIN.replace('area(2)', call)}"
    gs.parse_and_execute_tools(f"[EDIT_FILE: app.py]\n{new}[END_EDIT]")
    text = (ws / "app.py").read_text(encoding="utf-8")
    assert ("def area" not in text) is taken
    out = subprocess.run([sys.executable, "app.py"], cwd=ws, check=True, capture_output=True, text=True).stdout
    assert out.split() == ["1", "12.57"]


def test_the_ready_edit_comes_right_after_the_wrong_one(ws, monkeypatch, capsys):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    (ws / "app.py").write_text(APP.split("print(", 1)[0] + GREET + MAIN, encoding="utf-8")
    asked = []
    replies = ["[READ_FILE: app.py]",
               "[WRITE_FILE: geometry.py]\nimport math\n\n\ndef area(r):\n    return math.pi * r * r\n[END_WRITE]",
               f"[EDIT_FILE: app.py]\nimport geometry\n\n\n{GREET}{MAIN}[END_EDIT]"]

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        if replies:
            return replies.pop(0), None
        ready = asked[-1]
        return (ready[ready.index("[EDIT_FILE: app.py]\ndef"):] if "Прати СЕГА точно" in ready else "Преместена е."), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    headless.run(["Премести area в нов файл geometry.py и го внасяй оттам в app.py.", "--output-format", "json"])
    capsys.readouterr()
    assert "Прати СЕГА" not in asked[2] and "Прати СЕГА точно" in asked[3]       # не още след новия файл
    text = (ws / "app.py").read_text(encoding="utf-8")
    assert "def area" not in text and "from geometry import area" in text


def test_an_unfinished_move_is_not_ok(ws, monkeypatch, capsys):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    (ws / "app.py").write_text(APP, encoding="utf-8")
    (ws / "geometry.py").write_text("def area(r):\n    return 3 * r * r\n", encoding="utf-8")
    monkeypatch.setattr(gta, "ask_genesis", lambda messages, tools=None: ("Функцията area е в geometry.py.", None))
    rc = headless.run(["Премести area в нов файл geometry.py и го внасяй оттам в app.py.", "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert rc == 1 and not out["ok"] and any("Преместването не е довършено: area" in w for w in out["warnings"])
