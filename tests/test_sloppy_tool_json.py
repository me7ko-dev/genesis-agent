"""Почти верният JSON на малките модели (2026-12-26, e2e с фалшив Ollama):
всяка от тези форми губеше ход или свършваше без нищо да е направено."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
from genesis_agent.tool_schemas import load_tool_arguments


@pytest.fixture
def ran(monkeypatch, tmp_path):
    calls: list = []
    monkeypatch.setattr(gs, "_WORKSPACE", tmp_path)
    monkeypatch.setattr(gs, "_dispatch", lambda n, a: calls.append((n, a)) or f"[{n}] ok")
    return calls


def _wrap(body: str) -> str:
    return f"<tool_call>\n{body}\n</tool_call>"


WRITE = ("WRITE_FILE", {"path": "c.txt", "content": "ред1\n\tред2\n"})


@pytest.mark.parametrize("body, calls", [
    ('{"name": "WRITE_FILE", "arguments": {"path": "c.txt", "content": "ред1\n\tред2\n"}}', [WRITE]),
    (r'{"name": "WRITE_FILE", "arguments": {"path": "c.txt", "content": "ред1\n\tред2\n"}', [WRITE]),
    ("{'name': 'READ_FILE', 'arguments': {'path': 'a.txt', 'offset': None}}",
     [("READ_FILE", {"path": "a.txt", "offset": None})]),
    ('[{"name": "READ_FILE", "arguments": {"path": "a"}}, {"name": "READ_FILE", "arguments": {"path": "b"}}]',
     [("READ_FILE", {"path": "a"}), ("READ_FILE", {"path": "b"})]),
    (json.dumps({"name": "READ_FILE", "arguments": json.dumps({"path": "a"})}), [("READ_FILE", {"path": "a"})]),
])
def test_almost_valid_calls_run(body, calls, ran):
    gs.parse_and_execute_tools(_wrap(body))
    assert ran == calls


@pytest.mark.parametrize("body", [
    '{"name": "WRITE_FILE", "arguments": {"path": "c.txt", "content": "отряз',
    "{'name': __import__('os').getcwd(), 'arguments': {}}",
    '[{"name": "READ_FILE", "arguments": {"path": "a"}}, {"name": "teleport", "arguments": {}}]',
])
def test_cut_or_foreign_calls_still_do_not_run(body, ran):
    assert gs.parse_and_execute_tools(_wrap(body)) == [] and ran == []
    assert gs.looks_like_attempted_tool_tag(_wrap(body))


def test_native_arguments_with_a_raw_newline():
    assert load_tool_arguments('{"path": "a", "content": "x\ny"}') == {"path": "a", "content": "x\ny"}


def test_a_raw_newline_in_a_path_is_still_not_a_path():
    """`C:\\new` → нов ред в пътя се поправя, не се приема (виж _literal_path_escapes)."""
    assert load_tool_arguments(r'{"path": "C:\new\a.txt"}') == {"path": r"C:\new\a.txt"}


FENCED = '```json\n{"name": "LIST_DIR", "arguments": {"path": "."}}\n```'


def test_prose_and_a_final_fenced_call_gets_a_hint(ran):
    text = "Ще видя файловете:\n" + FENCED
    assert gs.parse_and_execute_tools(text) == [] and ran == []     # в ``` не се изпълнява
    assert gs.looks_like_attempted_tool_tag(text)


@pytest.mark.parametrize("text", [FENCED + "\nТова е примерът.", 'Конфигът:\n```json\n{"name": "x"}\n```'])
def test_other_fenced_json_is_an_answer(text):
    assert not gs.looks_like_attempted_tool_tag(text)
