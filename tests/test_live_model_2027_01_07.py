"""Дванадесета проба с жив qwen3:4b-instruct (2027-01-01): забравен `import os` и ход,
свършил със счупен файл; ключ, преименуван само в единия от двата файла."""
import json
import subprocess
import sys

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.code_check import CrashCheck
from genesis_agent.rename_check import RenameCheck


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    return root


@pytest.mark.parametrize("code, first", [
    ("PORT = os.getenv('PORT', '8000')\nprint(PORT)\n", "import os"),
    ('"""Описание."""\nimport json\n\nprint(json.dumps(os.getcwd()))\n', "import os"),
    ("print(datetime.now().year > 2000)\n", "from datetime import datetime")])
def test_a_missing_standard_import_comes_as_a_ready_edit(ws, code, first):
    pytest.importorskip("ruff")
    (ws / "sub").mkdir()
    out = gs.parse_and_execute_tools(f"[WRITE_FILE: sub/server.py]\n{code}[END_WRITE]")[0]
    assert first in out
    gs.parse_and_execute_tools(out[out.index("[EDIT_FILE"):])            # копирано дословно
    assert first in (ws / "sub/server.py").read_text(encoding="utf-8")
    subprocess.run([sys.executable, "sub/server.py"], cwd=ws, check=True, capture_output=True)


def test_an_unknown_name_gets_no_import(ws):
    out = gs.parse_and_execute_tools("[WRITE_FILE: a.py]\nprint(totla.x, string)\n[END_WRITE]")[0]
    assert "е модул" not in out                                          # `string` не е ползван като модул


EDIT = "[EDIT_FILE: server.py] ✓ server.py — 1 замяна(и)"


def _run(error, rc=1, command="python3 server.py"):
    return (f"[RUN_CMD: {command}]  (rc={rc})\nstderr:\nTraceback (most recent call last):\n"
            f'  File "/tmp/x/server.py", line 2, in <module>\n{error}')


def test_changed_code_that_crashes_is_not_done():
    c = CrashCheck()
    c.observe(EDIT)
    c.observe(_run("NameError: name 'os' is not defined."))
    assert c.due() and "NameError" in c.note()
    assert not c.due() and "гърми: NameError" in c.still()                # веднъж
    c.observe(EDIT)
    assert not c.still()
    c.observe("[RUN_CMD: python3 server.py]  (rc=0)\n8000")
    assert not c.still()


@pytest.mark.parametrize("results", [
    [_run("NameError: x")],                                              # чужд код, нищо не е сменено
    [EDIT, _run("ValueError: деление на нула")],                         # може да е нарочно
    [EDIT, _run("ModuleNotFoundError: No module named 'flask'")],        # липсва пакет, не код
    [EDIT, "[RUN_CMD: python3 other.py]  (rc=1)\nNameError: x"],
    [EDIT, _run("NameError: x"), "[RUN_CMD: python3 server.py]  (rc=0)\nok"]])
def test_other_failures_are_not_called_our_bug(results):
    c = CrashCheck()
    for r in results:
        c.observe(r)
    assert not c.due()


ASK = "Преименувай ключа user_name на username в settings.json и навсякъде, където се ползва."


@pytest.fixture
def project(ws):
    (ws / "settings.json").write_text('{"user_name": "ana"}\n', encoding="utf-8")
    (ws / "app.py").write_text("cfg = {}\nprint(cfg['user_name'])\n", encoding="utf-8")
    return ws


def test_the_old_name_left_in_another_file(project):
    c = RenameCheck(ASK, project)
    assert "user_name стои в app.py, settings.json" in c.hint()
    assert not c.due()                                                   # още нищо не е сменено
    (project / "settings.json").write_text('{"username": "ana"}\n', encoding="utf-8")
    assert c.due() and "app.py — ред 2: print(cfg['user_name'])" in c.note()
    assert not c.due() and c.warning().startswith("⚠ Преименуването не е довършено: user_name в app.py")
    (project / "app.py").write_text("cfg = {}\nprint(cfg['username'])\n", encoding="utf-8")
    assert not c.warning()


@pytest.mark.parametrize("request_text, old", [
    ("Преименувай функцията total на subtotal", "total"), ("rename `total` to subtotal everywhere", "total"),
    ("Преименувай userName на user", "userName"), ("Преименувай total в shop.py на subtotal навсякъде", ""),
    ("Преименувай a.py на b.py", ""), ("Преименувай user_name на name само в app.py", ""),
    ("Какво прави user_name?", "")])
def test_what_is_a_rename(ws, request_text, old):
    (ws / "shop.py").write_text("def total(): pass\nuserName = user_name = a = 1\n", encoding="utf-8")
    assert RenameCheck(request_text, ws).old == old


def test_common_words_warn_but_do_not_fail(ws):
    (ws / "shop.py").write_text("def subtotal(): pass\n# total\n", encoding="utf-8")
    c = RenameCheck("Преименувай функцията total на subtotal навсякъде", ws)
    assert c.warning().startswith("⚠ Старото име още се среща")


@pytest.mark.parametrize("request_text, reply, warned", [
    (ASK, "[EDIT_FILE: settings.json]\nuser_name\n---GENESIS-REPLACE-WITH---\nusername\n[END_EDIT]", "Преименуването не е довършено"),
    ("Нека server.py печата порта.", "[WRITE_FILE: server.py]\nprint(prot)\n[END_WRITE]\n[RUN_CMD: python server.py]",
     "Кодът, сменен в този ход, гърми")])
def test_a_half_finished_turn_is_not_ok(project, monkeypatch, capsys, request_text, reply, warned):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    gs.parse_and_execute_tools("[READ_FILE: settings.json]")
    replies, asked = [reply], []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return (replies.pop(0) if replies else "Направено е."), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([request_text, "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert rc == 1 and not out["ok"] and any(warned in w for w in out["warnings"]), out["warnings"]
    assert sum("СЕГА" in a and ("още стои тук" in a or "гърми" in a) for a in asked) == 1


SERVER = "HOST = '127.0.0.1'\nPORT = 8000\n\n\ndef address():\n    return f'{HOST}:{PORT}'\n\n\nprint(address())\n"
FIXED = "import os\n\n" + SERVER.replace("8000", "os.environ.get('PORT', 8000)")


@pytest.mark.parametrize("source, body, taken", [
    (SERVER, FIXED, True),
    (SERVER.replace("\n\n\ndef", "\nimport os\n\n\ndef"), FIXED, True),                     # вносът се мести горе
    ("import sys\n" + SERVER, FIXED, True),                                                 # неползван внос си тръгва
    (SERVER, "import os\n\nprint(address())\n", False)])                                    # откъс
def test_the_whole_file_may_start_with_a_new_import(ws, source, body, taken):
    (ws / "server.py").write_text(source, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: server.py]")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: server.py]\n{body}[END_EDIT]")[0]
    assert ("✓" in out) is taken
    assert (ws / "server.py").read_text(encoding="utf-8") == (body if taken else source)
    assert "Вече ги няма" not in out


def test_an_import_still_in_use_is_not_dropped(ws):
    (ws / "server.py").write_text("import sys\n" + SERVER + "print(sys.path)\n", encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: server.py]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: server.py]\n{FIXED}print(sys.path)\n[END_EDIT]")
    text = (ws / "server.py").read_text(encoding="utf-8")
    assert "import sys" in text and "import os" in text and "os.environ" in text


@pytest.mark.parametrize("frames, line", [
    ('File "C:\\\\work\\\\order.py", line 2, in <module>', "print('a' + 1)"),
    ('File "order.py", line 2, in <module>\n  File "/usr/lib/python3/json.py", line 7, in x', "print('a' + 1)"),
    ('File "order.py", line 99, in <module>', ""), ('File "/etc/passwd", line 1', "")])
def test_a_pasted_traceback_shows_the_line(ws, frames, line):
    (ws / "order.py").write_text("x = 1\nprint('a' + 1)\n", encoding="utf-8")
    hint = local_hint(f"Гърми ми:\nTraceback:\n  {frames}\nTypeError\nОправи го.", ws)
    assert (f"Гърми на ред 2 в order.py: `{line}`" in hint) if line else "Гърми на ред" not in hint
