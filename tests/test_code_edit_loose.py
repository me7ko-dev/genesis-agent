"""EDIT_FILE с anchor, който се различава само по отстъп, интервали в края,
номера от READ_FILE или ограда (проба 2026-12-28): отказваше се, макар мястото
да е едно, и малкият модел повтаряше същата редакция до тавана."""
from __future__ import annotations

import pytest

from genesis_agent.code_edit import edit_file

SRC = "def add(a, b):\n    # сбор\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n"
FIXED = SRC.replace("a - b", "a + b")


@pytest.fixture
def edit(tmp_path):
    def run(old: str, new: str, src: str = SRC, name: str = "m.py", **kw):
        f = tmp_path / name
        f.write_bytes(src.encode())
        res = edit_file(f, old, new, **kw)
        after = f.read_bytes().decode()
        assert res.ok or after == src, "отказът не бива да пипа файла"
        return res, after
    return run


@pytest.mark.parametrize("old, new", [
    ("\treturn a - b", "\treturn a + b"),
    ("  # сбор\n  return a - b", "  # сбор\n  return a + b"),
    ("    # сбор  \n    return a - b", "    # сбор\n    return a + b"),
    ("    3\t    return a - b", "    3\t    return a + b"),
    ("    3\t    return a - b", "    return a + b"),
    ("2 |     # сбор\n3 |     return a - b", "2 |     # сбор\n3 |     return a + b"),
    ("```python\n    return a - b\n```", "```python\n    return a + b\n```"),
    ("# сбор\nreturn a - b", "# сбор\nreturn a + b"),
])
def test_the_only_place_is_edited_with_the_files_indentation(edit, old, new):
    res, after = edit(old, new)
    assert res.ok and after == FIXED
    assert "отстъпът е този на файла" in res.detail


def test_added_lines_follow_the_files_indentation(edit):
    _, after = edit("# сбор\nreturn a - b", "# сбор\nif a:\n    return a + b\nreturn b")
    assert after.startswith("def add(a, b):\n    # сбор\n    if a:\n        return a + b\n    return b\n")


def test_spaces_for_a_file_with_tabs(edit):
    src = "def f(x):\n\tif x:\n\t\treturn 1\n"
    res, after = edit("    if x:\n        return 1", "    if x:\n        for i in x:\n            return i", src)
    assert res.ok and after == "def f(x):\n\tif x:\n\t\tfor i in x:\n\t\t\treturn i\n"


def test_crlf_and_missing_final_newline_are_kept(edit):
    res, after = edit("\ta = 1\n\tb = 2", "\ta = 1\n\tb = 3", "if x:\r\n    a = 1\r\n    b = 2", "m.txt")
    assert res.ok and after == "if x:\r\n    a = 1\r\n    b = 3"


def test_lines_are_removed_whole(edit):
    _, after = edit("\t# сбор", "")
    assert after == SRC.replace("    # сбор\n", "")


@pytest.mark.parametrize("old, new, src", [
    # два еднакви реда с друг отстъп
    ("\treturn 1", "\treturn 2", "def f():\n    return 1\n\n\ndef g():\n    return 1\n"),
    # един отстъп в anchor-а, два във файла: новият ред няма ясно място
    ("# сбор\nreturn a - b\n\n\ndef mul(a, b):", "# сбор\nreturn a + b\n\n\ndef mul(a, b):", SRC),
    # само отстъпът се сменя, а старият е сгрешен
    ("\treturn a - b", "\t\treturn a - b", SRC),
    # старият без отстъп, новият с верния: иначе се добавяше два пъти
    ("# сбор\nreturn a - b", "    # сбор\n    return a + b", SRC),
    ("return a / b", "return a // b", SRC),
    ("\t}", "\t]", "x {\n    }\n"),
])
def test_doubt_is_still_a_refusal(edit, old, new, src):
    res, after = edit(old, new, src, "m.txt")
    assert not res.ok and after == src


def test_numbers_that_are_content_are_not_stripped(edit):
    res, _ = edit("7 | a\n9 | b", "7 | a\n9 | c", "a\nb\n", "m.txt")
    assert not res.ok


def test_the_refusal_shows_the_exact_text(edit):
    res, _ = edit("# сбор\nreturn a - b\n\n\ndef mul(a, b):", "x = 1")
    assert "    # сбор\n    return a - b\n" in res.detail and "L2" in res.detail


def test_a_repeated_edit_says_it_is_already_done(edit):
    res, _ = edit("    return a - b", "    return a + b", FIXED)
    assert not res.ok and "вече е във файла (L3)" in res.detail


def test_replace_all_stays_exact(edit):
    assert not edit("\treturn a - b", "\treturn a + b", replace_all=True)[0].ok


def test_broken_python_is_still_refused(edit):
    res, _ = edit("\treturn a - b", "\treturn a + (b")
    assert not res.ok and "синтаксиса" in res.detail
