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
    monkeypatch.setattr(brain, "_load_keys", dict)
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


def test_strict_recovery_preserves_unsubmitted_history(monkeypatch, tmp_path):
    monkeypatch.setenv("GENESIS_STRICT_FREE_CLOUD", "1")
    history_file = tmp_path / "synthetic.json"
    monkeypatch.setattr(gta, "_session_file", lambda: history_file)
    monkeypatch.setattr(gta, "HISTORY_DIR", tmp_path)
    monkeypatch.setattr(gta, "PERSIST_HISTORY", True)
    monkeypatch.setattr(gta, "_remember", lambda *a: None)
    monkeypatch.setattr(gta, "ask_genesis", lambda *a, **k: ("Разбрах.", []))
    monkeypatch.setattr(workspace_memory, "auto_capture", lambda *a: {})
    monkeypatch.setattr(brain, "_load_keys", dict)
    submitted = []
    replies = iter(["Error: limit", "Error: limit", "Успешно резюме."])

    def complete(self, messages, *args, **kwargs):
        submitted.append(messages[-1]["content"])
        return SimpleNamespace(raw_text=next(replies))

    monkeypatch.setattr(brain.Brain, "complete", complete)
    decision = "РЕШЕНИЕ: синя папка."
    initial = [{"role": "system", "content": "synthetic"}]
    initial.extend({"role": "user" if i % 2 == 0 else "assistant",
                    "content": decision if i == 17 else f"{i:02} " + "x" * 500}
                   for i in range(26))
    history = deque(initial, maxlen=gta._HISTORY_MAXLEN)
    for i in range(3):
        history = gta.run_turn(history, f"Следваща реплика {i}.", gta.TurnUI())
        saved = json.loads(history_file.read_text(encoding="utf-8"))
        history = gta._restore_session(saved, "new system")
        assert any(m["content"] == decision for m in history), f"lost after attempt {i + 1}"
    assert len(submitted) == 3
    assert all(len(s) <= 8000 and decision not in s for s in submitted)
    assert any("Успешно резюме." in m["content"] for m in history)


def test_strict_recovery_keeps_entire_tool_group_at_budget_boundary(monkeypatch):
    monkeypatch.setattr(brain, "_load_keys", dict)
    submitted = []

    def complete(self, messages, *args, **kwargs):
        submitted.append(messages[-1]["content"])
        return SimpleNamespace(raw_text="Успешно резюме.")

    monkeypatch.setattr(brain.Brain, "complete", complete)
    before = [{"role": "user" if i % 2 == 0 else "assistant", "content": "x" * 500}
              for i in range(14)]
    group = [
        {"role": "assistant", "content": "a" * 500, "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "read", "arguments": "{}"}},
            {"id": "call_2", "type": "function", "function": {"name": "read", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "call_1", "content": "b" * 500},
        {"role": "tool", "tool_call_id": "call_2", "content": "c" * 500},
    ]
    tail = [{"role": "user" if i % 2 == 0 else "assistant", "content": str(i)}
            for i in range(20)]
    history = deque([{"role": "system", "content": "synthetic"}] + before + group + tail,
                    maxlen=200)
    out = brain.Brain.compact_chat_history(history, preserve_on_failure=True)
    assert list(out)[2:] == group + tail
    assert out.maxlen == history.maxlen
    assert len(submitted) == 1
    assert len(submitted[0]) <= 8000 and "a" * 500 not in submitted[0]


def test_strict_recovery_retains_history_when_no_reducing_group_fits(monkeypatch):
    monkeypatch.setattr(brain, "_load_keys", dict)

    def unexpected(*args, **kwargs):
        pytest.fail("summary should not be requested for an incomplete tool group")

    monkeypatch.setattr(brain.Brain, "complete", unexpected)
    first = {"role": "assistant", "content": "a" * 500, "tool_calls": [
        {"id": f"call_{i}", "type": "function", "function": {"name": "read", "arguments": "{}"}}
        for i in range(20)
    ]}
    group = [first] + [{"role": "tool", "tool_call_id": f"call_{i}", "content": "x" * 500}
                       for i in range(20)]
    tail = [{"role": "user" if i % 2 == 0 else "assistant", "content": str(i)}
            for i in range(20)]
    history = deque([{"role": "system", "content": "synthetic"}] + group + tail, maxlen=200)
    assert brain.Brain.compact_chat_history(history, preserve_on_failure=True) is history
