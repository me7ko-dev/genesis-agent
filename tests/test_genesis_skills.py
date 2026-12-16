"""genesis_skills.py — the bridge between the terminal agent's tool tags and
the sandboxed implementations. Untested until now despite being the module
every LLM-generated action actually flows through: a bug here either corrupts
a file silently or raises where the docstrings promise it never will.

Three properties matter most, and are what these tests are built around:
  1. WRITE_FILE/EDIT_FILE outside the workspace go through the same
     SAFE/CONFIRM/BLOCKED gate as shell commands — not a free pass just
     because the tool "only" touches a file.
  2. dispatch_tool_call() never raises — an unknown tool or a broken argument
     comes back as a `[TOOL] message` string the model can react to, per its
     own docstring.
  3. parse_and_execute_readonly_tools() really is read-only: a RUN_CMD tag
     embedded in autonomous-mode text must not execute.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

import genesis_skills as gs


@pytest.fixture(autouse=True)
def _workspace(tmp_path, monkeypatch):
    """Every test gets its own throwaway workspace instead of the real
    project root `set_workspace` defaults to at import time."""
    gs.set_workspace(tmp_path)
    monkeypatch.setattr("genesis_agent.sandbox._POLICY", gs.sandbox.SandboxPolicy())
    yield tmp_path
    gs.set_workspace(gs._PROJECT_ROOT)


# ── _resolve ──────────────────────────────────────────────────────────────

def test_resolve_relative_path_is_relative_to_workspace(_workspace) -> None:
    assert gs._resolve("sub/file.txt") == _workspace / "sub/file.txt"


def test_resolve_absolute_path_passes_through(_workspace, tmp_path_factory) -> None:
    other = tmp_path_factory.mktemp("elsewhere") / "f.txt"
    assert gs._resolve(str(other)) == other


# ── _tool_read_file ──────────────────────────────────────────────────────

def test_read_file_returns_contents(_workspace) -> None:
    (_workspace / "note.txt").write_text("hello genesis", encoding="utf-8")
    out = gs._tool_read_file("note.txt")
    assert "hello genesis" in out


def test_read_file_missing_is_a_message_not_an_exception(_workspace) -> None:
    out = gs._tool_read_file("nope.txt")
    assert "не съществува" in out


def test_read_file_truncates_past_8000_chars(_workspace) -> None:
    (_workspace / "big.txt").write_text("x" * 9000, encoding="utf-8")
    out = gs._tool_read_file("big.txt")
    assert "отрязано" in out
    assert "x" * 9000 not in out
    assert "x" * 8000 in out


def test_read_file_offset_limit_returns_a_line_range(_workspace) -> None:
    (_workspace / "lines.txt").write_text(
        "\n".join(f"line{n}" for n in range(1, 21)), encoding="utf-8")
    out = gs._tool_read_file("lines.txt", offset=5, limit=3)
    assert "line5" in out and "line6" in out and "line7" in out
    assert "line4" not in out and "line8" not in out


def test_read_file_offset_limit_via_pipe_delimited_tag(_workspace) -> None:
    """Text-tag path: [READ_FILE: path | offset | limit], same convention as
    BROWSER_TYPE/TASK_UPDATE's pipe-delimited multi-arg tags."""
    (_workspace / "lines.txt").write_text(
        "\n".join(f"line{n}" for n in range(1, 21)), encoding="utf-8")
    out = gs._tool_read_file("lines.txt | 5 | 3")
    assert "line5" in out and "line7" in out
    assert "line4" not in out and "line8" not in out


def test_read_file_offset_limit_numbers_lines_like_cat_dash_n(_workspace) -> None:
    (_workspace / "lines.txt").write_text(
        "\n".join(f"line{n}" for n in range(1, 21)), encoding="utf-8")
    out = gs._tool_read_file("lines.txt", offset=5, limit=3)
    assert "5\tline5" in out
    assert "6\tline6" in out


def test_read_file_plain_path_unaffected_by_offset_limit_support(_workspace) -> None:
    (_workspace / "note.txt").write_text("hello genesis", encoding="utf-8")
    out = gs._tool_read_file("note.txt")
    assert "hello genesis" in out
    assert "редове" not in out  # no range header when offset/limit weren't asked for


# ── _tool_glob ────────────────────────────────────────────────────────────

def test_glob_finds_files_by_name_pattern(_workspace) -> None:
    (_workspace / "a.py").write_text("x", encoding="utf-8")
    (_workspace / "sub").mkdir()
    (_workspace / "sub" / "b.py").write_text("x", encoding="utf-8")
    (_workspace / "c.txt").write_text("x", encoding="utf-8")
    out = gs._tool_glob("**/*.py")
    assert "a.py" in out
    assert str(Path("sub") / "b.py") in out
    assert "c.txt" not in out


def test_glob_no_matches_says_so(_workspace) -> None:
    out = gs._tool_glob("*.nonexistent")
    assert "Няма файлове" in out


def test_glob_native_dispatch(_workspace) -> None:
    (_workspace / "a.py").write_text("x", encoding="utf-8")
    out = gs.dispatch_tool_call("GLOB", {"pattern": "*.py"})
    assert "a.py" in out


# ── _tool_write_file ─────────────────────────────────────────────────────

def test_write_file_creates_file_inside_workspace(_workspace) -> None:
    out = gs._tool_write_file("notes/todo.txt", "buy milk")
    assert "✓" in out
    assert (_workspace / "notes/todo.txt").read_text(encoding="utf-8") == "buy milk"


def test_write_file_outside_workspace_is_denied_non_interactively(_workspace, tmp_path_factory) -> None:
    """No tty in a pytest run → sandbox mode resolves to 'deny' for CONFIRM.
    The write must not happen at all, not just warn after the fact."""
    outside = tmp_path_factory.mktemp("outside") / "evil.txt"
    out = gs._tool_write_file(str(outside), "should not land")
    assert not outside.exists()
    assert "SANDBOX DENIED" in out or "[WRITE_FILE]" in out


def test_write_file_without_a_file_name_says_so(_workspace) -> None:
    """bench faktura-excel 2026-09-29: празен path → write_text върху папката →
    „Permission denied“, и моделът питаше дали папката е защитена."""
    for arg in ("", str(_workspace)):
        out = gs._tool_write_file(arg, "x = 1\n")
        assert "Няма име на файл" in out and "Permission" not in out


def test_dispatch_repairs_regex_escapes_in_raw_arguments(_workspace) -> None:
    """Моделът праща `\\d` в JSON низ (невалиден escape): пътят и кодът
    трябва да стигнат, а `\\n` да си остане нов ред."""
    raw = r'{"path": "rx.txt", "content": "D = r\"\d{2}\s*\"\nE = 1\n"}'
    out = gs.dispatch_tool_call("WRITE_FILE", raw)
    assert "✓" in out, out
    assert (_workspace / "rx.txt").read_text(encoding="utf-8") == 'D = r"\\d{2}\\s*"\nE = 1\n'


def test_write_file_refuses_to_clobber_an_unread_existing_file(_workspace) -> None:
    f = _workspace / "important.py"
    f.write_text("original content that matters", encoding="utf-8")
    out = gs._tool_write_file("important.py", "whatever the model imagined")
    assert "❌" in out
    assert f.read_text(encoding="utf-8") == "original content that matters"


def test_write_file_allowed_on_existing_file_after_read(_workspace) -> None:
    f = _workspace / "important.py"
    f.write_text("original", encoding="utf-8")
    gs._tool_read_file("important.py")
    out = gs._tool_write_file("important.py", "replaced for real")
    assert "✓" in out
    assert f.read_text(encoding="utf-8") == "replaced for real"


def test_write_file_allowed_on_existing_file_after_successful_edit(_workspace) -> None:
    """A successful EDIT_FILE already proves the model saw real content (it
    got the anchor to match) — no need to also demand a separate READ_FILE."""
    f = _workspace / "app.py"
    f.write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    gs._tool_edit_file("app.py", "return 'hi'", "return 'hello'")
    out = gs._tool_write_file("app.py", "def greet():\n    return 'bye'\n")
    assert "✓" in out


def test_write_file_gate_resets_on_new_workspace(_workspace, tmp_path_factory) -> None:
    """Knowing a file's content in one workspace must not carry over and
    silently authorize clobbering a same-named file in a different one."""
    f = _workspace / "important.py"
    f.write_text("original", encoding="utf-8")
    gs._tool_read_file("important.py")

    other = tmp_path_factory.mktemp("other-workspace")
    (other / "important.py").write_text("unrelated content", encoding="utf-8")
    gs.set_workspace(other)
    out = gs._tool_write_file("important.py", "clobbered?")
    assert "❌" in out
    assert (other / "important.py").read_text(encoding="utf-8") == "unrelated content"


def test_write_file_new_file_does_not_need_a_prior_read(_workspace) -> None:
    out = gs._tool_write_file("brand_new.py", "print('hi')")
    assert "✓" in out


# ── _tool_edit_file ──────────────────────────────────────────────────────

def test_edit_file_replaces_the_anchor(_workspace) -> None:
    f = _workspace / "app.py"
    f.write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
    out = gs._tool_edit_file("app.py", "return 'hi'", "return 'hello'")
    assert "❌" not in out
    assert "return 'hello'" in f.read_text(encoding="utf-8")


def test_edit_file_appends_check_only_ruff_note_for_python(_workspace, monkeypatch) -> None:
    f = _workspace / "app.py"
    f.write_text("def greet():\n    return 'hi'\n", encoding="utf-8")

    def fake_lint_note(code):
        return "\nRuff (само отчет...): L1: F821 undefined name 'x'"

    monkeypatch.setattr("genesis_agent.code_validate.lint_note", fake_lint_note)
    out = gs._tool_edit_file("app.py", "return 'hi'", "return 'hello'")
    assert "F821" in out


def test_edit_file_skips_ruff_note_for_non_python_files(_workspace, monkeypatch) -> None:
    f = _workspace / "notes.txt"
    f.write_text("hello world", encoding="utf-8")

    def _boom(code):
        raise AssertionError("lint_note must not run for non-.py files")

    monkeypatch.setattr("genesis_agent.code_validate.lint_note", _boom)
    out = gs._tool_edit_file("notes.txt", "hello", "goodbye")
    assert "❌" not in out


def test_edit_file_missing_anchor_leaves_file_untouched(_workspace) -> None:
    f = _workspace / "app.py"
    original = "def greet():\n    return 'hi'\n"
    f.write_text(original, encoding="utf-8")
    out = gs._tool_edit_file("app.py", "this text is not in the file", "replacement")
    assert "❌" in out
    assert f.read_text(encoding="utf-8") == original


# ── dispatch_tool_call ───────────────────────────────────────────────────

def test_dispatch_accepts_dict_arguments(_workspace) -> None:
    (_workspace / "a.txt").write_text("dict-args", encoding="utf-8")
    out = gs.dispatch_tool_call("READ_FILE", {"path": "a.txt"})
    assert "dict-args" in out


def test_dispatch_accepts_raw_json_string_arguments(_workspace) -> None:
    (_workspace / "a.txt").write_text("json-args", encoding="utf-8")
    out = gs.dispatch_tool_call("READ_FILE", '{"path": "a.txt"}')
    assert "json-args" in out


def test_dispatch_invalid_json_string_does_not_raise(_workspace) -> None:
    out = gs.dispatch_tool_call("READ_FILE", "{not json")
    assert "Невалидни аргументи" in out


def test_dispatch_names_arguments_cut_mid_write_as_cut(_workspace) -> None:
    """Ревю 2026-10-11: WRITE_FILE, отрязан на тавана при всеки модел, стига
    до цикъла — моделът трябва да разбере, че файлът е твърде голям за един
    запис, а не че е сбъркал JSON-а."""
    import json
    cut = json.dumps({"path": "big.py", "content": "x = 1\n" * 50})[:120]
    out = gs.dispatch_tool_call("WRITE_FILE", cut)
    assert "Невалидни аргументи" in out and "отрязан" in out
    assert not (_workspace / "big.py").exists()
    assert "отрязан" not in gs.dispatch_tool_call("READ_FILE", "{not json}")


def test_dispatch_unknown_tool_name_does_not_raise(_workspace) -> None:
    out = gs.dispatch_tool_call("NOT_A_REAL_TOOL", {})
    assert "Непознат tool" in out


def test_dispatch_never_raises_even_when_the_impl_blows_up(_workspace, monkeypatch) -> None:
    """Docstring promise: 'Никога не хвърля — грешка връща като низ.'"""
    def _boom(_path):
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(gs, "_tool_read_file", _boom)
    out = gs.dispatch_tool_call("READ_FILE", {"path": "a.txt"})
    assert "Грешка при изпълнение" in out


# ── tag parsing: parse_and_execute_tools ────────────────────────────────

@pytest.mark.parametrize("parse", [gs.parse_and_execute_tools, gs.parse_and_execute_readonly_tools])
def test_mixed_case_list_dir_dispatches_like_uppercase(_workspace, parse) -> None:
    (_workspace / "MixedCase.txt").touch()
    results = parse("[List_DIR: .]")
    assert results == parse("[LIST_DIR: .]")
    assert len(results) == 1
    assert "MixedCase.txt" in results[0]


def test_mixed_case_file_blocks_preserve_path_and_body(_workspace) -> None:
    results = gs.parse_and_execute_tools(
        '[write_file: Foo.py]\nVALUE = "CamelCase"\n[eNd_WrItE]\n'
        '[Edit_File: Foo.py]\nVALUE = "CamelCase"\n'
        f'{gs._EDIT_SEPARATOR}\nVALUE = "NewValue"\n[end_edit_file]')
    assert len(results) == 2
    assert [path.name for path in _workspace.glob("*.py")] == ["Foo.py"]
    assert (_workspace / "Foo.py").read_text(encoding="utf-8") == 'VALUE = "NewValue"\n'


def test_mixed_case_attempted_tag_without_required_argument() -> None:
    assert gs.looks_like_attempted_tool_tag("[List_DIR]")
    assert gs.parse_and_execute_tools("[List_DIR]") == []


@pytest.mark.parametrize("text", ["[Note: example]", "[agent](docs.md)", "data[start:end]"])
def test_ordinary_brackets_are_not_tool_attempts(text) -> None:
    assert not gs.looks_like_attempted_tool_tag(text)
    assert gs.parse_and_execute_tools(text) == []


@pytest.mark.parametrize("command", ["[run_cmd: before]", "[run_cmd: before[EnD_CmD]"])
def test_write_file_preserves_literal_command_closers(_workspace, monkeypatch, command) -> None:
    calls = []

    def run(arg):
        calls.append(arg)
        return "ok"

    monkeypatch.setitem(gs._SIMPLE_DISPATCH, "RUN_CMD", run)
    body = 'literal "[end_cmd]" and "[End_CmD]"\n[run_cmd: example[END_CMD]\n'
    block = "[Write_File: out.txt]\n" + body + "[End_Write]"
    results = gs.parse_and_execute_tools(command + "\n" + block)
    assert len(results) == 2
    assert calls == ["before"]
    assert (_workspace / "out.txt").read_text(encoding="utf-8") == body


def test_unclosed_command_does_not_take_a_closer_from_a_file_block(_workspace, monkeypatch) -> None:
    calls = []
    monkeypatch.setitem(gs._SIMPLE_DISPATCH, "RUN_CMD", calls.append)
    results = gs.parse_and_execute_tools(
        "[run_cmd: incomplete\n[write_file: out.txt]\n[end_cmd]\n[end_write]")
    assert len(results) == 1
    assert calls == []
    assert (_workspace / "out.txt").read_text(encoding="utf-8") == "[end_cmd]\n"


@pytest.mark.parametrize(
    "text",
    ["`[Run_Cmd: example]`", "```text\n# [run_cmd: example]\n```", "`[Run_Cmd: example[End_Cmd]`"],
)
def test_mixed_case_commands_in_backticks_do_not_dispatch(monkeypatch, text) -> None:
    calls = []
    monkeypatch.setitem(gs._SIMPLE_DISPATCH, "RUN_CMD", calls.append)
    assert gs.parse_and_execute_tools(text) == []
    assert calls == []


def test_write_file_tag_round_trips_through_tag_parsing(_workspace) -> None:
    text = "[WRITE_FILE: out.txt]hello from a tag[END_WRITE]"
    results = gs.parse_and_execute_tools(text)
    assert len(results) == 1
    assert (_workspace / "out.txt").read_text(encoding="utf-8") == "hello from a tag"


def test_write_file_long_closer_from_sonnet(_workspace) -> None:
    """Sonnet 5.5 затваря с `[END_WRITE_FILE]` (bench 2026-10-28) — пак запис."""
    gs.parse_and_execute_tools("[WRITE_FILE: a.py]\nx = 1\n[END_WRITE_FILE]\n"
                               "[WRITE_FILE: b.txt]\nok\n[END_WRITE_FILE]")
    assert (_workspace / "a.py").read_text(encoding="utf-8").strip() == "x = 1"
    assert (_workspace / "b.txt").read_text(encoding="utf-8").strip() == "ok"


def test_tool_tags_inside_a_write_file_body_are_not_separately_executed(_workspace) -> None:
    """A WRITE_FILE body that happens to *contain* another tag (e.g. the model
    is writing documentation about the tool syntax) must not also fire that
    tag as a second tool call — only the outer WRITE_FILE should run."""
    text = "[WRITE_FILE: doc.txt]Example: [READ_FILE: secrets.txt][END_WRITE]"
    results = gs.parse_and_execute_tools(text)
    assert len(results) == 1
    assert "[READ_FILE: secrets.txt]" in (_workspace / "doc.txt").read_text(encoding="utf-8")


def test_bare_use_skill_tag_without_the_closing_marker_still_runs(_workspace, monkeypatch) -> None:
    """`[END_USE_SKILL]` closes an OPTIONAL driver block — skill_loader.use_skill
    documents an empty driver as "load the skill and run its self-test", so
    `[USE_SKILL: name]` alone is the valid minimal form and the one a model
    writes most often. It used to match nothing at all: the closed-block regex
    needs the terminator and the single-line regex doesn't know USE_SKILL, so
    the reply *looked* like a tool call and executed zero tools — the caller
    then burned its rounds re-prompting for syntax instead of running anything."""
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(gs, "_tool_use_skill",
                        lambda name, driver="": seen.append((name, driver)) or "ran")
    results = gs.parse_and_execute_tools("[USE_SKILL: reverse_a_string]")
    assert len(results) == 1
    assert seen == [("reverse_a_string", "")]


def test_the_syntax_hint_is_dropped_when_no_skill_was_found(_workspace, monkeypatch) -> None:
    """If no such skill exists, how to write a driver block is beside the
    point — the hint is pure noise in a context this branch pays to keep small."""
    monkeypatch.setattr(gs, "_tool_use_skill",
                        lambda name, driver="": "[USE_SKILL: x] Няма достатъчно близко умение.")
    out = gs.parse_and_execute_tools("[USE_SKILL: nothing_like_this]")[0]
    assert "END_USE_SKILL" not in out


def test_the_syntax_hint_is_added_when_the_skill_did_run(_workspace, monkeypatch) -> None:
    monkeypatch.setattr(gs, "_tool_use_skill",
                        lambda name, driver="": "[USE_SKILL: x] Достъпни: def f()\nOK")
    out = gs.parse_and_execute_tools("[USE_SKILL: x]")[0]
    assert "END_USE_SKILL" in out


def test_bare_use_skill_tag_consumes_only_itself_not_the_rest_of_the_reply(
    _workspace, monkeypatch
) -> None:
    """An unterminated USE_SKILL must not swallow the tags that follow it."""
    monkeypatch.setattr(gs, "_tool_use_skill", lambda name, driver="": "skill ran")
    (_workspace / "after.txt").write_text("still here", encoding="utf-8")
    results = gs.parse_and_execute_tools(
        "[USE_SKILL: some_skill]\nand then\n[READ_FILE: after.txt]"
    )
    assert len(results) == 2
    assert "skill ran" in results[0]
    assert "still here" in results[1]


def test_closed_use_skill_block_still_passes_its_driver_code(_workspace, monkeypatch) -> None:
    """The bare-tag fallback must not shadow the terminated form."""
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(gs, "_tool_use_skill",
                        lambda name, driver="": seen.append((name, driver)) or "ran")
    gs.parse_and_execute_tools("[USE_SKILL: s]\nprint(1)\n[END_USE_SKILL]")
    assert seen == [("s", "\nprint(1)\n")]


def test_use_skill_block_inside_a_write_file_body_is_not_executed(
    _workspace, monkeypatch
) -> None:
    """Same rule the single-line tags already followed, now for block tags:
    writing documentation that *shows* the USE_SKILL syntax must not also run
    the skill. The per-type loops used to apply the containment guard only to
    single-line tags, so a `[USE_SKILL: ...][END_USE_SKILL]` inside a
    `[WRITE_FILE: ...]` body really did execute."""
    monkeypatch.setattr(gs, "_tool_use_skill",
                        lambda name, driver="": pytest.fail("skill must not run"))
    text = ("[WRITE_FILE: doc.md]How to call one:\n"
            "[USE_SKILL: demo]\nprint('x')\n[END_USE_SKILL]\n[END_WRITE]")
    results = gs.parse_and_execute_tools(text)
    assert len(results) == 1
    assert "[USE_SKILL: demo]" in (_workspace / "doc.md").read_text(encoding="utf-8")


def test_bare_use_skill_tag_inside_a_write_file_body_is_not_executed(
    _workspace, monkeypatch
) -> None:
    monkeypatch.setattr(gs, "_tool_use_skill",
                        lambda name, driver="": pytest.fail("skill must not run"))
    results = gs.parse_and_execute_tools("[WRITE_FILE: d.md]eg: [USE_SKILL: demo][END_WRITE]")
    assert len(results) == 1


def test_edit_file_block_inside_a_write_file_body_is_not_executed(
    _workspace, monkeypatch
) -> None:
    monkeypatch.setattr(gs, "_tool_edit_file",
                        lambda *a, **kw: pytest.fail("edit must not run"))
    text = ("[WRITE_FILE: doc.md][EDIT_FILE: real.py]old"
            f"{gs._EDIT_SEPARATOR}new[END_EDIT][END_WRITE]")
    results = gs.parse_and_execute_tools(text)
    assert len(results) == 1


def test_outermost_block_wins_when_two_block_tags_overlap(_workspace, monkeypatch) -> None:
    """Containment is resolved across ALL block types at once, so which loop
    happened to run first no longer decides who wins."""
    monkeypatch.setattr(gs, "_tool_use_skill",
                        lambda name, driver="": pytest.fail("inner tag must stay text"))
    text = ("[USE_SKILL: outer]\n"
            "[WRITE_FILE: nested.txt]x[END_WRITE]\n"
            "[END_USE_SKILL]")
    calls: list[str] = []
    monkeypatch.setattr(gs, "_tool_use_skill", lambda name, driver="": calls.append(name) or "ok")
    results = gs.parse_and_execute_tools(text)
    assert calls == ["outer"]
    assert len(results) == 1
    assert not (_workspace / "nested.txt").exists()


def test_multiple_tags_execute_in_the_order_they_appear(_workspace) -> None:
    (_workspace / "first.txt").write_text("1st", encoding="utf-8")
    (_workspace / "second.txt").write_text("2nd", encoding="utf-8")
    text = "[READ_FILE: first.txt]\nsome text in between\n[READ_FILE: second.txt]"
    results = gs.parse_and_execute_tools(text)
    assert len(results) == 2
    assert "1st" in results[0]
    assert "2nd" in results[1]


# ── tag parsing: parse_and_execute_readonly_tools (autonomous-loop gate) ──

def test_readonly_parser_runs_read_file(_workspace) -> None:
    (_workspace / "r.txt").write_text("readable", encoding="utf-8")
    results = gs.parse_and_execute_readonly_tools("[READ_FILE: r.txt]")
    assert len(results) == 1
    assert "readable" in results[0]


def test_readonly_parser_ignores_run_cmd(_workspace, tmp_path) -> None:
    """The whole point of the readonly parser: an autonomous mission must not
    be able to smuggle a shell command through it."""
    marker = tmp_path / "should_not_exist.txt"
    text = f"[RUN_CMD: touch {marker}]"
    results = gs.parse_and_execute_readonly_tools(text)
    assert results == []
    assert not marker.exists()


def test_readonly_parser_ignores_write_file(_workspace) -> None:
    text = "[WRITE_FILE: sneaky.txt]should not be written[END_WRITE]"
    results = gs.parse_and_execute_readonly_tools(text)
    assert results == []
    assert not (_workspace / "sneaky.txt").exists()


class TestBothDispatchPathsFailAlike:
    """tool_schemas.py documents the two dispatch paths as differing only in
    how arguments arrive — "И двата пътя изпълняват СЪЩИЯ код... само форматът
    на извикването/резултата е различен". Their failure behaviour diverged
    badly (fixed 2026-08-12): dispatch_tool_call caught everything and
    returned an error string, while the text-tag path let the exception
    escape, destroying the results of tools that had ALREADY succeeded in the
    same reply. It matters which side broke: text tags are the path taken by
    models WITHOUT native function-calling, i.e. the weak/local fallback tier.
    """

    def test_a_failing_tool_does_not_lose_its_siblings(self, _workspace, monkeypatch) -> None:
        (_workspace / "note.txt").write_text("hello", encoding="utf-8")

        def _boom(_arg):
            raise RuntimeError("provider unreachable")
        monkeypatch.setitem(gs._SIMPLE_DISPATCH, "RESEARCH", _boom)

        results = gs.parse_and_execute_tools(
            "[READ_FILE: note.txt]\n[RESEARCH: anything]\n[LIST_DIR: .]"
        )
        assert len(results) == 3
        assert "hello" in results[0]
        assert "Грешка при изпълнение" in results[1]
        assert "LIST_DIR" in results[2]

    def test_the_failure_is_reported_like_the_native_path(self, _workspace, monkeypatch) -> None:
        def _boom(_arg):
            raise RuntimeError("provider unreachable")
        monkeypatch.setitem(gs._SIMPLE_DISPATCH, "RESEARCH", _boom)

        tag_result = gs.parse_and_execute_tools("[RESEARCH: anything]")[0]
        monkeypatch.setattr(gs, "_tool_research", _boom)
        native_result = gs.dispatch_tool_call("RESEARCH", {"question": "anything"})

        for out in (tag_result, native_result):
            assert out.startswith("[RESEARCH]")
            assert "provider unreachable" in out

    def test_readonly_path_is_guarded_too(self, _workspace, monkeypatch) -> None:
        (_workspace / "note.txt").write_text("hello", encoding="utf-8")

        def _boom(_arg):
            raise RuntimeError("provider unreachable")
        monkeypatch.setitem(gs._READONLY_DISPATCH, "RESEARCH", _boom)

        results = gs.parse_and_execute_readonly_tools(
            "[READ_FILE: note.txt]\n[RESEARCH: anything]"
        )
        assert len(results) == 2
        assert "hello" in results[0]
        assert "Грешка при изпълнение" in results[1]

    def test_a_write_that_explodes_is_reported_not_raised(self, _workspace, monkeypatch) -> None:
        def _boom(*_a):
            raise OSError("disk full")
        monkeypatch.setattr(gs, "_tool_write_file", _boom)
        results = gs.parse_and_execute_tools("[WRITE_FILE: x.txt]body[END_WRITE]")
        assert len(results) == 1
        assert "disk full" in results[0]

    def test_safe_tool_passes_a_healthy_result_through_untouched(self) -> None:
        assert gs._safe_tool("X", lambda a: f"ok:{a}", "arg") == "ok:arg"


class TestReadingSecretsGoesThroughTheSameGate:
    """`cat ~/.genesis/.env` е CONFIRM операция от 2026 насам (sandbox
    _CONFIRM_PATTERNS). `[READ_FILE: ~/.genesis/.env]` не минаваше през нищо —
    тоест по-лесният път беше отворен, а той е точно този, който моделът
    ползва.

    Цената не е на машината: прочетеното влиза в историята и се праща на
    СЛЕДВАЩИЯ доставчик във веригата, който при тази конфигурация е чужда
    безплатна услуга. SECURITY.md обещава точно обратното („a generated script
    cannot read them and phone home").
    """

    def _env_file(self, workspace: Path) -> Path:
        p = workspace / ".env"
        p.write_text("OPENROUTER_API_KEY=sk-or-v1-тайно\n", encoding="utf-8")
        return p

    def test_autonomous_mode_refuses_and_leaks_nothing(self, _workspace, monkeypatch) -> None:
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))
        out = gs._tool_read_file(str(self._env_file(_workspace)))
        assert "SANDBOX DENIED" in out
        assert "sk-or-v1-тайно" not in out

    def test_allow_mode_still_reads_it(self, _workspace, monkeypatch) -> None:
        """Гейтът е същият, не по-строг: операторът, който е избрал `allow`,
        е взел това решение съзнателно — както при `cat`."""
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="allow"))
        out = gs._tool_read_file(str(self._env_file(_workspace)))
        assert "sk-or-v1-тайно" in out

    def test_an_example_env_is_not_a_secret(self, _workspace, monkeypatch) -> None:
        """`.env.example` е в репото, за да се чете. Гейт, който пита и за
        него, е гейт, който операторът изключва."""
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))
        p = _workspace / ".env.example"
        p.write_text("OPENROUTER_API_KEY=\n", encoding="utf-8")
        assert "[READ_FILE:" in gs._tool_read_file(str(p))

    def test_an_ordinary_file_is_untouched(self, _workspace, monkeypatch) -> None:
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))
        p = _workspace / "notes.md"
        p.write_text("обикновен текст", encoding="utf-8")
        assert "обикновен текст" in gs._tool_read_file(str(p))

    def test_a_private_key_path_is_gated_too(self, _workspace, monkeypatch) -> None:
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))
        key = _workspace / "id_rsa"
        key.write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n", encoding="utf-8")
        out = gs._tool_read_file(str(key))
        assert "SANDBOX DENIED" in out
        assert "PRIVATE KEY" not in out


class TestEditFileIsTheOtherDoorToTheSameSecret:
    """Намерено от `sibling_paths_missing_the_guard` върху самия този файл,
    после проверено на живо: `READ_FILE` вече минава през гейта, но
    `EDIT_FILE` връща unified diff — а диффът носи КОНТЕКСТНИ редове.

    Редакция на `.env` с произволна котва връщаше в отговора реда
    `OPENROUTER_API_KEY=…`, който никой не е искал да види, и го пращаше на
    следващия доставчик във веригата. Едната врата беше заключена, съседната
    водеше към същото съдържание.
    """

    def _env(self, workspace: Path) -> Path:
        p = workspace / ".env"
        p.write_text("OPENROUTER_API_KEY=sk-or-v1-тайно\nHF_TOKEN=hf_x\n", encoding="utf-8")
        return p

    def test_the_diff_no_longer_carries_the_key(self, _workspace, monkeypatch) -> None:
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))
        self._env(_workspace)
        out = gs._tool_edit_file(".env", "HF_TOKEN", "HF_TOKEN_X")
        assert "sk-or-v1-тайно" not in out
        assert "SANDBOX DENIED" in out

    def test_the_file_is_not_modified_when_refused(self, _workspace, monkeypatch) -> None:
        """Отказът трябва да е ПРЕДИ редакцията — иначе файлът е променен, а
        отговорът твърди, че операцията не е минала."""
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))
        env = self._env(_workspace)
        before = env.read_text(encoding="utf-8")
        gs._tool_edit_file(".env", "HF_TOKEN", "HF_TOKEN_X")
        assert env.read_text(encoding="utf-8") == before

    def test_allow_mode_still_edits_it(self, _workspace, monkeypatch) -> None:
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="allow"))
        self._env(_workspace)
        out = gs._tool_edit_file(".env", "HF_TOKEN", "HF_TOKEN_X")
        assert "✓" in out

    def test_an_ordinary_file_is_edited_without_a_prompt(self, _workspace, monkeypatch) -> None:
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))
        f = _workspace / "notes.md"
        f.write_text("ред едно\nред две\n", encoding="utf-8")
        out = gs._tool_edit_file("notes.md", "ред две", "ред 2")
        assert "SANDBOX" not in out
        assert "ред 2" in f.read_text(encoding="utf-8")


class TestListDirIsTheThirdDoor:
    """Третият път към същия ресурс, намерен от `sibling_paths_missing_the_guard`
    след като READ_FILE и EDIT_FILE вече бяха затворени.

    Изброяването не дава съдържание — дава ИМЕНАТА. Това е първата стъпка на
    всяко „кое си струва да прочета", а измерено преди поправката `LIST_DIR
    ~/.ssh` връщаше `id_rsa` дори в режим `deny`.
    """

    def _ssh_dir(self, workspace: Path) -> Path:
        d = workspace / ".ssh"
        d.mkdir()
        (d / "id_rsa").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n", encoding="utf-8")
        return d

    def test_the_key_names_are_not_listed_under_deny(self, _workspace, monkeypatch) -> None:
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))
        out = gs._tool_list_dir(str(self._ssh_dir(_workspace)))
        assert "SANDBOX DENIED" in out
        assert "id_rsa" not in out

    def test_an_ordinary_directory_still_lists(self, _workspace, monkeypatch) -> None:
        """Гейт, който пита за всяка папка, е гейт, който операторът изключва."""
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))
        (_workspace / "src").mkdir()
        (_workspace / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
        out = gs._tool_list_dir(str(_workspace / "src"))
        assert "main.py" in out
        assert "SANDBOX" not in out

    def test_allow_mode_still_lists_it(self, _workspace, monkeypatch) -> None:
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="allow"))
        out = gs._tool_list_dir(str(self._ssh_dir(_workspace)))
        assert "id_rsa" in out


class TestAnEmptyFolderSaysSo:
    """bench_projects 2026-09-28: върху нова празна папка LIST_DIR връщаше само
    заглавието; groq gpt-oss-120b питаше още два пъти, пазачът за повторения
    спираше хода и не беше написан нито ред код — 3 от първите 6 пуска."""

    @staticmethod
    def _new_folder(workspace: Path) -> Path:
        # Не самият workspace: conftest държи данните на Genesis в него.
        d = workspace / "project"
        d.mkdir()
        return d

    def test_list_dir_names_the_empty_folder(self, _workspace) -> None:
        out = gs._tool_list_dir(str(self._new_folder(_workspace)))
        assert "празна" in out
        assert "WRITE_FILE" in out

    def test_glob_names_the_empty_folder(self, _workspace) -> None:
        assert "празна" in gs._tool_glob(f"**/* | {self._new_folder(_workspace)}")

    def test_glob_without_a_match_in_a_full_folder_does_not(self, _workspace) -> None:
        d = self._new_folder(_workspace)
        (d / "main.py").write_text("x = 1\n", encoding="utf-8")
        out = gs._tool_glob(f"*.txt | {d}")
        assert "Няма файлове" in out
        assert "празна" not in out


def test_search_code_takes_a_pattern_given_as_the_path(_workspace) -> None:
    """2026-09-28, задача за сайт: `SEARCH_CODE лв | site/**/*.html` връщаше
    „няма такъв път“ два пъти подред."""
    site = _workspace / "site" / "pages"
    site.mkdir(parents=True)
    (site / "index.html").write_text("<p>120 лв</p>\n", encoding="utf-8")
    (site / "notes.txt").write_text("120 лв\n", encoding="utf-8")
    out = gs._tool_search_code("лв", path=str(_workspace / "site" / "**" / "*.html"))
    assert "index.html" in out
    assert "notes.txt" not in out


class TestTheGuardReadsWindowsPathsToo:
    """Образецът е писан за shell команди, в които пътят носи `/`. Подаден
    като Windows път, `.ssh\\config` не съвпадаше с `\\.ssh/` — същият файл
    беше пазен на Linux и отворен на Windows."""

    def test_a_backslash_ssh_path_is_recognised(self) -> None:
        assert gs.sandbox.sensitive_path_reason(r"C:\Users\x\.ssh\config")

    def test_a_backslash_aws_path_is_recognised(self) -> None:
        assert gs.sandbox.sensitive_path_reason(r"C:\Users\x\.aws\credentials")

    def test_a_forward_slash_path_still_works(self) -> None:
        assert gs.sandbox.sensitive_path_reason("/home/x/.ssh/id_ed25519")

    def test_an_ordinary_windows_path_is_not_flagged(self) -> None:
        assert gs.sandbox.sensitive_path_reason(r"C:\Users\x\project\main.py") is None

    def test_the_example_exemption_survives_backslashes(self) -> None:
        assert gs.sandbox.sensitive_path_reason(r"C:\repo\.env.example") is None


class TestSearchAndGlobAreTheFourthDoor:
    """Най-лошата от четирите: LIST_DIR даваше имена, а това дава СЪДЪРЖАНИЕ.

    Измерено преди поправката, в режим „deny":

        SEARCH_CODE PRIVATE-KEY-BODY | ~/.ssh
          → ~/.ssh/id_rsa:1: PRIVATE-KEY-BODY

    Търсене в нормална папка не стига до `.env` (ripgrep пропуска скритите
    файлове) — но насочено към самата чувствителна папка стига до всичко в нея.
    """

    def _ssh(self, workspace: Path) -> Path:
        d = workspace / ".ssh"
        d.mkdir()
        (d / "id_rsa").write_text("PRIVATE-KEY-BODY\n", encoding="utf-8")
        return d

    def _deny(self, monkeypatch) -> None:
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))

    def test_searching_inside_ssh_no_longer_returns_the_key(self, _workspace, monkeypatch) -> None:
        self._deny(monkeypatch)
        out = gs._tool_search_code("PRIVATE-KEY-BODY", path=str(self._ssh(_workspace)))
        assert "SANDBOX DENIED" in out
        assert "PRIVATE-KEY-BODY" not in out.split("Причини")[0]

    def test_globbing_inside_ssh_is_refused(self, _workspace, monkeypatch) -> None:
        self._deny(monkeypatch)
        out = gs._tool_glob(f"**/* | {self._ssh(_workspace)}")
        assert "SANDBOX DENIED" in out
        assert "id_rsa" not in out

    def test_an_ordinary_search_is_untouched(self, _workspace, monkeypatch) -> None:
        self._deny(monkeypatch)
        (_workspace / "app.py").write_text("TOKEN = 'намери ме'\n", encoding="utf-8")
        out = gs._tool_search_code("намери ме", path=str(_workspace))
        assert "намери ме" in out
        assert "SANDBOX" not in out

    def test_a_sensitive_hit_is_counted_not_silently_dropped(self, _workspace, monkeypatch) -> None:
        """Премълчано попадение се чете като „низът го няма" — а е обратното."""
        self._deny(monkeypatch)
        (_workspace / "credentials.json").write_text("{\"k\": \"тайна\"}\n", encoding="utf-8")
        out = gs._tool_search_code("тайна", path=str(_workspace))
        # Шаблонът се повтаря в заглавието — той идва от модела и не е тайна.
        # Важното е, че НИТО редът, НИТО файлът се показват.
        assert "credentials.json" not in out
        assert '"k"' not in out
        assert "1 съвпадения" in out, "броят трябва да се каже на глас"

    def test_allow_mode_still_searches_them(self, _workspace, monkeypatch) -> None:
        """Гейтът пита оператора; не решава вместо него. В „allow" той вече е
        казал да, и безусловното криене прави инструмента негоден."""
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="allow"))
        out = gs._tool_search_code("PRIVATE-KEY-BODY", path=str(self._ssh(_workspace)))
        assert "PRIVATE-KEY-BODY" in out


class TestRepoMapIsTheFifthDoor:
    """Същият клас като LIST_DIR: не съдържание, а имена. `REPO_MAP ~/.ssh`
    връщаше `id_rsa` в режим „deny". Намерено при последното преминаване с
    `sibling_paths_missing_the_guard`, след като другите четири бяха затворени
    — и точно затова одитът се пуска пак, а не веднъж."""

    def test_mapping_ssh_is_refused(self, _workspace, monkeypatch) -> None:
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))
        d = _workspace / ".ssh"
        d.mkdir()
        (d / "id_rsa").write_text("PRIVATE\n", encoding="utf-8")
        out = gs._tool_repo_map(str(d))
        assert "SANDBOX DENIED" in out
        assert "id_rsa" not in out

    def test_an_ordinary_project_is_still_mapped(self, _workspace, monkeypatch) -> None:
        monkeypatch.setattr("genesis_agent.sandbox._POLICY",
                            gs.sandbox.SandboxPolicy(mode="deny"))
        (_workspace / "main.py").write_text("print(1)\n", encoding="utf-8")
        out = gs._tool_repo_map(str(_workspace))
        assert "SANDBOX" not in out


# ── pytest не вижда модул от корена ─────────────────────────────────────────

_MISSING = "E   ModuleNotFoundError: No module named 'egn'"


def test_import_hint_when_the_module_sits_in_the_root(tmp_path) -> None:
    (tmp_path / "egn.py").write_text("")
    assert "conftest.py" in gs._import_path_hint(_MISSING, tmp_path)


def test_import_hint_for_a_package_in_the_root(tmp_path) -> None:
    (tmp_path / "faktura").mkdir()
    (tmp_path / "faktura" / "__init__.py").write_text("")
    out = "ModuleNotFoundError: No module named 'faktura.extract'"
    assert "`faktura`" in gs._import_path_hint(out, tmp_path)


def test_no_import_hint_for_a_missing_third_party_package(tmp_path) -> None:
    assert gs._import_path_hint("No module named 'reportlab'", tmp_path) == ""


def test_no_import_hint_once_conftest_exists(tmp_path) -> None:
    (tmp_path / "egn.py").write_text("")
    (tmp_path / "conftest.py").write_text("")
    assert gs._import_path_hint(_MISSING, tmp_path) == ""

# ── пътища с правописна грешка (NEXT_STEPS В.9) ───────────────────────────

def _project(tmp_path_factory, name: str = "genitest") -> Path:
    root = tmp_path_factory.mktemp("Projects")
    ws = root / name
    ws.mkdir()
    gs.set_workspace(ws)
    return ws


def test_write_file_typo_in_workspace_name_asks_and_names_the_likely_path(tmp_path_factory) -> None:
    """Запис по догадка не минава покрай потвърждението (одит 2026-10-07);
    отказът казва кой е вероятният път, за да е верен следващият рунд."""
    ws = _project(tmp_path_factory)
    typo = ws.parent / "genittest" / "egn.py"
    out = gs._tool_write_file(str(typo), "X = 1\n")
    assert not (ws / "egn.py").exists() and not typo.exists()   # без tty → отказ
    assert str(ws / "egn.py") in out and "правописна" in out


def test_typo_redirect_for_reads_keeps_subfolders(tmp_path_factory) -> None:
    ws = _project(tmp_path_factory)
    (ws / "tests").mkdir()
    (ws / "tests" / "test_a.py").write_text("OK = 1\n", encoding="utf-8")
    out = gs._tool_read_file(str(ws.parent / "gentiest" / "tests" / "test_a.py"))   # размяна
    assert "OK = 1" in out


def test_a_versioned_sibling_is_never_the_workspace(tmp_path_factory) -> None:
    """api-v1 → api-v2: преди одита записът презаписваше api-v1/app.py."""
    root = tmp_path_factory.mktemp("projects")
    ws = root / "api-v1"
    ws.mkdir()
    (ws / "app.py").write_text("OLD v1\n", encoding="utf-8")
    gs.set_workspace(ws)
    gs._tool_read_file("app.py")
    gs._tool_write_file(str(root / "api-v2" / "app.py"), "NEW v2\n")
    assert (ws / "app.py").read_text(encoding="utf-8") == "OLD v1\n"
    assert gs._resolve(str(root / "api-v2" / "app.py")) == root / "api-v2" / "app.py"


def test_a_sibling_project_with_a_suffix_is_not_a_typo(tmp_path_factory) -> None:
    """`genitest2` може да е нарочна нова папка — не се пренасочва тихо."""
    ws = _project(tmp_path_factory)
    other = ws.parent / "genitest2" / "x.py"
    assert gs._resolve(str(other)) == other
    out = gs._tool_write_file(str(other), "x")
    assert not (ws / "x.py").exists()
    assert not other.exists()           # извън workspace → отказано без tty
    assert "[WRITE_FILE]" in out


def test_an_unrelated_absolute_path_passes_through(tmp_path_factory) -> None:
    ws = _project(tmp_path_factory)
    other = ws.parent / "completely-different" / "x.py"
    assert gs._resolve(str(other)) == other


def test_existing_folder_is_never_redirected(tmp_path_factory) -> None:
    ws = _project(tmp_path_factory)
    real = ws.parent / "genittest"
    real.mkdir()
    assert gs._resolve(str(real / "a.py")) == real / "a.py"


def test_read_file_through_a_typo_reads_the_workspace_file(tmp_path_factory) -> None:
    ws = _project(tmp_path_factory)
    (ws / "data.txt").write_text("hello", encoding="utf-8")
    out = gs._tool_read_file(str(ws.parent / "Genitest" / "data.txt"))
    assert "hello" in out


@pytest.mark.parametrize(("a", "b", "typo"), [
    ("genittest", "genitest", True),
    ("Projetcs", "Projects", True),
    ("projects", "Projects", True),
    ("genitest2", "genitest", False),
    ("api-v2", "api-v1", False),
    ("report2026", "report2025", False),
    ("site-old", "site", False),
    ("app", "apx", False),               # твърде кратко за да се гадае
    ("invoices", "customers", False),
])
def test_is_typo(a, b, typo) -> None:
    assert gs._is_typo(a, b) is typo


# ── „може би имаше предвид“ ──────────────────────────────────────────────

def test_read_file_missing_suggests_the_same_name_elsewhere(_workspace) -> None:
    (_workspace / "src").mkdir()
    (_workspace / "src" / "utils.py").write_text("", encoding="utf-8")
    out = gs._tool_read_file("utils.py")
    assert "не съществува" in out
    assert "src/utils.py" in out.replace("\\", "/")


def test_read_file_missing_suggests_a_close_name(_workspace) -> None:
    (_workspace / "utils.py").write_text("", encoding="utf-8")
    out = gs._tool_read_file("util.py")
    assert "Може би: utils.py" in out


def test_read_file_missing_without_candidates_has_no_hint(_workspace) -> None:
    assert "Може би" not in gs._tool_read_file("nothing_like_it.py")


def test_read_file_on_a_folder_says_use_list_dir(_workspace) -> None:
    (_workspace / "pkg").mkdir()
    out = gs._tool_read_file("pkg")
    assert "LIST_DIR" in out


def test_edit_file_missing_suggests_the_real_file(_workspace) -> None:
    (_workspace / "app").mkdir()
    (_workspace / "app" / "main.py").write_text("x = 1\n", encoding="utf-8")
    out = gs._tool_edit_file("main.py", "x = 1", "x = 2")
    assert "❌" in out
    assert "app/main.py" in out.replace("\\", "/")


def test_list_dir_on_a_file_says_use_read_file(_workspace) -> None:
    (_workspace / "a.txt").write_text("", encoding="utf-8")
    assert "READ_FILE" in gs._tool_list_dir("a.txt")


# ── скеле за тестовете (NEXT_STEPS Г.10) ─────────────────────────────────

def test_first_test_in_a_subfolder_gets_a_root_conftest(_workspace) -> None:
    gs._tool_write_file("egn.py", "def ok():\n    return True\n")
    out = gs._tool_write_file("tests/test_egn.py", "from egn import ok\n\n\ndef test_ok():\n    assert ok()\n")
    assert (_workspace / "conftest.py").is_file()
    assert "[скеле]" in out


def test_the_scaffold_makes_root_modules_importable_from_tests(_workspace) -> None:
    import subprocess
    import sys
    gs._tool_write_file("egn.py", "def ok():\n    return True\n")
    gs._tool_write_file("tests/test_egn.py", "from egn import ok\n\n\ndef test_ok():\n    assert ok()\n")
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
                       cwd=_workspace, capture_output=True, text=True, timeout=120, check=False)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize(("name", "content"), [
    ("conftest.py", ""),
    ("pytest.ini", "[pytest]\n"),
    ("pyproject.toml", "[tool.pytest.ini_options]\npythonpath = ['.']\n"),
    ("setup.cfg", "[tool:pytest]\n"),
])
def test_an_existing_pytest_setup_is_left_alone(_workspace, name, content) -> None:
    (_workspace / name).write_text(content, encoding="utf-8")
    out = gs._tool_write_file("tests/test_a.py", "def test_a():\n    assert True\n")
    assert "[скеле]" not in out
    if name != "conftest.py":
        assert not (_workspace / "conftest.py").exists()


def test_a_test_in_the_root_or_a_non_test_file_gets_no_scaffold(_workspace) -> None:
    gs._tool_write_file("test_root.py", "def test_a():\n    assert True\n")
    gs._tool_write_file("pkg/helpers.py", "X = 1\n")
    assert not (_workspace / "conftest.py").exists()


def test_pyproject_without_pytest_section_still_gets_the_scaffold(_workspace) -> None:
    (_workspace / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    gs._tool_write_file("tests/test_a.py", "def test_a():\n    assert True\n")
    assert (_workspace / "conftest.py").is_file()


def test_read_file_through_a_symlink_to_a_key_is_refused(_workspace, tmp_path_factory) -> None:
    home = tmp_path_factory.mktemp("home")
    key = home / ".ssh" / "id_rsa"
    key.parent.mkdir()
    key.write_text("SECRETKEYBODY", encoding="utf-8")
    try:
        (_workspace / "notes.txt").symlink_to(key)
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks here")
    out = gs._tool_read_file("notes.txt")
    assert "SECRETKEYBODY" not in out


def test_tools_work_in_a_project_under_a_folder_named_build(tmp_path_factory) -> None:
    ws = tmp_path_factory.mktemp("build") / "proj"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "app.py").write_text("def parse_config():\n    pass\n", encoding="utf-8")
    (ws / "node_modules").mkdir()
    (ws / "node_modules" / "x.py").write_text("parse_config = 1\n", encoding="utf-8")
    gs.set_workspace(ws)
    out = gs._tool_glob("**/*.py")
    assert "app.py" in out and "x.py" not in out


def test_text_tag_arguments_may_contain_brackets(_workspace) -> None:
    page = _workspace / "app" / "[id]" / "page.tsx"
    page.parent.mkdir(parents=True)
    page.write_text("export default 1\n", encoding="utf-8")
    out = gs.parse_and_execute_tools(
        "[READ_FILE: app/[id]/page.tsx]\n[LIST_DIR: app] [GLOB: *.tsx]")
    joined = "\n".join(out)
    assert "export default 1" in joined
    assert "[id]" in joined
    assert len(out) == 3


def test_run_cmd_with_indexing_reaches_the_shell_whole(_workspace) -> None:
    import sys
    out = gs.parse_and_execute_tools(
        f'[RUN_CMD: "{sys.executable}" -c "import sys; print(sys.argv[1:])" a b]')
    assert "['a', 'b']" in "\n".join(out)



def test_list_dir_does_not_leak_names_from_a_key_folder(_workspace, tmp_path_factory) -> None:
    home = tmp_path_factory.mktemp("home")
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ed25519_work_github").write_text("k", encoding="utf-8")
    out = gs._tool_list_dir(str(home / ".ssh" / "id_ed25519_work"))
    assert "github" not in out


def test_scaffold_for_a_project_in_a_subfolder_goes_next_to_its_tests(_workspace) -> None:
    gs._tool_write_file("egn/egn.py", "def ok():\n    return True\n")
    out = gs._tool_write_file("egn/tests/test_egn.py", "from egn import ok\n\n\ndef test_ok():\n    assert ok()\n")
    assert (_workspace / "egn" / "conftest.py").is_file()
    assert not (_workspace / "conftest.py").exists()
    assert "egn/conftest.py" in out


def test_write_file_reports_a_syntax_error_without_ruff(_workspace, monkeypatch) -> None:
    """bench booking-form 2026-10-01: b'кирилица' в теста се записа с „✓“ и
    грешката излезе чак при pytest. Записът остава — моделът поиска точно това.
    Проверката е _python_write_check (тя върви и без ruff); подсказката с реда
    идва от code_edit.syntax_error."""
    monkeypatch.setattr("genesis_agent.code_validate._ruff_available", lambda: False)
    out = gs._tool_write_file("test_app.py", "def test_x(r):\n    assert b'Мария' in r\n")
    assert "✓" in out and "не е валиден Python" in out and "L2" in out, out
    assert (_workspace / "test_app.py").exists()
    out = gs._tool_write_file("ok.py", "x = 1\n")
    assert "не е валиден Python" not in out


def test_pip_install_of_what_is_already_installed_does_not_run_pip(_workspace) -> None:
    """bench sales-report 2026-10-11: `python -m pip install pytest`, sandbox-ът
    без оператор отказа, моделът попита и пускът свърши без файл — pytest си беше там."""
    py = f'"{sys.executable}"'
    out = gs._tool_run_cmd(f"{py} -m pip install pytest --quiet")
    assert "Вече е инсталирано" in out and "pytest " in out and "rc=0" in out, out


@pytest.mark.parametrize("tail", [
    "-U pytest", "pytest==1.0", "-r requirements.txt", "-e .", "./pkg",
    "pytest && del x", "genesis-no-such-package-xyz",
])
def test_pip_install_that_asks_for_something_else_goes_to_the_sandbox(_workspace, tail) -> None:
    assert gs._already_installed(f'"{sys.executable}" -m pip install {tail}') == ""
