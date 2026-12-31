"""apply_patch и unified diff (проба 2026-12-30): GPT моделите редактират така, а
получаваха „няма инструмент“ или „липсва разделителят“."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
from genesis_agent import plan_mode
from genesis_agent.claim_check import RefusedEdits

A = "def f():\n    x = 1\n    return x\n\n\ndef g():\n    y = 2\n    return y\n"
CHANGE = "@@ def f():\n     x = 1\n-    return x\n+    return x + 1\n"
CODEX = f"*** Begin Patch\n*** Update File: a.py\n{CHANGE}*** End Patch"
UDIFF = f"--- a/a.py\n+++ b/a.py\n@@ -9,9 +9,9 @@\n{CHANGE.split(chr(10), 1)[1]}"
DONE = A.replace("return x\n", "return x + 1\n")


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.py").write_bytes(A.encode())
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    return root


def _call(name: str, args) -> str:
    return "<tool_call>" + json.dumps({"name": name, "arguments": args}) + "</tool_call>"


def _text(ws, name="a.py") -> str:
    return (ws / name).read_bytes().decode()


@pytest.mark.parametrize("patch", [CODEX, UDIFF, "diff --git a/a.py b/a.py\nindex 1..2 100644\n" + UDIFF,
                                   f"```diff\n{UDIFF}```", CODEX.replace("\n", "\r\n")])
def test_a_patch_is_applied(ws, patch):
    out = gs.parse_and_execute_tools(_call("apply_patch", {"input": patch}))
    assert _text(ws) == DONE, out


@pytest.mark.parametrize("body", [CODEX, UDIFF, CHANGE])
def test_a_patch_inside_edit_file(ws, body):
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: a.py]\n{body}\n[END_EDIT]")
    assert _text(ws) == DONE, out


@pytest.mark.parametrize("name, args", [
    ("EDIT_FILE", CODEX),                                                  # свободен текст, не JSON
    ("EDIT_FILE", {"path": "a.py", "diff": UDIFF}),
    ("RUN_CMD", {"command": f"apply_patch <<'EOF'\n{CODEX}\nEOF\n"}),
    ("RUN_CMD", {"command": ["apply_patch", CODEX]})])
def test_the_other_ways_to_send_it(ws, name, args):
    out = gs.dispatch_tool_call(name, args)
    assert _text(ws) == DONE, out


def test_several_files_and_a_new_one(ws):
    (ws / "b.txt").write_bytes("едно\r\nдве\r\n".encode())
    out = gs.dispatch_tool_call("EDIT_FILE", {"patch": (
        f"*** Begin Patch\n*** Update File: a.py\n{CHANGE}@@\n-    y = 2\n+    y = 3\n"
        "*** Add File: sub/c.txt\n+нов\n+\n+край\n*** Update File: b.txt\n@@\n едно\n-две\n+три\n*** End Patch")})
    assert _text(ws) == DONE.replace("y = 2", "y = 3"), out
    assert _text(ws, "sub/c.txt") == "нов\n\nкрай\n" and _text(ws, "b.txt") == "едно\r\nтри\r\n"


@pytest.mark.parametrize("patch, why", [
    (CODEX.replace("*** End Patch", ""), "отрязан"),
    ("*** Begin Patch\n*** Delete File: a.py\n*** End Patch", "изтриване"),
    (CODEX.replace("a.py\n", "a.py\n*** Move to: b.py\n"), "преименуване"),
    (UDIFF.replace("+++ b/a.py", "+++ /dev/null"), "изтриване"),
    (UDIFF.replace("+++ b/a.py", "+++ b/b.py"), "преименуване"),
    ("*** Begin Patch\n*** Update File: a.py\n@@\n+import os\n*** End Patch", "само добавя"),
    (CODEX.replace("     x = 1", "x = 1"), "без „+“"),
    (CODEX.replace("     x = 1", "     x = 7"), "Anchor"),
    ("*** Begin Patch\n*** Update File: a.py\n@@\n-turn x\n+turn z\n*** End Patch", "цели редове"),
    ("*** Begin Patch\n*** Add File: a.py\n+x\n*** End Patch", "вече съществува"),
    ("*** Begin Patch\n*** End Patch", "няма промяна")])
def test_an_unclear_patch_changes_nothing(ws, patch, why):
    out = gs.dispatch_tool_call("EDIT_FILE", {"patch": patch})
    assert why in out and "❌" in out and _text(ws) == A and [p.name for p in ws.iterdir()] == ["a.py"]


def test_a_patch_for_another_file_is_refused(ws):
    (ws / "b.py").write_bytes(A.encode())
    out = gs.dispatch_tool_call("EDIT_FILE", {"path": "b.py", "patch": CODEX})
    assert "❌" in out and _text(ws) == _text(ws, "b.py") == A


def test_the_refusal_after_a_saved_part_is_first(ws):
    out = gs.dispatch_tool_call("EDIT_FILE", {"patch": CODEX.replace(
        "*** End Patch", "@@\n-няма го\n+b\n*** End Patch")})
    refused = RefusedEdits()
    refused.observe(out)
    assert _text(ws) == DONE and "СА записани" in out and refused.due("Готово.")


def test_plan_mode_refuses_every_part(ws):
    was = plan_mode.active()
    plan_mode.set_active(True)
    try:
        gs.dispatch_tool_call("EDIT_FILE", {"patch": CODEX})
        gs.dispatch_tool_call("EDIT_FILE", {"patch": "*** Begin Patch\n*** Add File: n.txt\n+x\n*** End Patch"})
        gs.dispatch_tool_call("RUN_CMD", {"command": f"apply_patch <<'EOF'\n{CODEX}\nEOF"})
    finally:
        plan_mode.set_active(was)
    assert _text(ws) == A and not (ws / "n.txt").exists()


def test_an_ordinary_edit_and_command_are_untouched(ws, monkeypatch):
    (ws / "n.txt").write_bytes(b"x\n")
    gs.dispatch_tool_call("EDIT_FILE", {"path": "n.txt", "old": "x\n", "new": "--- a\n+++ b\n"})
    assert _text(ws, "n.txt") == "--- a\n+++ b\n"
    seen = []
    monkeypatch.setattr(gs, "_tool_run_cmd", lambda c, *a, **k: seen.append(c) or "[RUN_CMD]")
    gs.dispatch_tool_call("RUN_CMD", {"command": "git apply x.patch"})
    assert seen == ["git apply x.patch"]
