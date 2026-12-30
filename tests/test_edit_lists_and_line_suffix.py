"""Още формати, при които ходът се губеше (проба 2026-12-30): MultiEdit, `=======`
вместо нашия разделител, `a.py:10-20` и токените на DeepSeek, Kimi и gpt-oss."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
from genesis_agent import hooks, plan_mode
from genesis_agent.claim_check import RefusedEdits

LINES = [f"x{i} = {i}" for i in range(1, 31)]


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.py").write_bytes(("\n".join(LINES) + "\n").encode())
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    return root


def _call(name: str, **args) -> str:
    return "<tool_call>" + json.dumps({"name": name, "arguments": args}) + "</tool_call>"


def _edits(*pairs) -> list[dict]:
    return [{"old_string": a, "new_string": b} for a, b in pairs]


@pytest.mark.parametrize("name", ["MultiEdit", "multi_edit", "EDIT_FILE"])
@pytest.mark.parametrize("as_text", [False, True])
def test_a_list_of_edits_is_applied(ws, name, as_text):
    edits = _edits(("x1 = 1\n", "a = 1\n"), ("x2 = 2\n", "b = 2\n"))
    out = gs.parse_and_execute_tools(_call(name, file_path="a.py", edits=json.dumps(edits) if as_text else edits))
    assert (ws / "a.py").read_text().startswith("a = 1\nb = 2\nx3"), out


def test_the_first_refusal_stops_and_comes_first(ws):
    out = gs.dispatch_tool_call("EDIT_FILE", {"path": "a.py", "edits": _edits(
        ("x1 = 1\n", "a = 1\n"), ("няма го", "b"), ("x3 = 3\n", "c = 3\n"))})
    text = (ws / "a.py").read_text()
    assert text.startswith("a = 1\nx2 = 2\nx3 = 3\n")
    assert "❌" in out.splitlines()[0] and "СА записани" in out and "не са опитани" in out
    refused = RefusedEdits()
    refused.observe(out)
    assert refused.due("Готово, всичко е сменено.")


def test_an_incomplete_list_changes_nothing(ws):
    before = (ws / "a.py").read_bytes()
    out = gs.dispatch_tool_call("EDIT_FILE", {"path": "a.py", "edits": [
        {"old_string": "x1 = 1\n", "new_string": "a = 1\n"}, {"old_string": "x2 = 2"}]})
    assert "Липсва" in out and (ws / "a.py").read_bytes() == before


def test_plan_mode_refuses_the_list(ws):
    before, was = (ws / "a.py").read_bytes(), plan_mode.active()
    plan_mode.set_active(True)
    try:
        gs.dispatch_tool_call("EDIT_FILE", {"path": "a.py", "edits": _edits(("x1 = 1\n", "a\n"))})
    finally:
        plan_mode.set_active(was)
    assert (ws / "a.py").read_bytes() == before


def test_a_ruler_separates_old_from_new(ws):
    gs.parse_and_execute_tools("[EDIT_FILE: a.py]\nx1 = 1\n=======\na = 1\n[END_EDIT]")
    assert (ws / "a.py").read_text().startswith("a = 1\nx2 = 2\n")


@pytest.mark.parametrize("path, body", [
    ("README.md", "Заглавие\n=======\nтекст\n"),                      # подчертано заглавие
    ("a.py", "x1 = 1\n=======\na\n=======\nb\n"),                     # кой от двата?
    ("a.py", "<<<<<<< HEAD\nx1 = 1\n=======\na = 1\n>>>>>>> dev\n"),  # git конфликт
    ("a.py", "=======\na = 1\n")])
def test_an_unclear_ruler_is_refused(ws, path, body):
    (ws / "README.md").write_bytes("Заглавие\n=======\nтекст\n".encode())
    before = (ws / path).read_bytes()
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: {path}]\n{body}[END_EDIT]")
    assert "Липсва разделителят" in out[0] and (ws / path).read_bytes() == before


@pytest.mark.parametrize("suffix", [":10-12", "#L10-L12", ":L10-12", ", 10, 3"])
def test_the_lines_after_the_path(ws, suffix):
    for text in (f"[READ_FILE: a.py{suffix}]", _call("READ_FILE", path=f"a.py{suffix}")):
        out = gs.parse_and_execute_tools(text)[0]
        assert "x10 = 10" in out and "x12 = 12" in out and "x13 = 13" not in out and "x9 = 9" not in out


def test_a_real_file_with_such_a_name_wins(ws):
    (ws / "a.py, 10").write_text("истинският", encoding="utf-8")
    assert "истинският" in gs.parse_and_execute_tools("[READ_FILE: a.py, 10]")[0]


def test_a_missing_file_is_still_missing(ws):
    assert "не съществува" in gs.parse_and_execute_tools("[READ_FILE: b.py:10-12]")[0]


@pytest.mark.parametrize("text", ["[READ_FILE: a.py:10-12]", "[READ_FILE: a.py | 10 | 3]",
                                  _call("READ_FILE", path="a.py:10-12")])
def test_the_hook_sees_the_path_alone(ws, monkeypatch, text):
    seen = []
    monkeypatch.setattr(hooks, "pre_tool", lambda n, a: seen.append(a["path"]) and None)
    gs.parse_and_execute_tools(text)
    assert seen == ["a.py"]


ARGS = '{"path": "a.py", "limit": 1}'


@pytest.mark.parametrize("text", [
    "<｜tool▁calls▁begin｜><｜tool▁call▁begin｜>function<｜tool▁sep｜>READ_FILE\n```json\n" + ARGS
    + "\n```<｜tool▁call▁end｜><｜tool▁calls▁end｜>",
    f"Гледам.\n<｜tool▁call▁begin｜>READ_FILE<｜tool▁sep｜>{ARGS}<｜tool▁call▁end｜>",
    f"<|tool_call_begin|>functions.READ_FILE:0<|tool_call_argument_begin|>{ARGS}<|tool_call_end|>",
    f"<|channel|>commentary to=functions.READ_FILE <|constrain|>json<|message|>{ARGS}<|call|>"])
def test_token_formats_run(ws, text):
    out = gs.parse_and_execute_tools(text)
    assert len(out) == 1 and "x1 = 1" in out[0] and "x2 = 2" not in out[0]


def test_token_examples_and_cut_calls_do_not_run(ws):
    call = "<｜tool▁call▁begin｜>WRITE_FILE<｜tool▁sep｜>" + '{"path": "b.py", "content": "x"}'
    for text in (f"Пример:\n```\n{call}\n```\nТова е.", f"[WRITE_FILE: c.md]\n{call}\n[END_WRITE]", call[:-4]):
        gs.parse_and_execute_tools(text)
        assert not (ws / "b.py").exists()


def test_tool_named_xml_gets_the_syntax(ws):
    text = "<READ_FILE><path>a.py</path></READ_FILE>"
    assert gs.parse_and_execute_tools(text) == [] and gs.looks_like_attempted_tool_tag(text)


@pytest.mark.parametrize("bad_edits", [[], "not json", {}, [None]])
def test_invalid_list_does_not_fall_back_to_top_level_edit(ws, bad_edits):
    before = (ws / "a.py").read_bytes()
    out = gs.dispatch_tool_call("EDIT_FILE", {
        "path": "a.py", "old": "x1 = 1\n", "new": "a = 1\n", "edits": bad_edits,
    })
    assert (ws / "a.py").read_bytes() == before, out
    assert "❌" in out and "edits" in out


def test_a_missing_anchor_must_not_inherit_top_level_anchor(ws):
    before = (ws / "a.py").read_bytes()
    out = gs.dispatch_tool_call("EDIT_FILE", {"path": "a.py",
        "old": "x2 = 2\n", "new": "b = 2\n", "edits": [
            {"old": "x1 = 1\n", "new": "a = 1\n"}, {"new": "other = 2\n"},
        ]})
    assert (ws / "a.py").read_bytes() == before, out
    assert "❌" in out


def test_non_string_edit_anchor_is_refused_before_any_edit(ws):
    before = (ws / "a.py").read_bytes()
    out = gs.dispatch_tool_call("EDIT_FILE", {"path": "a.py", "edits": [
        {"old": "x1 = 1\n", "new": "a = 1\n"}, {"old": 42, "new": "b = 2\n"},
    ]})
    assert (ws / "a.py").read_bytes() == before, out
    assert "❌" in out


def test_invalid_path_resolution_stops_list_without_throwing(ws, monkeypatch):
    resolve = gs._resolve_noted

    def bad_path(path, **kwargs):
        if path == "unresolvable.py":
            raise RuntimeError("unresolvable test path")
        return resolve(path, **kwargs)

    monkeypatch.setattr(gs, "_resolve_noted", bad_path)
    out = gs.dispatch_tool_call("EDIT_FILE", {"path": "a.py", "edits": [
        {"old": "x1 = 1\n", "new": "a = 1\n"},
        {"path": "unresolvable.py", "old": "x2 = 2\n", "new": "b = 2\n"},
        {"old": "x3 = 3\n", "new": "c = 3\n"},
    ]})
    assert "❌" in out.splitlines()[0] and "не са опитани" in out
    assert (ws / "a.py").read_text().startswith("a = 1\nx2 = 2\nx3 = 3\n")


def test_invalid_text_tool_list_cannot_execute_top_level_edit(ws):
    before = (ws / "a.py").read_bytes()
    result = gs.parse_and_execute_tools(_call("MultiEdit", path="a.py",
        old="x1 = 1\n", new="a = 1\n", edits=[]))
    assert (ws / "a.py").read_bytes() == before and "❌" in result[0]


def test_item_path_alias_overrides_shared_path_and_empty_replacement_is_valid(ws):
    (ws / "b.py").write_text("y = 1\n", encoding="utf-8")
    out = gs.dispatch_tool_call("EDIT_FILE", {"path": "a.py", "edits": [
        {"file_path": "b.py", "old": "y = 1\n", "new": ""},
        {"old": "x1 = 1\n", "new": "a = 1\n"},
    ]})
    assert (ws / "b.py").read_text() == "" and (ws / "a.py").read_text().startswith("a = 1\n"), out


def test_nested_edit_list_is_refused_before_any_edit(ws):
    before = (ws / "a.py").read_bytes()
    out = gs.dispatch_tool_call("EDIT_FILE", {"path": "a.py", "edits": [
        {"old": "x1 = 1\n", "new": "a = 1\n"},
        {"old": "x2 = 2\n", "new": "b = 2\n", "edits": []},
    ]})
    assert (ws / "a.py").read_bytes() == before and "❌" in out
