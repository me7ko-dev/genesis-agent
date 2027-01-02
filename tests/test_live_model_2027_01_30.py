"""Тридесет и четвърта проба с жив qwen3:4b (2027-01-02): дълъг лог при 4096 токена, форма с novalidate."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent import local_context
from genesis_agent.brain import Brain
from genesis_agent.claim_check import local_hint
from genesis_agent.list_check import RequiredCheck

LOG = "".join(f"2026-12-{i % 28 + 1:02d} {'ERROR' if i % 7 == 0 else 'INFO'} събитие {i}\n" for i in range(1, 301))
TOO_LONG = ('HTTP_400: {"error":{"message":"request (5881 tokens) exceeds the available context size (4096 tokens), '
            'try increasing it","type":"invalid_request_error"}}')


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _msgs(log: str) -> list[dict]:
    return [{"role": "system", "content": "Помагай."}, {"role": "user", "content": "Колко?"},
            {"role": "assistant", "content": "[READ_FILE: log.txt]"}, {"role": "system", "content": f"[Резултат]:\n[READ_FILE: log.txt]\n{log}"}]


def test_digits_are_tokens_of_their_own():
    first = "".join(LOG.splitlines(keepends=True)[:79])
    assert 1400 < local_context.estimate_tokens(first) < 1900                     # мерено: ~1490
    assert 1900 < local_context.estimate_tokens("".join(f"{i},{i * 7 % 50},{i * 3.5:.2f}\n" for i in range(1, 150))) < 2000
    assert sum(map(local_context._tokens, local_context.fit(_msgs(LOG), 4096))) <= 4096 - 819


def test_a_refused_request_is_sent_again_shorter(monkeypatch):
    monkeypatch.setattr(local_context, "context_for", lambda *a: 100_000)
    sent = []

    def http(self, b, k, m, messages, *a, **kw):
        sent.append(messages)
        if len(sent) == 1:
            raise RuntimeError(TOO_LONG)
        return "42", None
    monkeypatch.setattr(Brain, "_http", http)
    assert Brain.__new__(Brain)._call("ollama_local", "qwen3:4b", _msgs(LOG)) == ("42", None)
    assert len(str(sent[1])) < len(str(sent[0])) * 0.8 and sent[1][1] == sent[0][1]


@pytest.mark.parametrize("error, msgs", [("HTTP_500: друго", _msgs(LOG)), (TOO_LONG, _msgs("къс"))])
def test_other_refusals_are_not_repeated(monkeypatch, error, msgs):
    monkeypatch.setattr(local_context, "context_for", lambda *a: 100_000)
    sent = []
    monkeypatch.setattr(Brain, "_http", lambda *a, **kw: sent.append(1) or (_ for _ in ()).throw(RuntimeError(error)))
    with pytest.raises(RuntimeError):
        Brain.__new__(Brain)._call("ollama_local", "qwen3:4b", msgs)
    assert len(sent) == 1


def test_the_last_of_the_counted_lines(ws):
    (ws / "log.txt").write_text(LOG, encoding="utf-8")
    hint = local_hint("Колко ERROR реда има в log.txt и кой е последният?", ws)
    assert "42 реда в log.txt съдържат „ERROR“. Последният такъв ред е „2026-12-15 ERROR събитие 294“ (ред 294 на файла)." in hint and "Първият" not in hint
    assert "съдържат „ERROR“.)" in local_hint("Колко ERROR реда има в log.txt?", ws)
    assert "Първият такъв ред е „2026-12-08 ERROR събитие 7“" in local_hint("How many ERROR lines are in log.txt and which are the first and the last?", ws)
    assert "Преброено" not in local_hint("Колко ERROR реда има в log.txt и кой е последният след 15-и?", ws)
    assert "0 реда" in local_hint("Колко FATAL реда има в log.txt и кой е последният?", ws)


FORM = '<form method="post" novalidate>\n<input name="a" required>\n</form>\n'


def test_required_fields_are_really_required(ws):
    c = RequiredCheck("Добави в index.html форма с име. Всички полета да са задължителни.", ws)
    gs.parse_and_execute_tools(f"[WRITE_FILE: index.html]\n{FORM}[END_WRITE]")
    assert "novalidate" in c.wrong()
    gs.parse_and_execute_tools(c.shown("Готово."))
    assert (ws / "index.html").read_text(encoding="utf-8") == FORM.replace(" novalidate", "") and not c.wrong()


@pytest.mark.parametrize("ask, page", [
    ("Добави форма в index.html", FORM), ("Полетата в index.html да са задължителни", FORM + "<script src='v.js'></script>"),
    ("Полетата в index.html да са задължителни", FORM.replace(" novalidate", ""))])
def test_forms_that_are_left_alone(ws, ask, page):
    (ws / "index.html").write_text(page, encoding="utf-8")
    assert not RequiredCheck(ask, ws).wrong()
