"""Обвивки и чужди формати около извикванията (проба 2026-12-30): файл с кавички
в името, ``` в началото на .py, `$ ls` с rc=127, SEARCH/REPLACE без резултат."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
from genesis_agent import plan_mode, sandbox
from genesis_agent.tool_schemas import (
    clean_command,
    clean_path,
    search_replace_blocks,
    unfenced_content,
)

SR = "<<<<<<< SEARCH\nдве\n=======\nтри\n>>>>>>> REPLACE"


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("едно\nдве\n", encoding="utf-8")
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    return root


def _call(name: str, **args) -> str:
    return "<tool_call>" + json.dumps({"name": name, "arguments": args}) + "</tool_call>"


@pytest.mark.parametrize("path", ['"b.py"', "'b.py'", "`b.py`", "path=b.py", 'path="b.py"'])
def test_the_wrapping_is_not_part_of_the_file_name(ws, path):
    gs.parse_and_execute_tools(f"[WRITE_FILE: {path}]\nx = 1\n[END_WRITE]")
    assert (ws / "b.py").read_text() == "x = 1\n" and len(list(ws.iterdir())) == 2


@pytest.mark.parametrize("text", [
    "[WRITE_FILE: b.py]\n```python\nx = 1\n```\n[END_WRITE]",
    _call("WRITE_FILE", path="b.py", content="```python\nx = 1\n```"),
    "[WRITE_FILE: b.py]\nx = 1\n[/WRITE_FILE]",
])
def test_the_file_holds_the_code_only(ws, text):
    gs.parse_and_execute_tools(text)
    assert (ws / "b.py").read_text() == "x = 1\n"


@pytest.mark.parametrize("path, content", [
    ("README.md", "```sh\nls\n```\n"), ("a.py", '"""\n```\nпример\n```\n"""\n'),
    ("a.py", "```py\na\n```\nтекст\n```py\nb\n```"), ("a.py", "x = 1\n")])
def test_a_fence_that_is_content_stays(path, content):
    assert unfenced_content(path, content) == content


@pytest.mark.parametrize("text", [
    f"[EDIT_FILE: a.txt]\n{SR}\n[END_EDIT]", f"[EDIT_FILE: a.txt]\n```\n{SR}\n```\n[END_EDIT]",
    _call("EDIT_FILE", path="a.txt", diff=SR)])
def test_search_replace_is_an_edit(ws, text):
    out = gs.parse_and_execute_tools(text)
    assert (ws / "a.txt").read_text(encoding="utf-8") == "едно\nтри\n", out


def test_every_block_is_its_own_edit(ws):
    two = SR + "\n" + SR.replace("две", "едно").replace("три", "нула")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: a.txt]\n{two}\n[END_EDIT]")
    assert len(out) == 2 and (ws / "a.txt").read_text(encoding="utf-8") == "нула\nтри\n"


@pytest.mark.parametrize("text", ["обяснение\n" + SR, SR.replace("две", "две\n=======\noще"),
                                  SR.replace(">>>>>>> REPLACE", ""), "две\n=======\nтри"])
def test_anything_else_is_not_a_block(text):
    assert search_replace_blocks(text) == []


def test_a_block_can_delete_and_keeps_empty_lines():
    assert search_replace_blocks("<<<<<<< SEARCH\nа\n\n=======\n>>>>>>> REPLACE") == [("а\n\n", "")]


@pytest.mark.parametrize("raw, clean", [
    ('"echo hi"', "echo hi"), ("`echo hi`", "echo hi"), ("$ echo hi", "echo hi"),
    # верни команди — не се пипат
    ('"C:\\Program Files\\x.exe"', None), ('"./my app.sh"', None), ('"a b" "c d"', None),
    ("echo $HOME", None), ("$HOME/x.sh", None), ("echo 'a b'", None), ("ls", None),
])
def test_the_command_without_its_wrapping(raw, clean):
    assert clean_command(raw) == (clean or raw)


@pytest.mark.parametrize("path", ["a.txt", "app/[id]/page.tsx", "it's.txt", '"', "a=b.txt", "path=", ""])
def test_an_ordinary_path_is_untouched(path):
    assert clean_path(path) == path


def test_the_gates_see_the_command_that_runs(ws, monkeypatch):
    seen = []
    monkeypatch.setattr(sandbox, "run_shell", lambda c, **k: seen.append(c) or sandbox.ShellResult(
        command=c, returncode=0, stdout="", stderr=""))
    before = gs._before_tool
    monkeypatch.setattr(gs, "_before_tool", lambda n, a: seen.append(a["command"]) or before(n, a))
    gs.parse_and_execute_tools('[RUN_CMD: "rm -rf build"]')
    gs.parse_and_execute_tools(_call("RUN_CMD", command="$ rm -rf build"))
    assert set(seen) == {"rm -rf build"} and len(seen) >= 4


def test_plan_mode_still_refuses(ws):
    was = plan_mode.active()
    plan_mode.set_active(True)
    try:
        for text in (f"[EDIT_FILE: a.txt]\n{SR}\n[END_EDIT]", _call("EDIT_FILE", path="a.txt", diff=SR)):
            gs.parse_and_execute_tools(text)
    finally:
        plan_mode.set_active(was)
    assert (ws / "a.txt").read_text(encoding="utf-8") == "едно\nдве\n"


@pytest.mark.parametrize("text", [
    '[TOOL_CALLS][{"name": "READ_FILE", "arguments": {"path": "a.txt"}}]',
    '<|python_tag|>{"name": "READ_FILE", "parameters": {"path": "a.txt"}}',
    '{"tool": "READ_FILE", "args": {"path": "a.txt"}}'])
def test_other_native_formats_run(ws, text):
    out = gs.parse_and_execute_tools(text)
    assert len(out) == 1 and "едно" in out[0]


@pytest.mark.parametrize("text", [f"a.txt\n```\n{SR}\n```", "*** Begin Patch\n*** Update File: a.txt\n*** End Patch",
                                  "Action: READ_FILE\nAction Input: {}", 'RUN_CMD("ls")', "Ще видя.\nRUN_CMD: ls"])
def test_a_foreign_format_gets_the_right_one(ws, text):
    assert gs.parse_and_execute_tools(text) == [] and gs.looks_like_attempted_tool_tag(text)
    assert "[EDIT_FILE: път]" in gs.malformed_tag_note(text)


@pytest.mark.parametrize("text", ["READ_FILE: чете файл\nRUN_CMD: пуска команда\nТова е всичко.",
                                  "- RUN_CMD: пуска команда", "Ползвах RUN_CMD (два пъти)."])
def test_an_answer_about_the_tools_is_an_answer(text):
    assert not gs.looks_like_attempted_tool_tag(text)
