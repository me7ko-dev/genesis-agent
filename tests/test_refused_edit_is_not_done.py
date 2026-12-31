"""EDIT_FILE върна ❌, моделът каза „Готово, смених го.“, а `genesis -p` — код 0
(2026-12-28, e2e с фалшив Ollama)."""
from __future__ import annotations

import io
import json
from collections import deque

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta
from genesis_agent import claim_check, headless

BAD = "[EDIT_FILE: a.txt]\nняма такъв\n---GENESIS-REPLACE-WITH---\nдве\n[END_EDIT]"
GOOD = "[EDIT_FILE: a.txt]\nедно\n---GENESIS-REPLACE-WITH---\nдве\n[END_EDIT]"


@pytest.fixture
def says(monkeypatch, tmp_path, capsys):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("едно\n", encoding="utf-8")
    monkeypatch.setattr(gs, "_WORKSPACE", ws)

    def script(*replies: str) -> dict:
        left, seen = deque(replies), []

        def ask(messages, tools=None):
            seen.append(str(messages[-1]["content"]))
            return left.popleft(), None
        monkeypatch.setattr(gta, "ask_genesis", ask)
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        code = headless.run(["смени едно с две в a.txt", "--json", "--cwd", str(ws)])
        return {**json.loads(capsys.readouterr().out), "rc": code, "seen": seen, "left": len(left),
                "text": (ws / "a.txt").read_text(encoding="utf-8")}
    return script


def test_the_model_is_told_and_can_finish_the_edit(says):
    r = says(BAD, "Готово, смених го.", GOOD, "Готово, смених го.")
    assert (r["rc"], r["text"], r["left"]) == (0, "две\n", 0)
    assert "ОТКАЗАН" in r["seen"][2] and "a.txt" in r["seen"][2]


def test_a_repeated_done_without_the_edit_is_a_failure(says):
    r = says(BAD, "Готово, смених го.", "Готово, смених го.")
    assert r["rc"] == 1 and r["error"].startswith(claim_check.REFUSED_EDIT_WARNING)


@pytest.mark.parametrize("answer", ["Не успях да намеря текста в a.txt.", "I could not find that text."])
def test_an_honest_answer_is_left_alone(says, answer):
    r = says(BAD, answer)
    assert r["rc"] == 0 and r["left"] == 0


def _after(*results: str) -> claim_check.RefusedEdits:
    r = claim_check.RefusedEdits()
    for x in results:
        r.observe(x)
    return r


@pytest.fixture
def no(tmp_path):
    (tmp_path / "a.py").write_text("x\n")
    return f"[EDIT_FILE: {tmp_path / 'a.py'}] ❌ Anchor-ът не е намерен в a.py."


def test_a_file_changed_later_by_anything_settles_it(no, tmp_path):
    r = _after(no)
    (tmp_path / "a.py").write_text("поправен\n", encoding="utf-8")      # sed, скрипт, под-агент
    assert not r.due("Готово.")


@pytest.mark.parametrize("later", ["[RUN_CMD: pytest -q]  (rc=0)\n1 passed", "[READ_FILE: a.py]\nx"])
def test_other_commands_do_not_settle_it(no, later):
    assert _after(no, later).due("Готово.")


def test_a_wrong_path_followed_by_the_right_one_is_settled(tmp_path):
    assert not _after(f"[EDIT_FILE: {tmp_path / 'няма.py'}] ❌ Файлът не съществува",
                      f"[EDIT_FILE: {tmp_path / 'a.py'}] ✓ 1 замяна(и)").due("Готово.")


def test_an_edit_that_was_not_needed_is_not_a_refusal(no):
    assert not _after(no + "\nНовият текст вече е във файла (L3) — може редакцията да е направена.").due("Готово.")


def test_another_written_file_gets_the_reminder_but_not_the_failure(no):
    r = _after(no, "[WRITE_FILE: /w/b.py] ✓ записани")
    assert r.due("Готово.") and not r.due("Готово.") and r.false_done("Готово.") == ""


def _truncated_patch():
    return "<tool_call>" + json.dumps({"name": "apply_patch", "arguments": {
        "input": "*** Begin Patch\n*** Update File: a.txt\n@@\n-едно\n+две\n"
    }}, ensure_ascii=False) + "</tool_call>"


def test_repeated_done_after_pathless_patch_refusal_is_failure(says):
    r = says(_truncated_patch(), "Готово, смених го.", "Готово, смених го.")
    assert r["text"] == "едно\n"
    assert r["rc"] == 1 and not r["ok"], r
    assert "пач" in r["seen"][2].lower()


def test_pathless_patch_refusal_can_be_corrected(says):
    r = says(_truncated_patch(), "Готово, смених го.", GOOD, "Готово, смених го.")
    assert r["rc"] == 0 and r["text"] == "две\n" and r["left"] == 0


def test_honest_pathless_patch_refusal_is_not_false_done(says):
    r = says(_truncated_patch(), "Не успях да приложа пача.")
    assert r["rc"] == 0 and r["text"] == "едно\n" and r["left"] == 0
