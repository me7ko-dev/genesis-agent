"""„Готово, създадох c.txt.“, казано и след подканата, без такъв файл
(2026-12-26, e2e с фалшив Ollama): `genesis -p` излизаше с код 0 и ok:true."""
from __future__ import annotations

import io
import json
from collections import deque

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta
from genesis_agent import claim_check, headless


@pytest.fixture
def says(monkeypatch, tmp_path, capsys):
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", ws)

    def script(*replies: str) -> dict:
        left = deque(replies)
        monkeypatch.setattr(gta, "ask_genesis", lambda messages, tools=None: (left.popleft(), None))
        monkeypatch.setattr("sys.stdin", io.StringIO(""))
        code = headless.run(["направи c.txt", "--json", "--cwd", str(ws)])
        return {**json.loads(capsys.readouterr().out), "rc": code, "ws": ws}
    return script


def test_a_repeated_claim_for_a_missing_file_is_a_failure(says):
    r = says("Готово, създадох c.txt.", "Готово, създадох c.txt.")
    assert r["rc"] == 1 and not r["ok"]
    assert r["error"].startswith(claim_check.MISSING_FILE_WARNING) and "c.txt" in r["error"]


def test_the_file_written_after_the_nudge_is_a_success(says):
    r = says("Готово, създадох c.txt.", "[WRITE_FILE: c.txt]\nx\n[END_WRITE]", "Готово, създадох c.txt.")
    assert r["rc"] == 0 and r["ok"] and (r["ws"] / "c.txt").exists()


def test_an_existing_file_or_no_name_is_not_a_failure(says):
    assert says("Готово, създадох файла.", "Готово, създадох файла.")["rc"] == 0
