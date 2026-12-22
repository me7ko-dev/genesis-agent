"""Automatic terminal compaction and resume with synthetic model outcomes."""
import json
from collections import deque
from types import SimpleNamespace

import pytest

import genesis_terminal_agent as gta
from genesis_agent import brain, workspace_memory


@pytest.mark.parametrize("strict,summary,expect_exact", [
    (True, "Error: no free model available", True),
    (True, "Резюме: избран е синият вариант.", False),
    (False, "Error: no model available", False),
])
def test_automatic_compaction_save_and_resume(monkeypatch, tmp_path, strict, summary, expect_exact):
    if strict:
        monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    else:
        monkeypatch.delenv("GENESIS_STRICT_FREE_CLOUD", raising=False)
    history_file = tmp_path / "synthetic.json"
    monkeypatch.setattr(gta, "_session_file", lambda: history_file)
    monkeypatch.setattr(gta, "HISTORY_DIR", tmp_path)
    monkeypatch.setattr(gta, "PERSIST_HISTORY", True)
    monkeypatch.setattr(gta, "_remember", lambda *a: None)
    monkeypatch.setattr(gta, "ask_genesis", lambda *a, **k: ("Разбрах.", []))
    monkeypatch.setattr(workspace_memory, "auto_capture", lambda *a: {})
    monkeypatch.setattr(brain, "_load_keys", lambda: {})
    monkeypatch.setattr(brain.Brain, "complete", lambda *a, **k: SimpleNamespace(raw_text=summary))
    exact = "Избирам СИНЯ, не ЗЕЛЕНА папка."
    initial = [{"role": "system", "content": "synthetic"}, {"role": "user", "content": exact}]
    initial.extend({"role": "assistant" if i % 2 == 0 else "user", "content": str(i)} for i in range(15))
    history = deque(initial, maxlen=gta._HISTORY_MAXLEN)
    out = gta.run_turn(history, "Следваща реплика.", gta.TurnUI())
    if expect_exact:
        out = gta.run_turn(out, "Още една реплика.", gta.TurnUI())
    saved = json.loads(history_file.read_text(encoding="utf-8"))
    restored = list(gta._restore_session(saved, "new system"))
    assert any(m["content"] == "Разбрах." for m in restored)
    assert any(m["content"] == exact for m in restored) == expect_exact
    assert any(summary in m["content"] for m in restored) == (not summary.startswith("Error:"))
    assert out.maxlen == history.maxlen
