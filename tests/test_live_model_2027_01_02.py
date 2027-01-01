"""Пета проба с жив qwen3:4b-instruct (2027-01-01): малка програма излизаше вярна,
но ходът минаваше 150–300 s — подканата „пробвай и извън примерите“ връщаше само
разсъждения. За локален модел: пуснато със зелено → край; непуснато → готова команда."""
from pathlib import Path

import pytest

from genesis_agent.code_check import PYTHON, RunCheck

WROTE = "[WRITE_FILE: {}] ✓ записани 9 символа"


def _check(tmp_path, source, *, task="", brief=True, name="greet.py"):
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(source, encoding="utf-8")
    c = RunCheck(task, tmp_path, brief=brief)
    c.observe(WROTE.format(path))
    return c, path


def test_a_green_run_ends_the_turn_locally(tmp_path):
    for brief in (True, False):
        c, _ = _check(tmp_path, "print(1)\n", brief=brief)
        c.observe("[RUN_CMD: python3 greet.py]  (rc=0)\n1")
        assert c.due() is not brief


def test_what_still_needs_a_word(tmp_path):
    c, path = _check(tmp_path, "print(1)\n")
    c.observe("[RUN_CMD: python3 greet.py]  (rc=1)\nTraceback")
    assert c.due()                                          # гръмна
    c, path = _check(tmp_path, "print(1)\n")
    c.observe("[RUN_CMD: python3 greet.py]  (rc=0)\n1")
    c.observe(WROTE.format(path))
    assert c.due() and "НЕ пуснат" in c.note()              # сменен след пускането
    c, _ = _check(tmp_path, "print('TOTAL')\n", task="накрая печата ред ОБЩО")
    c.observe("[RUN_CMD: python3 greet.py]  (rc=0)\nTOTAL")
    assert c.due() and "ОБЩО" in c.note()


@pytest.mark.parametrize("source, name, command", [
    ('"""док"""\nimport os\n\n\ndef _x():\n    pass\n\n\ndef greet(name):\n    return name\n', "greet.py",
     f'[RUN_CMD: {PYTHON} -c "import greet; print(greet.greet(<вход>))"]'),
    ("def f():\n    return 1\n\n\nprint(f())\n", "greet.py", f"[RUN_CMD: {PYTHON} greet.py]"),
    ("def f(:\n", "greet.py", "")])
def test_the_command_is_ready_to_fill_in(tmp_path, source, name, command):
    c, _ = _check(tmp_path, source, name=name)
    note = c.note()
    assert "Пусни кода СЕГА" in note and len(note) < 300
    assert command in note if command else "RUN_CMD" not in note


def test_ready_tests_win_over_an_example(tmp_path):
    (tmp_path / "test_greet.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
    c, _ = _check(tmp_path, "def greet(name):\n    return name\n")
    note = c.note()
    assert "pytest -q test_greet.py" in note and "<вход>" not in note


def test_a_file_in_a_subfolder_is_not_imported_by_name(tmp_path):
    c, _ = _check(tmp_path, "def f():\n    return 1\n", name="pkg/m.py")
    assert "import m" not in c.note()


def test_the_terminal_asks_for_the_short_form_only_locally(monkeypatch, tmp_path):
    import genesis_skills as gs
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    monkeypatch.setattr(gs, "_WORKSPACE", Path(tmp_path))
    monkeypatch.chdir(tmp_path)
    seen = []
    real = gta._RunCheck
    monkeypatch.setattr(gta, "_RunCheck", lambda *a, **k: (seen.append(k["brief"]), real(*a, **k))[1])
    monkeypatch.setattr(gta, "ask_genesis", lambda m, tools=None: ("Здравей.", None))
    for local in ("1", "0"):
        monkeypatch.setenv("GENESIS_LOCAL_ONLY", local)
        headless.run(["здравей", "--output-format", "json"])
    assert seen == [True, False]


def test_settings_have_nothing_to_run(tmp_path):
    source = '"""Настройки."""\nTIMEOUT = 60\nHOSTS: list = ["a", "b"]\n'
    for brief in (True, False):
        c, _ = _check(tmp_path, source, name="cfg.py", brief=brief)
        assert c.due() is not brief
    for code in ("import os\nPORT = os.environ['P']\n", "X = 1 / 0\n", "X = \n", ""):
        c, _ = _check(tmp_path, code, name="cfg.py")
        assert c.due(), code
    (tmp_path / "test_cfg.py").write_text("def test_a():\n    pass\n", encoding="utf-8")
    c, _ = _check(tmp_path, source, name="cfg.py")
    assert c.due() and "test_cfg.py" in c.note()


@pytest.mark.parametrize("name, source, body, saved", [
    ("cfg.py", "TIMEOUT = 60\nRETRIES = 3\n", "  \nTIMEOUT = 30  \nRETRIES = 5  \n", "TIMEOUT = 30\nRETRIES = 5\n"),
    ("a.css", "a {\n  color: red;\n}\n",
     "\n  color: red;  \n---GENESIS-REPLACE-WITH---  \n  color: blue;  \n", "a {\n  color: blue;\n}\n"),
    ("a.md", "едно  \nдве  \n", "\nедно  \n---GENESIS-REPLACE-WITH---  \nтри  \n", "три  \nдве  \n"),
    ("b.py", "a = 1\nb = 2\n", "\na = 1\n---GENESIS-REPLACE-WITH---\na = 3  \n", "a = 3  \nb = 2\n")])
def test_markdown_line_breaks_stay_out_of_the_file(monkeypatch, tmp_path, name, source, body, saved):
    import genesis_skills as gs
    monkeypatch.setattr(gs, "_WORKSPACE", tmp_path)
    (tmp_path / name).write_text(source, encoding="utf-8")
    gs.parse_and_execute_tools(f"[READ_FILE: {name}]")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: {name}]{body}[END_EDIT]")[0]
    assert "✓" in out and (tmp_path / name).read_text(encoding="utf-8") == saved
