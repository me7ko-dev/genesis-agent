"""Тринадесета проба с жив qwen3:4b-instruct (2027-01-01): CSS правило и списък,
отказани като редакция, и тестове, които проверяват копие на функцията."""
import json
import subprocess
import sys

import pytest

import genesis_skills as gs
from genesis_agent.list_check import DupCheck


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    return root


CSS = "/* общо */\nbody {\n  color: #222222;\n}\n\n.button {\n  background: blue;\n}\n"
GREEN = ".button {\n  background: green;\n  border-radius: 8px;\n}"


def _edit(ws, name, source, body):
    (ws / name).write_text(source, encoding="utf-8")
    gs.parse_and_execute_tools(f"[READ_FILE: {name}]")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: {name}]\n{body}\n[END_EDIT]")[0]
    return out, (ws / name).read_text(encoding="utf-8")


def test_a_css_rule_replaces_the_one_with_its_selector(ws):
    out, text = _edit(ws, "style.css", CSS, GREEN)
    assert text == CSS.replace(".button {\n  background: blue;\n}", GREEN)
    assert "✓" in out and "Вече ги няма" not in out


def test_two_rules_and_a_lost_property_is_said(ws):
    out, text = _edit(ws, "style.css", CSS.replace("blue;", "blue;\n  margin: 0;"),
                      "body {\n  color: red;\n}\n" + GREEN)
    assert "/* общо */\nbody {\n  color: red;\n}\n\n" + GREEN + "\n" == text
    assert "Вече ги няма във файла: margin: 0;" in out


@pytest.mark.parametrize("source, body", [
    (CSS, ".menu {\n  color: red;\n}"),                                                # няма такова
    (CSS + "@media print {\n  .button {\n    color: red;\n  }\n}\n", GREEN),           # две с това име
    (CSS, GREEN.replace("border-radius: 8px;", "...")), (CSS, "background: green;")])
def test_unclear_css_is_still_refused(ws, source, body):
    out, text = _edit(ws, "style.css", source, body)
    assert "❌" in out and text == source


NAMES = "Ана\nБоян\nана\nВера\nБоян\n\nГео\n"


@pytest.mark.parametrize("new, result", [
    ("Ана\nБоян\nВера\nГео", "Ана\nБоян\nВера\nГео\n"), ("Пламен", NAMES), ("Ана\nБоян", NAMES)])
def test_an_empty_old_text_with_the_whole_file(ws, new, result):
    _, text = _edit(ws, "names.txt", NAMES, "---GENESIS-REPLACE-WITH---\n" + new)
    assert text == result


def test_a_copy_of_the_function_in_its_own_test(ws):
    slug = "def slug(s):\n    return '-'.join(s.lower().split())\n"
    (ws / "text.py").write_text(slug, encoding="utf-8")
    out = gs.parse_and_execute_tools(f"[WRITE_FILE: test_text.py]\nimport unittest\n\n{slug}\n\ndef test_slug():\n"
                                     "    assert slug('A B') == 'a-b'\n[END_WRITE]")[0]
    assert "тестовете не проверяват text.py" in out
    fixed = gs.parse_and_execute_tools(out[out.index("[EDIT_FILE"):])[0]                # копирано дословно
    text = (ws / "test_text.py").read_text(encoding="utf-8")
    assert "from text import slug" in text and "def slug" not in text and "копие" not in fixed
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=ws, check=True, capture_output=True)


@pytest.mark.parametrize("name, code", [
    ("test_text.py", "from text import slug\n\n\ndef helper():\n    return slug('a')\n"),
    ("other.py", "def slug(s):\n    return s\n")])
def test_ordinary_files_get_no_copy_note(ws, name, code):
    (ws / "text.py").write_text("def slug(s):\n    return s\n", encoding="utf-8")
    assert "копие" not in gs.parse_and_execute_tools(f"[WRITE_FILE: {name}]\n{code}[END_WRITE]")[0]


DEDUP = "Махни повтарящите се имена от names.txt, без да гледаш големи и малки букви. Редът да остане същият."


def test_duplicates_are_named_before_and_checked_after(ws):
    (ws / "names.txt").write_text(NAMES, encoding="utf-8")
    c = DupCheck(DEDUP, ws)
    assert "ред 3 „ана“, ред 5 „Боян“" in c.hint()
    (ws / "names.txt").write_text("Ана\nБоян\nана\nВера\n", encoding="utf-8")
    assert "още се повтаря ана; изчезна Гео" in c.warning()
    assert c.due()
    gs.parse_and_execute_tools("[READ_FILE: names.txt]")
    gs.parse_and_execute_tools(c.note())                                                # копирано дословно
    assert (ws / "names.txt").read_text(encoding="utf-8").split() == ["Ана", "Боян", "Вера", "Гео"]
    assert not c.warning() and not c.due()


@pytest.mark.parametrize("request_text, extra", [
    ("Махни повтарящите се редове от names.txt.", "ред 5 „Боян“"), ("Remove duplicate lines from names.txt, ignoring case", "ред 3"),
    ("Напиши функция, която маха повтарящите се имена от names.txt", ""), ("Махни повтарящите се редове от names.txt в out.txt", ""),
    ("Махни дублираните редове от names.txt по имейл", ""), ("Колко повтарящи се имена има в names.txt?", ""),
    ("Махни повтарящите се редове от none.txt", "")])
def test_what_is_a_request_about_duplicates(ws, request_text, extra):
    (ws / "names.txt").write_text(NAMES, encoding="utf-8")
    c = DupCheck(request_text, ws)
    assert (extra in c.hint()) if extra else not c.hint() and not c.warning()


def test_leftover_duplicates_are_not_ok(ws, monkeypatch, capsys):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    (ws / "names.txt").write_text(NAMES, encoding="utf-8")
    asked = []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return "Повторенията са махнати.", None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([DEDUP, "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert rc == 1 and not out["ok"] and any("Повторенията не са махнати" in w for w in out["warnings"]), out["warnings"]
    assert sum("Прати точно това" in a for a in asked) == 1
