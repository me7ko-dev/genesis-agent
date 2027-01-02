"""Един ред, раздел или функция в дълъг файл (жив qwen3:4b, 2027-01-02: 4 от 5 не свършиха за 200 s)."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.line_check import (
    LINE_CHECKS,
    _js_functions,
    js_function,
    one_line_changed,
)
from genesis_agent.text_check import KNOWN_CHECKS

TODO = "# Бележки\n\n" + "".join(f"- [ ] Задача {i}\n" for i in range(1, 61)) + "- [x] Купи мляко\n- [ ] Купи хляб\n"
PAGE = "<html>\n<body>\n<ul>\n" + "".join(f"  <li>Стока {i}: <b>{i * 3} лв.</b></li>\n" for i in range(1, 71)) + "</ul>\n</body>\n</html>\n"
README = "# Проект\n\n" + "".join(f"## Част {i}\n\nТекст на част {i}.\n\n### Още {i}\n\n```sh\n# коментар\n```\n\n" for i in range(1, 31))
INI = "[main]\n" + "".join(f"opt{i} = {i}\n" for i in range(60)) + "[db]\nhost = localhost\nport = 5432 ; база\n"
TOTAL = "function total(items) {\n  let s = 0;\n  for (const i of items) {\n    s = i; // {\n  }\n  return s;\n}"
JS = "".join(f"export function f{i}(x) {{\n  return '}}' + x + {i};\n}}\n\n" for i in range(50)) + "export " + TOTAL + "\n\nconst twice = (x) => {\n  return x * 2;\n};\n\nexport const one = 1;\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    for name, text in {"todo.md": TODO, "index.html": PAGE, "README.md": README, "app.ini": INI, "shop.js": JS}.items():
        (tmp_path / name).write_text(text, encoding="utf-8", newline="\n")
    return tmp_path


def read(ws, name: str) -> str:
    return (ws / name).read_bytes().decode("utf-8").replace("\r\n", "\n")


def _turn(monkeypatch, capsys, request: str, *replies: str) -> tuple[int, dict, list[str]]:
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    monkeypatch.setenv("GENESIS_DIRECT", "0")      # пътят през модела; прекият е в test_direct.py
    left, asked = list(replies), []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return (left.pop(0) if len(left) > 1 else left[0]), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([request, "--output-format", "json"])
    return rc, json.loads(capsys.readouterr().out.splitlines()[-1]), asked


@pytest.mark.parametrize("ask, name, old, new", [
    ("Отметни задача 17 като готова в todo.md.", "todo.md", "- [ ] Задача 17\n", "- [x] Задача 17\n"), ("Mark „Купи хляб“ as done in todo.md", "todo.md", "- [ ] Купи хляб", "- [x] Купи хляб"),
    ("Смени цената на Стока 25 на 99 лв. в index.html.", "index.html", "Стока 25: <b>75 лв.", "Стока 25: <b>99 лв."), ("В index.html промени цената на Стока 7 от 21 на 19.90", "index.html", "Стока 7: <b>21 лв.", "Стока 7: <b>19.90 лв."),
    ("Смени port в app.ini на 5433.", "app.ini", "port = 5432 ;", "port = 5433 ;"), ("Смени host на db.local в app.ini", "app.ini", "host = localhost", "host = db.local"),
    ("Изтрий раздел „Част 12“ от README.md.", "README.md", README[README.index("## Част 12\n"):README.index("## Част 13\n")], "")])
def test_one_place_is_changed(ws, monkeypatch, capsys, ask, name, old, new):
    was = read(ws, name)
    assert was.count(old) == 1
    rc, out, asked = _turn(monkeypatch, capsys, ask, f"[READ_FILE: {name}]", f"Готово, {name} е обновен.")
    assert rc == 0 and out["ok"] and read(ws, name) == was.replace(old, new) and "Не чети" in asked[0] and len(asked[1].splitlines()) < 20, out["warnings"]


@pytest.mark.parametrize("ask", [
    "Отметни всички задачи в todo.md", "Отметни задача 170 в todo.md", "Отметни „Купи“ и „Задача 3“ в todo.md", "Маркирай задача 17 в todo.md", "Отметни „Купи мляко“ в todo.md",
    "Смени цената на Стока 25 на 99 € в index.html", "Смени цената на Стока 25 от 30 на 99 лв. в index.html", "Смени цената на Стока 250 на 99 лв. в index.html", "Смени цената на Стока 25 на по-ниска в index.html",
    "Изтрий раздел „Част 99“ от README.md", "Изтрий раздел „Проект“ от README.md", "Изтрий раздел „коментар“ от README.md", "Смени port в app.ini на много", "Смени opt в app.ini на 3"])
def test_an_unclear_place_is_left_to_the_model(ws, ask):
    assert not any(c(ask, ws).wrong() for c in (*KNOWN_CHECKS, *LINE_CHECKS))


def test_two_prices_on_one_line_are_not_guessed(ws):
    (ws / "index.html").write_text(PAGE.replace("75 лв.", "<s>80 лв.</s> 75 лв."), encoding="utf-8")
    assert not any(c("Смени цената на Стока 25 на 99 лв. в index.html", ws).wrong() for c in LINE_CHECKS)


FIXED = TOTAL.replace("s = i;", "s += i;")


def test_only_the_js_function_is_sent(ws, monkeypatch, capsys):
    _, out, asked = _turn(monkeypatch, capsys, "total в shop.js връща грешна сума. Поправи я.", "[READ_FILE: shop.js]", f"[EDIT_FILE: shop.js]\n{FIXED}\n[END_EDIT]", "total вече събира всички.")
    assert read(ws, "shop.js") == JS.replace(TOTAL, FIXED), out["warnings"]
    assert "Ето total от него (ред 201–207)" in asked[0] and "return '}' + x + 7" not in asked[1]


@pytest.mark.parametrize("name", ["total", "twice", "f7"])
def test_js_functions_are_found(name):
    first, last, _ = _js_functions(JS)[name]
    assert JS[first:last].rstrip(";").endswith("}") and JS[last:].startswith("\n\n")


@pytest.mark.parametrize("body", [FIXED.replace("total", "other"), FIXED + "\n" + FIXED.replace("total", "b"), FIXED[:-2], FIXED.replace("s += i;", "…"), "export " + TOTAL, "s += i;"])
def test_other_js_is_not_a_function_edit(body):
    assert js_function(body, JS) is None


@pytest.mark.parametrize("text", ["function a() {\n  return /}/.test(x);\n}\n", "function a() {\n  return `${b({})}`;\n}\n", "const a = x => x + 1;\n", "function a() {}\nfunction a() {}\n"])
def test_js_that_cannot_be_read_for_sure_is_left(text):
    assert not _js_functions(text)


def test_a_block_with_one_changed_line(ws, monkeypatch):
    """Верният блок беше отказан и моделът преписа целия файл, 117 s (2027-01-02)."""
    monkeypatch.setattr(gs, "ASKED_ABOUT", "Нека базата е на порт 5433 в app.ini")
    assert "✓" in gs.parse_and_execute_tools("[EDIT_FILE: app.ini]\n[db]\nhost = localhost\nport = 5433 ; база\n[END_EDIT]")[0]
    assert read(ws, "app.ini") == INI.replace("5432", "5433")
    assert "✓" in gs.parse_and_execute_tools("[EDIT_FILE: todo.md]\n- [x] Задача 5\n[END_EDIT]")[0]
    assert read(ws, "todo.md") == TODO.replace("- [ ] Задача 5\n", "- [x] Задача 5\n")


@pytest.mark.parametrize("ask, body, source", [
    ("Добави", "[db]\nhost = localhost\nport = 5433 ; база", INI), ("Смени", "[db]\nhost = other\nport = 5433", INI), ("Смени", "[db]\nhost = localhost\nнещо съвсем друго тук", INI),
    ("Смени", "a\nb\nX=2", "a\nb\nX=1\na\nb\nX=3\n"), ("Смени", "- [x] Задача", TODO)])
def test_unclear_blocks_are_refused(ask, body, source):
    assert one_line_changed(body, source, ask) is None


def test_python_hint_still_wins(ws):
    (ws / "a.py").write_text("def total(x):\n    return x\n", encoding="utf-8")
    assert "Ето total" not in local_hint("total в a.py връща грешна сума", ws)
