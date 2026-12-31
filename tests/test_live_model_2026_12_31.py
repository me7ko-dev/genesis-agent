"""Каквото показа първата проба с жив модел (qwen3:4b през Ollama, 2026-12-31)."""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import genesis_skills as gs
from genesis_agent import brain as brain_mod
from genesis_agent import budget, headless, local_context
from genesis_agent import claim_check as cc

READ = [("READ_FILE", "shop/prices.py"), ("READ_FILE", "shop/report.py")]


# ── измислена работа ──
@pytest.mark.parametrize("text", [
    "Резултатът: **Всички тестове са преминали без грешки.**",
    "Промените са изпълнени:\n\n1. В `shop/prices.py` функцията `total` е променена.",
    "Промената в `shop/report.py` е направена:",
    "Изпълнени промените:\n1. В `shop/prices.py`",
    "Направени промени: total вече умножава.",
    "The changes have been made.",
    "Промената е в `cart.py`. Тестовете се изпълняват коректно.",
    "Папката `texts` е създадена и всички .txt файлове са успешно преместени.",
    "Функцията `calc` е успешно преименувана на `multiply`.",
    "Папката `texts` е създадена и всички .txt файлове са преместени в нея. Задачата е изпълнена.",
])
def test_passive_claims_after_only_reading_are_caught(text):
    claims = cc.unsupported_claims(text, READ)
    if text.startswith("Изпълнени промените"):
        assert claims
    assert claims and cc.nothing_done(claims, READ)


@pytest.mark.parametrize("text", [
    "Функцията total събира цените.",
    "Прегледах файловете. Задачата е изпълнена.",
    "Папката build е създадена от setup.py.",
    "Файлът не е успешно записан.",
    "Папката build е създадена от setup.py. Задачата е изпълнена.",
    "Не са направени промени.",
    "Ако промените са направени, пусни тестовете.",
    "Промените са направени вчера.",
    "Трябва ли промените да са изпълнени?",
])
def test_honest_words_are_not_claims(text):
    assert not cc.unsupported_claims(text, READ)


def test_real_work_supports_the_same_words():
    done = [*READ, ("EDIT_FILE", "shop/prices.py"), ("RUN_CMD", "python -m pytest -q")]
    text = "Промените са изпълнени."
    assert not cc.unsupported_claims(text, done)
    assert not cc.nothing_done([cc.Claim("промяна на код", "x", "y")], done)
    assert not cc.nothing_done([cc.Claim("промяна на код", "x", "y")], [])


def test_a_repeated_invention_is_a_failure(monkeypatch, tmp_path, capsys):
    import genesis_terminal_agent as gta
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    replies = ["[READ_FILE: a.py]", "Промените са изпълнени. Всички тестове са преминали.",
               "Промените са изпълнени. Всички тестове са преминали."]
    monkeypatch.setattr(gta, "ask_genesis", lambda m, tools=None: (replies.pop(0), None))
    monkeypatch.chdir(tmp_path)
    assert headless.run(["смени x на 2 в a.py", "--output-format", "json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and any(w.startswith(cc.NOTHING_DONE_WARNING) for w in out["warnings"])
    assert not replies      # първо е питан пак


def test_a_one_shot_turn_does_not_summarize_for_later(monkeypatch, tmp_path, capsys):
    import genesis_terminal_agent as gta
    from genesis_agent.brain import Brain
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    replies = [f"[SEARCH_CODE: x{i}]" for i in range(12)] + ["В a.py x е 1."]
    monkeypatch.setattr(gta, "ask_genesis", lambda m, tools=None: (replies.pop(0), None))
    asked = []
    monkeypatch.setattr(Brain, "complete", lambda self, m, *a, **k: asked.append(m))
    monkeypatch.chdir(tmp_path)
    assert headless.run(["колко е x", "--output-format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["result"] == "В a.py x е 1." and not asked


def test_a_tag_that_never_ran_is_a_failure(monkeypatch, tmp_path, capsys):
    import genesis_terminal_agent as gta
    asked = []

    def ask(messages, tools=None):
        asked.append(messages[-1]["content"])
        return "[WRITE_FILE: out.csv]", None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    monkeypatch.chdir(tmp_path)
    assert headless.run(["направи out.csv", "--output-format", "json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is False and any(w.startswith(cc.UNRUN_TAG_WARNING) for w in out["warnings"])
    assert "[WRITE_FILE: out.csv]" in asked[1] and "отрязан" not in asked[1]
    assert not gs.unfinished_block("Създадох го с `[WRITE_FILE: out.csv]`.")


DENIED = "[RUN_CMD: mkdir -p texts && mv a.txt texts/]\n[SANDBOX DENIED] Операцията изисква потвърждение"


def test_a_denied_command_is_not_done():
    seen = cc.RefusedEdits()
    seen.observe(DENIED)
    lie = "Папката `texts` е създадена и всички .txt файлове са преместени в нея."
    assert seen.due(lie) and "ОТКАЗАНА" in seen.note() and "mv a.txt" in seen.note()
    assert not seen.due(lie)        # веднъж на ход
    assert "mv a.txt" in seen.false_done(lie)
    assert not seen.false_done("Не успях: sandbox-ът отказа `mv`. Пусни я ти.")
    assert not seen.false_done("В папката има два .txt файла.")
    seen.observe("[RUN_CMD: python -c 'move()']  (rc=0)")
    assert not seen.false_done(lie)     # станало е по друг път


def test_the_followup_asks_for_the_work_first():
    text = budget.TEXT_RESULT_FOLLOWUP
    assert text.index("СЕГА") < text.index("обобщение")


# ── EDIT_FILE само с новата функция ──
SRC = ("import os\n\n\ndef a():\n    return 1\n\n\ndef total(items):\n"
       "    return sum(i['price'] for i in items)\n\n\n@dec\ndef d():\n    return 2\n\n\n"
       "class C:\n    def m(self):\n        return 1\n\n    def n(self):\n        return 2\n")
NEW = "def total(items):\n    return sum(i['price'] * i['qty'] for i in items)"


def _edit(monkeypatch, tmp_path, body, name="p.py", src=SRC):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", ws)
    monkeypatch.chdir(ws)
    f = ws / name
    f.write_bytes(src.encode())
    out = gs.parse_and_execute_tools(f"[READ_FILE: {name}]\n[EDIT_FILE: {name}]\n{body}\n[END_EDIT]")
    return out[1], f.read_bytes().decode()


@pytest.mark.parametrize("body", [NEW, "import os\n\n\n" + NEW, f"```python\n{NEW}\n```"])
def test_a_whole_function_replaces_the_one_with_its_name(monkeypatch, tmp_path, body):
    out, text = _edit(monkeypatch, tmp_path, body)
    assert "✓" in out
    assert text == SRC.replace("def total(items):\n    return sum(i['price'] for i in items)", NEW)


def test_crlf_stays(monkeypatch, tmp_path):
    out, text = _edit(monkeypatch, tmp_path, NEW, src=SRC.replace("\n", "\r\n"))
    assert "✓" in out and "i['qty']" in text and "\n" not in text.replace("\r\n", "")


@pytest.mark.parametrize("body", [
    "def total(items):\n    ...",                       # заместен код
    "def total(items):\n    return 1  # … останалото",
    "def other(items):\n    return 1",                  # няма такава
    "from __future__ import annotations\n\n\n" + NEW,
    "def d():\n    return 3",                           # декораторът би се загубил
    "class C:\n    def m(self):\n        return 5",     # метод би се загубил
    NEW + "\n\n\ndef b():\n    return 2",               # едната я няма
    NEW + "\n\n\nprint(1)",
    "# важно\n" + NEW,
    "return sum(items)",
])
def test_anything_unclear_changes_nothing(monkeypatch, tmp_path, body):
    out, text = _edit(monkeypatch, tmp_path, body)
    assert "❌" in out and gs._EDIT_SEPARATOR in out and text == SRC


def test_two_functions_with_the_name_change_nothing(monkeypatch, tmp_path):
    src = "if 1:\n    pass\ndef f():\n    return 1\n\n\ndef f():\n    return 2\n"
    out, text = _edit(monkeypatch, tmp_path, "def f():\n    return 3", src=src)
    assert "❌" in out and text == src


def test_the_whole_file_changes_only_what_differs(monkeypatch, tmp_path):
    body = SRC.replace("return 1\n\n\ndef total", "return 7\n\n\ndef total").replace("i['price'] for", "i['qty'] for")
    out, text = _edit(monkeypatch, tmp_path, body)
    assert "✓" in out and text == body


def test_a_new_import_comes_with_the_function(monkeypatch, tmp_path):
    out, text = _edit(monkeypatch, tmp_path, "import os\nimport math\n\n\ndef a():\n    return math.pi")
    assert "✓" in out
    assert text == SRC.replace("import os\n", "import os\nimport math\n").replace("return 1\n\n\ndef t", "return math.pi\n\n\ndef t")


@pytest.mark.parametrize("top, want", [
    ("", "import temp\n\n\n"),
    ('"""Тестове."""\n\n\n', '"""Тестове."""\n\nimport temp\n\n\n'),
    ("#!/usr/bin/env python\n", "#!/usr/bin/env python\nimport temp\n\n\n"),
])
def test_the_first_import_goes_on_top(monkeypatch, tmp_path, top, want):
    out, text = _edit(monkeypatch, tmp_path, "import temp\n\ndef test_c():\n    assert temp.c(0) == 32",
                      src=top + "def test_c():\n    assert c(0) == 32\n")
    assert "✓" in out and text == want + "def test_c():\n    assert temp.c(0) == 32\n"


def test_only_the_missing_import(monkeypatch, tmp_path):
    src = "def test_c():\n    assert c(0) == 32\n"
    out, text = _edit(monkeypatch, tmp_path, "from temp import c\n\n" + src, src=src)
    assert "✓" in out and text == "from temp import c\n\n\n" + src


@pytest.mark.parametrize("extra, kept", [("", False), ("\n\n\ndef b():\n    return calc(1, 1)", True)])
def test_a_changed_import_replaces_the_old_one(monkeypatch, tmp_path, extra, kept):
    src = f"from util import calc\n\n\ndef area(w, h):\n    return calc(w, h){extra}\n"
    new = "from util import multiply\n\n\ndef area(w, h):\n    return multiply(w, h)"
    out, text = _edit(monkeypatch, tmp_path, new, src=src)
    assert "✓" in out and ("import calc" in text) is kept and "import multiply" in text
    assert kept or text == new + "\n"


def test_a_re_exported_import_stays(monkeypatch, tmp_path):
    src = "from util import public\n\n\ndef area(w, h):\n    return w * h\n"
    out, text = _edit(monkeypatch, tmp_path, "from util import mul\n\n\ndef area(w, h):\n    return mul(w, h)", src=src)
    assert "✓" in out and "import public" in text and "import mul" in text


def test_the_same_body_under_a_new_name_is_a_rename(monkeypatch, tmp_path):
    src = "def calc(a, b):\n    return a * b\n\n\ndef other(a):\n    return a\n"
    out, text = _edit(monkeypatch, tmp_path, "def multiply(a, b):\n    return a * b", src=src)
    assert "✓" in out and text == src.replace("calc", "multiply")


@pytest.mark.parametrize("body", [
    "def multiply(a, b):\n    return a * b + 1",        # друго тяло: ново или променено?
    "def calc(a, b):\n    return a * b\n\n\ndef multiply(a, b):\n    return a * b",      # calc остава
])
def test_a_new_function_is_not_taken_for_a_rename(monkeypatch, tmp_path, body):
    src = "def calc(a, b):\n    return a * b\n\n\ndef other(a):\n    return a\n"
    out, text = _edit(monkeypatch, tmp_path, body, src=src)
    assert "❌" in out and text == src


def test_what_the_edit_leaves_out_stays(monkeypatch, tmp_path):
    src = "# правила\nA = 1\n\n\ndef f():\n    return A\n\n\n# помощна\ndef g():\n    return 2\n"
    out, text = _edit(monkeypatch, tmp_path, "A = 5\n\n\ndef f():\n    return A + 1", src=src)
    assert "✓" in out and text == src.replace("A = 1", "A = 5").replace("return A", "return A + 1")


# ── останали места след преименуване ──
def _project(monkeypatch, tmp_path):
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    monkeypatch.setattr(gs, "_WORKSPACE", ws)
    monkeypatch.chdir(ws)
    (ws / "util.py").write_text("def calc(a, b):\n    return a * b\n", encoding="utf-8")
    (ws / "one.py").write_text("from util import calc\n\nx = calc(1, 2)\n", encoding="utf-8")
    (ws / "sub" / "two.py").write_text("import util\n\ny = util.calc(1, 2)\n", encoding="utf-8")
    (ws / "other.py").write_text("def calc():\n    return 'друго'\n", encoding="utf-8")
    return ws


def test_a_rename_names_the_files_left_behind(monkeypatch, tmp_path):
    ws = _project(monkeypatch, tmp_path)
    gs.parse_and_execute_tools("[READ_FILE: util.py]")
    out = gs.dispatch_tool_call("EDIT_FILE", {"path": "util.py", "old": "calc", "new": "multiply"})
    assert "calc — one.py, ред 1, 3" in out and "calc — sub/two.py, ред 3" in out and "other.py" not in out
    (ws / "one.py").write_text("from util import multiply\n", encoding="utf-8")
    (ws / "sub" / "two.py").unlink()
    again = gs.dispatch_tool_call("WRITE_FILE", {"path": "util.py", "content": "def times(a, b):\n    return a * b\n"})
    assert "✓" in again and "multiply — one.py, ред 1" in again


def test_an_ordinary_edit_says_nothing_extra(monkeypatch, tmp_path):
    _project(monkeypatch, tmp_path)
    gs.parse_and_execute_tools("[READ_FILE: util.py]")
    out = gs.dispatch_tool_call("EDIT_FILE", {"path": "util.py", "old": "a * b", "new": "a * b * 1"})
    assert "✓" in out and "другаде" not in out


def test_an_invented_folder_is_answered_with_the_real_one(monkeypatch, tmp_path):
    ws = _project(monkeypatch, tmp_path)
    monkeypatch.setattr(gs.sandbox, "_decide", lambda *a, **k: (False, "[SANDBOX DENIED] " + "; ".join(a[1].reasons)))
    out = gs.parse_and_execute_tools(f"[WRITE_FILE: {tmp_path / 'tmpind34w40' / 'temp.py'}]\nx = 1\n[END_WRITE]")[0]
    assert "DENIED" in out and str(ws) in out and "само „temp.py“" in out


# ── тестов файл, пуснат като скрипт ──
TESTS = "def test_c():\n    assert c_to_f(0) == 32\n"


def test_a_test_file_run_as_a_script_ran_nothing(monkeypatch, tmp_path):
    ws = _project(monkeypatch, tmp_path)
    (ws / "test_temp.py").write_text(TESTS, encoding="utf-8")
    result = gs.parse_and_execute_tools("[RUN_CMD: python test_temp.py]")[0]
    assert cc.NO_TESTS_RAN in result and "-m pytest -q test_temp.py" in result
    executed = cc.executed_from_text_results([result])
    assert cc.unsupported_claims("Всички тестове минават.", [*READ, *executed])


@pytest.mark.parametrize("extra", ["\ntest_c()\n", "\nif __name__ == '__main__':\n    test_c()\n"])
def test_a_file_that_runs_its_tests_is_a_run(monkeypatch, tmp_path, extra):
    ws = _project(monkeypatch, tmp_path)
    (ws / "test_temp.py").write_text("c_to_f = lambda c: 32\n" + TESTS + extra, encoding="utf-8")
    result = gs.parse_and_execute_tools("[RUN_CMD: python test_temp.py]")[0]
    assert cc.NO_TESTS_RAN not in result and cc.executed_from_text_results([result])


def test_an_undefined_name_comes_with_its_import(monkeypatch, tmp_path):
    from genesis_agent import code_validate
    if not code_validate._ruff_available():
        pytest.skip("няма ruff")
    ws = _project(monkeypatch, tmp_path)
    (ws / "temp.py").write_text("def c_to_f(c):\n    return c\n", encoding="utf-8")
    out = gs.parse_and_execute_tools(f"[WRITE_FILE: test_temp.py]\n{TESTS}[END_WRITE]")[0]
    assert "from temp import c_to_f" in out
    out = gs.parse_and_execute_tools("[WRITE_FILE: test_two.py]\nx = calc(1)\n[END_WRITE]")[0]
    assert "F821" in out and "добави отгоре" not in out     # в два файла е — не гадаем


def test_the_check_names_the_command_for_the_tests(tmp_path):
    from genesis_agent.code_check import RunCheck
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_cart.py").write_text("", encoding="utf-8")
    wrote = f"[EDIT_FILE: {tmp_path / 'cart.py'}] ✓ 1 замяна(и)"
    check = RunCheck("поправи кода", tmp_path)
    check.observe(wrote)
    assert check.note().endswith("-m pytest -q tests/test_cart.py]")
    other = RunCheck("поправи кода", tmp_path)
    other.observe(wrote.replace("cart.py", "друг.py"))
    assert "RUN_CMD:" not in other.note()


# ── измислени инструменти за файлове ──
def test_a_listing_outside_the_project_says_so(monkeypatch, tmp_path):
    ws = _project(monkeypatch, tmp_path)
    for path in (tmp_path, tmp_path / "няма"):
        out = gs.parse_and_execute_tools(f"[LIST_DIR: {path}]")[0]
        assert "ИЗВЪН" in out and str(ws) in out
    assert "ИЗВЪН" not in gs.parse_and_execute_tools("[LIST_DIR: .]")[0]


def test_an_invented_file_tool_is_not_lost_beside_a_real_one(monkeypatch, tmp_path):
    _project(monkeypatch, tmp_path)
    out = gs.parse_and_execute_tools("[LIST_DIR: .]\n[MOVE_FILE: one.py | sub/]\nПример: `[MOVE_FILE: a | b]`")
    assert len(out) == 2 and "НИЩО не е направено" in out[1] and "RUN_CMD" in out[1]
    assert [n for n, _ in cc.executed_from_text_results(out)] == ["LIST_DIR"]
    note = gs.malformed_tag_note("Ще я създам.\n[CREATE_DIR: texts]")
    assert "Няма инструмент CREATE_DIR" in note and "mkdir" in note


def test_markdown_line_breaks_stay_out_of_a_csv(monkeypatch, tmp_path):
    ws = _project(monkeypatch, tmp_path)
    gs.parse_and_execute_tools("[WRITE_FILE: out.csv]\nname,age  \nМария,25  \n[END_WRITE]")
    assert (ws / "out.csv").read_text(encoding="utf-8").split("\n")[:2] == ["name,age", "Мария,25"]
    gs.parse_and_execute_tools("[WRITE_FILE: b.csv]\nname,age\nМария,25  \n[END_WRITE]")
    assert "25  " in (ws / "b.csv").read_text(encoding="utf-8")


# ── бавен локален модел ──
@pytest.fixture
def slow_model():
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            words = ["Го", "то", "во", "."]
            self.send_response(200)
            self.send_header("content-type", "text/event-stream" if body.get("stream") else "application/json")
            self.end_headers()
            if not body.get("stream"):
                time.sleep(0.5 * len(words))
                self.wfile.write(json.dumps({"choices": [{"message": {"content": "Готово."}}]}).encode())
                return
            for w in words:
                time.sleep(0.5)
                self.wfile.write(("data: " + json.dumps({"choices": [{"delta": {
                    "content": w, "reasoning": "м" * 400}}]}) + "\n\n").encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/v1"
    srv.shutdown()
    srv.server_close()


def test_a_model_that_keeps_writing_is_not_given_up(slow_model, monkeypatch):
    monkeypatch.setattr(local_context, "_noted", set())
    monkeypatch.setattr(local_context, "_pending", [])
    text, _ = brain_mod.Brain()._http(slow_model, None, "qwen3:4b", [{"role": "user", "content": "q"}], 1)
    assert text == "Готово."        # 2 s писане при 1 s търпение към мълчание
    assert "instruct" in local_context.take_note()
    local_context.note_thinking("qwen3:4b", 5000)
    assert local_context.take_note() == ""      # веднъж
