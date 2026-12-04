"""The real terminal survives a hard stop, without a model key."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections import deque
from pathlib import Path

from fake_openai_provider import FakeProvider

_WRITE = {"name": "WRITE_FILE", "arguments": {"path": "stock.txt", "content": "initial\n"}}
_FOLLOWUP = {"name": "WRITE_FILE", "arguments": {"path": "continuation.txt", "content": "done\n"}}


def _env(tmp_path: Path, work: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GENESIS_") and not any(w in k for w in ("KEY", "TOKEN", "SECRET"))}
    for name in ("HOME", "DATA_DIR", "SANDBOX_DIR", "MEMORY_DIR", "HISTORY_DIR"):
        folder = tmp_path / name.lower()
        folder.mkdir()
        env["GENESIS_" + name] = str(folder)
    env.update(PYTHONPATH=str(Path(__file__).resolve().parents[1]), GENESIS_WORKSPACE=str(work),
               GENESIS_NO_PROJECT_ENV="1", GENESIS_ACCEPTANCE="0", PYTHONUTF8="1", GROQ_API_KEY="fake")
    return env


def test_kill_after_tool_then_continue_with_current_files(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    env = _env(tmp_path, work)
    command = [sys.executable, "-m", "genesis_agent.cli"]
    checkpoint = threading.Event()
    release = threading.Event()
    tested = {"name": "RUN_CMD", "arguments": {"command": f'"{sys.executable}" -m unittest -q test_stock'}}
    (work / "test_stock.py").write_text(
        'from pathlib import Path\nfrom unittest import TestCase\n\n'
        'class StockTest(TestCase):\n'
        '    def test_stock(self):\n'
        '        self.assertEqual(Path("stock.txt").read_text().strip(), "initial")\n', encoding="utf-8")

    class StallAfterTest(FakeProvider):
        def reply(self, path, body, auth):
            if body.get("tools") and sum(m.get("role") == "tool" for m in body["messages"]) >= 2:
                checkpoint.set()
                release.wait(timeout=45)
            return super().reply(path, body, auth)

    with StallAfterTest([[_WRITE], [tested]]) as provider, (tmp_path / "first.log").open("wb") as stream:
        first = subprocess.Popen(command, cwd=work, stdin=subprocess.PIPE, stdout=stream, stderr=subprocess.STDOUT,
                                 env={**env, "GENESIS_MODEL_GATEWAY": provider.url})
        try:
            assert first.stdin
            first.stdin.write("Подготви файла за склада и пусни теста.\n".encode())
            first.stdin.flush()
            assert checkpoint.wait(timeout=120), (tmp_path / "first.log").read_text("utf-8")[-3500:]
        finally:
            first.kill()
            first.communicate(timeout=20)
            release.set()

    assert (work / "stock.txt").read_text("utf-8") == "initial\n"
    history = next(Path(env["GENESIS_HISTORY_DIR"]).glob("session_*.json"))
    saved = json.loads(history.read_text("utf-8"))
    assert [m["name"] for m in saved if m["role"] == "tool"][-2:] == ["WRITE_FILE", "RUN_CMD"]
    assert saved[-1]["content"].startswith("[Възстановяване на прекъснат ход]")
    # Еквивалент на редакция от оператора между двете пускания.
    (work / "stock.txt").write_text("operator edit\n", encoding="utf-8")

    seen = []

    class Resume(FakeProvider):
        def reply(self, path, body, auth):
            if body.get("tools"):
                seen.append(body["messages"])
            return super().reply(path, body, auth)

    read = {"name": "READ_FILE", "arguments": {"path": "stock.txt"}}
    with Resume([[_WRITE], [tested], [read], [_FOLLOWUP]], final="Продължих от записа.") as model:
        result = subprocess.run(
            command + ["-c"], cwd=work, input="/report\nПродължи работата.\nизход\n",
            env={**env, "GENESIS_MODEL_GATEWAY": model.url},
            text=True, encoding="utf-8", errors="replace", timeout=120, capture_output=True, check=False,
        )
    trace = result.stdout + result.stderr
    assert result.returncode == 0, trace
    assert "Запазен е прекъснат ход" in trace
    assert "Последни разпознати тестови пускания: минало" not in trace
    assert len(seen) >= 2
    assert any("Не повтаряй завършени операции" in str(m.get("content")) for m in seen[0])
    assert any("operator edit" in str(m.get("content")) for m in seen[1] if m.get("role") == "tool")
    assert (work / "stock.txt").read_text("utf-8") == "operator edit\n"
    assert (work / "continuation.txt").read_text("utf-8") == "done\n"


def test_recovery_distinguishes_inflight_and_not_dispatched():
    import genesis_terminal_agent as gta

    calls = [{"id": name, "function": {"name": "RUN_CMD"}} for name in ("done", "active", "waiting")]
    messages = deque([{"role": "assistant", "tool_calls": calls},
                      {"role": "tool", "tool_call_id": "done", "content": "verified result"}])
    gta._close_open_tool_calls(messages, "active")
    assert messages[1]["content"] == "verified result"
    assert "неизвестен" in messages[2]["content"]
    assert "не е изпълнено" in messages[3]["content"]


def test_provider_limit_keeps_completed_tool_and_resume_instructions(tmp_path, monkeypatch):
    import genesis_skills
    import genesis_terminal_agent as gta

    monkeypatch.setattr(gta, "HISTORY_DIR", tmp_path)
    monkeypatch.setattr(gta, "WORKSPACE", str(tmp_path))
    monkeypatch.setattr(gta, "_SESSION_FILE", None)
    monkeypatch.setattr(gta, "PERSIST_HISTORY", True)
    monkeypatch.setattr(gta, "_remember", lambda *_: None)
    monkeypatch.setattr(genesis_skills, "_WORKSPACE", tmp_path)
    answer = iter([
        ("", [{"id": "test", "function": {"name": "WRITE_FILE", "arguments": _WRITE["arguments"]}}]),
        ("[Грешка: лимит на доставчика]", []),
    ])
    monkeypatch.setattr(gta, "ask_genesis", lambda *_a, **_kw: next(answer))
    messages = gta._run_turn_once(deque([{"role": "system", "content": "fixture"}]),
                                  "Запиши тестовата наличност.", gta._WatchedUI(gta.RichTurnUI()))
    assert gta._has_recovery(messages)
    assert (tmp_path / "stock.txt").read_text("utf-8") == "initial\n"
    assert any(m.get("role") == "tool" and "записани" in m["content"] for m in messages)


def test_text_tag_checkpoint_preserves_results_before_provider_error(tmp_path, monkeypatch):
    import genesis_skills
    import genesis_terminal_agent as gta

    captured = []
    monkeypatch.setattr(gta, "_save_session", lambda messages: captured.append(list(messages)))
    monkeypatch.setattr(gta, "PERSIST_HISTORY", True)
    monkeypatch.setattr(gta, "_remember", lambda *_: None)
    monkeypatch.setattr(genesis_skills, "_WORKSPACE", tmp_path)
    answer = iter([
        ("[WRITE_FILE: stock.txt]\ninitial\n[END_WRITE]", []),
        ("[Грешка: лимит на доставчика]", []),
    ])
    monkeypatch.setattr(gta, "ask_genesis", lambda *_a, **_kw: next(answer))
    gta._run_turn_once(deque([{"role": "system", "content": "fixture"}]),
                       "Запиши тестовата наличност.", gta._WatchedUI(gta.RichTurnUI()))
    assert any("Последната започната операция няма потвърден резултат" in c[-1]["content"] for c in captured)
    assert any(m["content"].startswith("[Резултат]:") and "записани" in m["content"] for m in captured[-1])
    assert (tmp_path / "stock.txt").read_text("utf-8").strip() == "initial"
