"""Родните формати на малките локални модели (2026-12-23): Qwen/Hermes пишат
`<tool_call>{"name": …}</tool_call>`, а не нашите тагове. Дотук нищо не
тръгваше. И обратното: таг в `<think>…</think>` е размисъл, не извикване."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import genesis_skills as gs
from genesis_agent import explore, model_router

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def ran(monkeypatch, tmp_path):
    monkeypatch.setattr(gs, "_WORKSPACE", tmp_path)     # запис мимо подменения инструмент
    calls: list = []
    monkeypatch.setattr(gs, "_dispatch", lambda n, a: calls.append((n, a)) or f"[{n}] ok")
    return calls


def _call(name: str, key: str = "arguments", **args) -> str:
    return json.dumps({"name": name, key: args}, ensure_ascii=False)


@pytest.mark.parametrize("text", [
    f"<tool_call>\n{_call('LIST_DIR', path='src')}\n</tool_call>",
    f"Ще погледна.\n<tool_call>{_call('list_dir', path='src')}</tool_call>",
    f"<tool_call>\n{_call('LIST_DIR', path='src')}",
    f"<tool_call>{_call('LIST_DIR', 'parameters', path='src')}</tool_call>",
    _call("LIST_DIR", path="src"),
    f"```json\n{_call('LIST_DIR', path='src')}\n```",
    "<function=LIST_DIR>\n<parameter=path>\nsrc\n</parameter>\n</function>",
    "<tool_call>\n<function=list_dir>\n<parameter=path>\nsrc\n</parameter>\n</function>\n</tool_call>",
])
def test_native_formats_run(text, ran):
    assert gs.parse_and_execute_tools(text) == ["[LIST_DIR] ok"]
    assert ran == [("LIST_DIR", {"path": "src"})]


def test_several_calls_keep_their_order(ran):
    gs.parse_and_execute_tools(f"<tool_call>{_call('READ_FILE', path='a')}</tool_call>\n"
                               f"<tool_call>{_call('READ_FILE', path='b', offset=5)}</tool_call>")
    assert ran == [("READ_FILE", {"path": "a"}), ("READ_FILE", {"path": "b", "offset": 5})]


def test_function_parameters_get_their_schema_type(ran):
    gs.parse_and_execute_tools("<function=READ_FILE><parameter=path>a</parameter>"
                               "<parameter=offset>5</parameter></function>")
    assert ran == [("READ_FILE", {"path": "a", "offset": 5})]


def test_tags_inside_json_arguments_are_content(ran, monkeypatch):
    shell: list = []
    monkeypatch.setitem(gs._SIMPLE_DISPATCH, "RUN_CMD", lambda a: shell.append(a) or "x")
    body = "Пример: [RUN_CMD: rm -rf x] </tool_call>\n[WRITE_FILE: z]\nq\n[END_WRITE]"
    gs.parse_and_execute_tools(f"<tool_call>{_call('WRITE_FILE', path='d.md', content=body)}</tool_call>")
    assert ran == [("WRITE_FILE", {"path": "d.md", "content": body})] and shell == []


@pytest.mark.parametrize("text", [
    f"Форматът е:\n```\n<tool_call>{_call('RUN_CMD', command='ls')}</tool_call>\n```\nтова е.",
    f"Пишеш `<tool_call>{_call('RUN_CMD', command='ls')}</tool_call>` и готово.",
    f"Отговорът е {_call('RUN_CMD', command='ls')} в чист вид.",
    '{"name": "Genesis", "arguments": {"x": 1}}',
    '{"name": "RUN_CMD"}',
    '<tool_call>{"name": "RUN_CMD", "arguments": {"command": "ls',
])
def test_examples_data_and_cut_calls_do_not_run(text, ran):
    assert gs.parse_and_execute_tools(text) == [] and ran == []


def test_call_inside_a_written_file_is_content(ran, tmp_path, monkeypatch):
    monkeypatch.setattr(gs, "_WORKSPACE", tmp_path)
    line = f"<tool_call>{_call('RUN_CMD', command='ls')}</tool_call>"
    gs.parse_and_execute_tools(f"[WRITE_FILE: doc.md]\n{line}\n[END_WRITE]")
    assert ran == [] and (tmp_path / "doc.md").read_text(encoding="utf-8").strip() == line


def test_windows_path_with_raw_backslashes(ran):
    gs.parse_and_execute_tools(
        r'<tool_call>{"name": "READ_FILE", "arguments": {"path": "C:\Users\new\tests"}}</tool_call>')
    assert ran == [("READ_FILE", {"path": r"C:\Users\new\tests"})]


def test_plan_mode_refuses_the_json_form_too(tmp_path, monkeypatch):
    from genesis_agent import plan_mode
    monkeypatch.setattr(gs, "_WORKSPACE", tmp_path)
    plan_mode.set_active(True)
    try:
        out = gs.parse_and_execute_tools(
            f"<tool_call>{_call('WRITE_FILE', path='a.txt', content='x')}</tool_call>")
    finally:
        plan_mode.set_active(False)
    assert "⏸" in out[0] and not (tmp_path / "a.txt").exists()


# ── размисълът не се изпълнява ──────────────────────────────────────────────
def test_tags_in_leading_think_do_not_run(monkeypatch):
    shell: list = []
    monkeypatch.setitem(gs._SIMPLE_DISPATCH, "RUN_CMD", lambda a: shell.append(a) or "x")
    think = f"<think>\nМоже [RUN_CMD: git reset --hard], или <tool_call>{_call('RUN_CMD', command='q')}</tool_call>\n</think>\n"
    assert gs.parse_and_execute_tools(think + "Готово.") == []
    assert not gs.looks_like_attempted_tool_tag(think + "Готово.")
    gs.parse_and_execute_tools(think + "[RUN_CMD: echo ok]")
    assert shell == ["echo ok"]


def test_think_text_in_a_written_file_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(gs, "_WORKSPACE", tmp_path)
    gs.parse_and_execute_tools("[WRITE_FILE: a.txt]\n<think>x</think>\n[END_WRITE]")
    assert "<think>x</think>" in (tmp_path / "a.txt").read_text(encoding="utf-8")


# ── EXPLORE и лекият модел ──────────────────────────────────────────────────
def test_explorer_runs_json_calls_but_only_reads(ran):
    replies = iter([(f"<tool_call>{_call('READ_FILE', path='a')}</tool_call>\n"
                     f"<tool_call>{_call('RUN_CMD', command='ls')}</tool_call>"), "ANSWER"])
    out = explore.explore("q", complete=lambda m, tools=None: SimpleNamespace(
        raw_text=next(replies), tool_calls=None))
    assert ran == [("READ_FILE", {"path": "a"})] and "ANSWER" in out


@pytest.mark.parametrize("text", [f"<tool_call>{_call('LIST_DIR', path='.')}</tool_call>",
                                  _call("LIST_DIR", path=".")])
def test_light_model_json_call_escalates(text):
    assert model_router.light_reply_needs_escalation(text, None)
    assert gs.first_tool_tag(text) == ("LIST_DIR", ".")


# ── сгрешено число в настройка ──────────────────────────────────────────────
@pytest.mark.parametrize("name", ["GENESIS_MAX_TOKENS", "GENESIS_CLAUDE_CLI_TIMEOUT"])
@pytest.mark.parametrize("value", ["", "abc", "0"])
def test_bad_number_does_not_kill_genesis(name, value):
    code = ("from genesis_agent import brain, claude_cli; "
            "print(brain.MAX_OUTPUT_TOKENS, claude_cli.TIMEOUT)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT,
                         env={**os.environ, name: value}, timeout=60, check=False)
    assert out.returncode == 0 and out.stdout.split() == ["4096", "600"], out.stderr
