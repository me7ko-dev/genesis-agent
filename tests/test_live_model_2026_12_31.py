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
])
def test_passive_claims_after_only_reading_are_caught(text):
    claims = cc.unsupported_claims(text, READ)
    if text.startswith("Изпълнени промените"):
        assert claims
    assert claims and cc.nothing_done(claims, READ)


@pytest.mark.parametrize("text", [
    "Функцията total събира цените.",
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
    "import sys\n\n\n" + NEW,                           # нов внос би се загубил
    "def d():\n    return 3",                           # декораторът би се загубил
    "class C:\n    def m(self):\n        return 5",     # метод би се загубил
    NEW + "\n\n\ndef a():\n    return 2",               # две наведнъж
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
