"""Двадесет и трета проба с жив qwen3:4b (2027-01-02): преведен JSON, една функция в два файла."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
from genesis_agent.list_check import PackagesCheck, RowsCheck, SharedCheck


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


MSG = {"hello": "Hello", "menu": {"save": "Save", "items": ["One", "Two"]}, "n": 1}
BG = {"hello": "Здравей", "menu": {"save": "Запиши", "items": ["Едно", "Две"]}, "n": 1}


@pytest.mark.parametrize("new, taken", [
    (BG, True), ({**BG, "n": 1.5}, True), ({**BG, "menu": {"items": ["Едно", "Две"], "save": "Запиши"}}, True),
    ({k: v for k, v in BG.items() if k != "n"}, False), ({**BG, "menu": "…"}, False),
    ({**BG, "menu": {"save": "Запиши", "items": ["Едно"]}}, False)])
def test_translated_values_with_the_same_keys_are_the_whole_file(ws, new, taken):
    (ws / "msg.json").write_text(json.dumps(MSG, indent=2), encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: msg.json]")
    gs.parse_and_execute_tools(f"[EDIT_FILE: msg.json]\n{json.dumps(new, indent=2, ensure_ascii=False)}\n[END_EDIT]")
    assert json.loads((ws / "msg.json").read_text(encoding="utf-8")) == (new if taken else MSG)


A = "def tax(x):\n    return x * 0.2\n"
B = "import os\n\n\n# ДДС\ndef tax(x):\n    return x * 0.2\n\n\ndef bill(x):\n    return x + tax(x), os.sep\n"


@pytest.mark.parametrize("ask", ["tax я има и в a.py, и в b.py. Остави я само в a.py, а b.py да я внася.",
                                 "tax is in both a.py and b.py. Keep it only in a.py and import it in b.py."])
def test_a_function_kept_in_one_file_is_imported_in_the_other(ws, ask):
    (ws / "a.py").write_text(A, encoding="utf-8")
    (ws / "b.py").write_text(B, encoding="utf-8")
    c = SharedCheck(ask, ws)
    assert "b.py" in c.wrong()
    got = c.after(gs.parse_and_execute_tools("[READ_FILE: b.py]"))
    assert "[WRITE_FILE: b.py]" in got and "from a import tax" in got
    gs.parse_and_execute_tools(c.shown("Готово, b.py внася tax от a.py."))
    assert (ws / "b.py").read_text(encoding="utf-8") == (
        "import os\nfrom a import tax\n\n\ndef bill(x):\n    return x + tax(x), os.sep\n")
    assert not c.wrong() and (ws / "a.py").read_text(encoding="utf-8") == A


@pytest.mark.parametrize("a, b, ask", [
    (A, B, "Сравни tax в a.py и b.py."), (A, B, "Остави tax само в a.py и b.py."), ("x = 1\n", B, "Остави tax само в a.py, а b.py да я внася."),
    (A.replace("0.2", "0.1"), B, "Остави tax само в a.py, а b.py да я внася."),
    ("import b\n\n\n" + A, B, "Остави tax само в a.py, а b.py да я внася.")])
def test_unclear_duplicates_are_left_alone(ws, a, b, ask):
    (ws / "a.py").write_text(a, encoding="utf-8")
    (ws / "b.py").write_text(b, encoding="utf-8")
    assert not SharedCheck(ask, ws).wrong()


ROWS = "a\nb\nc\nd\ne\n"


@pytest.mark.parametrize("ask, left", [
    ("Остави само последните 2 реда в log.txt.", "d\ne\n"), ("Keep only the first 3 lines of log.txt", "a\nb\nc\n"),
    ("Изтрий първия ред от log.txt", "b\nc\nd\ne\n"), ("Махни последните два реда от log.txt.", "a\nb\nc\n"),
    ("Delete the last line of log.txt", "a\nb\nc\nd\n")])
def test_first_and_last_rows_are_counted_by_genesis(ws, ask, left):
    (ws / "log.txt").write_text(ROWS, encoding="utf-8")
    c = RowsCheck(ask, ws)
    assert c.wrong()
    gs.parse_and_execute_tools("[READ_FILE: log.txt]")
    gs.parse_and_execute_tools(c.shown("Последните редове са:\n```\ne\n```"))
    assert (ws / "log.txt").read_text(encoding="utf-8") == left and not c.wrong()


@pytest.mark.parametrize("name, ask", [
    ("log.txt", "Покажи последните 2 реда в log.txt"), ("log.txt", "Остави само последните 9 реда в log.txt"),
    ("log.txt", "Изтрий последния ред с ERROR от log.txt"), ("log.txt", "Премести първия ред в края на log.txt"),
    ("log.txt", "Запиши последните 2 реда от log.txt в new.txt"), ("a.py", "Изтрий първия ред от a.py и оправи импортите"),
    ("log.txt", "Изтрий първия ред от log.txt и сортирай останалите"), ("t.csv", "Остави само първите 2 реда в t.csv")])
def test_other_requests_about_rows_are_left_alone(ws, name, ask):
    (ws / name).write_text("n,v\nа,1\nб,2\nв,3\nг,4\n" if name == "t.csv" else ROWS, encoding="utf-8")
    assert not RowsCheck(ask, ws).wrong()


APP = "import os\nimport requests\nfrom flask import Flask\nimport yaml\nimport helper\nfrom . import x\ntry:\n    import ujson\nexcept ImportError:\n    pass\n"


@pytest.mark.parametrize("ask, add", [
    ("В requirements.txt липсва ли нещо, което app.py ползва? Добави го.", True),
    ("Add the missing packages to requirements.txt", True), ("Какво липсва в requirements.txt?", False)])
def test_missing_packages_are_known_from_the_imports(ws, ask, add):
    (ws / "app.py").write_text(APP, encoding="utf-8")
    (ws / "helper.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "requirements.txt").write_text("Requests>=2\n", encoding="utf-8")
    c = PackagesCheck(ask, ws)
    assert "flask" in c.hint() and "PyYAML" in c.hint() and not any(w in c.hint() for w in ("requests", "helper", "os,", "ujson"))
    assert bool(c.wrong()) is add
    if add:
        gs.parse_and_execute_tools("[READ_FILE: requirements.txt]")
        gs.parse_and_execute_tools(c.shown("Няма какво да се добави."))
        assert (ws / "requirements.txt").read_text(encoding="utf-8") == "Requests>=2\nflask\nPyYAML\n" and not c.wrong()


def test_packages_without_a_reason_to_speak(ws):
    (ws / "app.py").write_text("import requests\n", encoding="utf-8")
    (ws / "requirements.txt").write_text("requests\n", encoding="utf-8")
    assert not PackagesCheck("Добави липсващото в requirements.txt", ws).hint()
    (ws / "requirements.txt").write_text("-r base.txt\n", encoding="utf-8")
    assert not PackagesCheck("Добави липсващото в requirements.txt", ws).hint()
    (ws / "requirements.txt").write_text("flask\n", encoding="utf-8")
    assert not PackagesCheck("Добави redis в requirements.txt", ws).hint()
