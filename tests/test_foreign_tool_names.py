"""Малките модели викат инструментите с имената и ключовете на други агенти
(2026-12-26, e2e с фалшив Ollama): `file_path` четеше самата папка, `bash` и
`list_files` връщаха само „сгрешен синтаксис“, а локалният модел беше PAID."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta
from genesis_agent.tool_schemas import FULL_TOOLS


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setattr(gs, "_WORKSPACE", tmp_path)
    (tmp_path / "a.txt").write_text("едно\n", encoding="utf-8")
    return tmp_path


def _call(name: str, **args) -> str:
    return f"<tool_call>{json.dumps({'name': name, 'arguments': args}, ensure_ascii=False)}</tool_call>"


def test_file_path_means_path(ws):
    assert "едно" in gs.dispatch_tool_call("READ_FILE", {"file_path": "a.txt"})


def test_claude_code_edit_arguments(ws):
    gs.dispatch_tool_call("READ_FILE", {"path": "a.txt"})
    gs.dispatch_tool_call("EDIT_FILE", {"file_path": "a.txt", "old_string": "едно", "new_string": "две"})
    assert (ws / "a.txt").read_text(encoding="utf-8") == "две\n"


def test_our_key_wins_over_the_alias(ws):
    out = gs.dispatch_tool_call("READ_FILE", {"path": "a.txt", "file": "няма.txt"})
    assert "едно" in out


@pytest.mark.parametrize("name, args, missing", [
    ("WRITE_FILE", {"path": "нов.txt"}, "content"),
    ("EDIT_FILE", {"path": "a.txt", "old": "едно"}, "new"),
    ("READ_FILE", {"какво": "a.txt"}, "path"),
    ("RUN_CMD", {}, "command"),
])
def test_missing_argument_is_named_and_nothing_changes(ws, name, args, missing):
    """WRITE_FILE без content правеше празен файл, EDIT_FILE без new триеше."""
    gs.dispatch_tool_call("READ_FILE", {"path": "a.txt"})
    out = gs.dispatch_tool_call(name, args)
    assert out.startswith(f"[{name}] ❌") and f"`{missing}`" in out
    assert [p.name for p in ws.iterdir() if p.is_file()] == ["a.txt"]
    assert (ws / "a.txt").read_text(encoding="utf-8") == "едно\n"


@pytest.mark.parametrize("name, args, canonical", [
    ("bash", {"command": "echo ok"}, "RUN_CMD"),
    ("list_files", {"path": "."}, "LIST_DIR"),
    ("Read", {"file_path": "a.txt"}, "READ_FILE"),
    ("grep", {"pattern": "едно"}, "SEARCH_CODE"),
])
def test_foreign_names_run_our_tool(ws, name, args, canonical):
    out = gs.parse_and_execute_tools(_call(name, **args))
    assert len(out) == 1 and out[0].startswith(f"[{canonical}") and "❌" not in out[0]


def test_foreign_name_goes_through_the_same_gate(ws):
    from genesis_agent import plan_mode
    plan_mode.set_active(True)
    try:
        out = gs.parse_and_execute_tools(_call("write", file_path="b.txt", content="x"))
    finally:
        plan_mode.set_active(False)
    assert "⏸" in out[0] and not (ws / "b.txt").exists()


def test_unknown_name_is_named_with_the_real_ones():
    note = gs.malformed_tag_note(_call("teleport", to="x"))
    assert "`teleport`" in note and "READ_FILE" in note


def test_aliases_point_to_real_tools_and_arguments():
    from genesis_agent import tool_schemas as ts
    names = {t["function"]["name"] for t in FULL_TOOLS}
    keys = {k for t in FULL_TOOLS for k in t["function"]["parameters"]["properties"]}
    assert set(ts.TOOL_ALIASES.values()) <= names
    assert not {a.upper() for a in ts.TOOL_ALIASES} & names
    assert set(ts.ARGUMENT_ALIASES) <= keys


def test_the_local_model_is_free():
    assert gta.is_free_model("ollama_local", "qwen3:4b")


@pytest.mark.parametrize("local_only, shown", [("1", False), ("", True)])
def test_no_temporary_note_when_the_operator_chose_local(monkeypatch, capsys, local_only, shown):
    """„временно — пинът си остава groq“ на всеки рунд в офлайн режим."""
    import types

    from genesis_agent import brain
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", local_only)
    monkeypatch.setenv("GENESIS_CHAT_ROUTING", "0")
    monkeypatch.setattr(brain, "LOCAL_MODEL", "qwen3:4b")

    class Fake:
        def __init__(self, **_k):
            self.current = {"provider": "ollama_local", "model": "qwen3:4b"}

        def complete(self, *_a, **_k):
            return types.SimpleNamespace(raw_text="да", usage=None, tool_calls=None)
    monkeypatch.setattr(brain, "Brain", Fake)
    assert gta._ask_genesis([{"role": "user", "content": "направи файл"}])[0] == "да"
    assert ("Отговорено от" in capsys.readouterr().out) is shown


def _native(name: str, args: str = "{}") -> list[dict]:
    return [{"id": "c1", "type": "function", "function": {"name": name, "arguments": args}}]


@pytest.mark.parametrize("name, offered, expected", [
    ("bash", ["RUN_CMD", "READ_FILE"], "RUN_CMD"),
    ("read_file", ["READ_FILE"], "READ_FILE"),
    ("bash", ["READ_FILE"], "bash"),                 # само предложените: explore няма RUN_CMD
    ("write", ["write", "WRITE_FILE"], "write"),     # чужд MCP инструмент със същото име
    ("teleport", ["RUN_CMD"], "teleport"),
])
def test_native_calls_get_our_name_only_if_offered(name, offered, expected):
    from genesis_agent.tool_schemas import name_offered_tools
    tools = [{"type": "function", "function": {"name": n}} for n in offered]
    assert name_offered_tools(_native(name), tools)[0]["function"]["name"] == expected


def test_brain_returns_native_calls_with_our_names(monkeypatch):
    from genesis_agent.brain import Brain
    monkeypatch.setattr(Brain, "_call", lambda self, *a, **k: ("", _native("bash", '{"command": "echo ok"}')))
    monkeypatch.setenv("GROQ_API_KEY", "x")
    brain = Brain(pin_model=("groq", "openai/gpt-oss-120b"), use_local=False)
    reply = brain.complete([{"role": "user", "content": "пусни"}], tools=FULL_TOOLS)
    assert reply.tool_calls and reply.tool_calls[0]["function"]["name"] == "RUN_CMD", reply.raw_text


def test_unknown_native_name_lists_the_real_ones():
    out = gs.dispatch_tool_call("teleport", {})
    assert "Непознат tool" in out and "READ_FILE" in out
