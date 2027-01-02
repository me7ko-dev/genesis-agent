"""Едно нещо в дълъг файл (жив qwen3:4b, 2027-01-02: 5 от 6 преписваха файла и не свършиха за 200 s)."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.item_check import JsonItemCheck, new_block

ITEMS = [{"id": i, "name": f"Стока {i}", "price": i * 7 % 50 + 0.5, "sale": False} for i in range(1, 61)]
WHOLE = json.dumps(ITEMS, ensure_ascii=False, indent=2) + "\n"
STYLES = {"indent": WHOLE, "ascii": json.dumps(ITEMS, indent=4), "rows": "[\n" + ",\n".join("  " + json.dumps(d, ensure_ascii=False) for d in ITEMS) + "\n]\n",
          "inside": json.dumps({"shop": "А", "items": ITEMS}, ensure_ascii=False, indent=2) + "\n"}
PAGE = ("<!DOCTYPE html>\n<html>\n<body>\n<main>\n" + "".join(f"  <section id=\"s{i}\">\n    <h2>Раздел {i}</h2>\n  </section>\n" for i in range(1, 31))
        + "</main>\n<footer>© 2027</footer>\n<script src=\"a.js\"></script>\n</body>\n</html>\n")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "items.json").write_text(WHOLE, encoding="utf-8", newline="\n")
    (tmp_path / "index.html").write_text(PAGE, encoding="utf-8", newline="\n")
    return tmp_path


def read(ws, name: str) -> str:
    return (ws / name).read_bytes().decode("utf-8").replace("\r\n", "\n")


def _turn(monkeypatch, capsys, request: str, *replies: str) -> tuple[int, dict, list[str]]:
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    left, asked = list(replies), []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return (left.pop(0) if len(left) > 1 else left[0]), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([request, "--output-format", "json"])
    return rc, json.loads(capsys.readouterr().out.splitlines()[-1]), asked


@pytest.mark.parametrize("style", list(STYLES))
@pytest.mark.parametrize("ask, line", [
    ("Смени цената на Стока 30 на 99 в items.json.", ('"price": 10.5', '"price": 99')), ("В items.json смени name на Стока 7 на „Чаша“", ("Стока 7", "Чаша")),
    ("Set the sale of Стока 12 to true in items.json", ("false", "true"))])
def test_one_value_is_changed(ws, monkeypatch, capsys, style, ask, line):
    (ws / "items.json").write_text(STYLES[style], encoding="utf-8", newline="\n")
    rc, out, asked = _turn(monkeypatch, capsys, ask, "[READ_FILE: items.json]", "Сменено е в items.json.")
    was, now = STYLES[style].splitlines(), read(ws, "items.json").splitlines()
    changed = [(a, b) for a, b in zip(was, now, strict=True) if a != b]
    assert rc == 0 and out["ok"] and len(changed) == 1 and "Стока 50" not in "".join(asked), out["warnings"]
    old, new = (json.dumps(w)[1:-1] if style == "ascii" and w[0] != '"' else w for w in line)
    assert changed[0][0].replace(old, new) == changed[0][1]


@pytest.mark.parametrize("ask", ["Изтрий Стока 5 от items.json.", "Remove the item with id 5 from items.json", "Махни стоката с id 5 от items.json"])
def test_one_record_is_deleted(ws, monkeypatch, capsys, ask):
    rc, out, _ = _turn(monkeypatch, capsys, ask, "Стока 5 е махната от items.json.")
    assert rc == 0 and out["ok"] and read(ws, "items.json") == json.dumps([d for d in ITEMS if d["id"] != 5], ensure_ascii=False, indent=2) + "\n", out["warnings"]


@pytest.mark.parametrize("ask, said", [("Смени цената на Стока 30 на 99 в items.json.", "price на Стока 30 се сменя от 10.5 на 99."), ("Изтрий Стока 5 от items.json.", '{"id": 5, "name": "Стока 5"')])
def test_the_model_is_told_what_changes(ws, ask, said):
    """„Сменена от 30 на 99“, а цената беше 10.5 (жив qwen3:4b, 2027-01-02)."""
    assert said in JsonItemCheck(ask, ws).hint()


@pytest.mark.parametrize("ask", [
    "Изтрий items.json", "Изтрий Стока 500 от items.json", "Изтрий всички стоки от items.json", "Смени цената на Стока 30 на много в items.json", "Смени цената на Стока 30 от 3 на 99 в items.json",
    "Смени цената на Стока 30 на 99 и името на Чаша в items.json", "Смени цветa на Стока 30 на 99 в items.json", "Изтрий полето price от items.json", "Изтрий Стока 5 и Стока 6 от items.json"])
def test_unclear_items_are_left_to_the_model(ws, ask):
    assert not JsonItemCheck(ask, ws).wrong()


@pytest.mark.parametrize("text", [WHOLE.replace("7.5", "7.50"), WHOLE.replace('"id": 2,', '"id":2,'), WHOLE.replace("Стока 31", "Стока 30")])
def test_a_file_that_would_be_rewritten_is_left(ws, text):
    """Ръчно подреден файл: смяна на една цена не бива да пренарежда останалото; и двама със същото име."""
    assert text != WHOLE
    (ws / "items.json").write_text(text, encoding="utf-8")
    assert not JsonItemCheck("Смени цената на Стока 30 на 99 в items.json", ws).wrong()


CUP = '{"id": 61, "name": "Чаша", "price": 4.5, "sale": false}'


def test_only_the_new_record_is_sent(ws, monkeypatch, capsys):
    rc, out, asked = _turn(monkeypatch, capsys, "Добави в items.json стока с id 61, name Чаша и price 4.5.", "[READ_FILE: items.json]", f"[EDIT_FILE: items.json]\n{CUP}\n[END_EDIT]",
                           "Чашата е добавена в items.json.")
    assert rc == 0 and out["ok"] and "не го преписвай" in asked[0] and "Стока 40" not in asked[1], out["warnings"]
    assert read(ws, "items.json") == json.dumps([*ITEMS, json.loads(CUP)], ensure_ascii=False, indent=2) + "\n"


@pytest.mark.parametrize("ask, body", [("Смени стока", CUP), ("Добави стока", CUP.replace("61", "60")), ("Добави стока", '{"id": 61}'), ("Добави стока", json.dumps(ITEMS[0])), ("Добави стока", "{…}")])
def test_other_bodies_are_not_new_records(ws, monkeypatch, ask, body):
    monkeypatch.setattr(gs, "ASKED_ABOUT", ask)
    gs.parse_and_execute_tools(f"[EDIT_FILE: items.json]\n{body}\n[END_EDIT]")
    assert read(ws, "items.json") == WHOLE


BLOCK = '<section id="contacts">\n  <h2>Контакти</h2>\n  <p>info@shop.bg</p>\n</section>'
ASK = "Добави раздел „Контакти“ с имейл info@shop.bg най-отдолу в index.html."


def test_only_the_new_section_is_sent(ws, monkeypatch, capsys):
    rc, out, asked = _turn(monkeypatch, capsys, ASK, "[READ_FILE: index.html]", f"[EDIT_FILE: index.html]\n{BLOCK}\n[END_EDIT]", "Разделът е добавен в index.html.")
    assert rc == 0 and out["ok"] and '<section id="s30">' in asked[0] and "Раздел 15" not in asked[1], out["warnings"]
    assert read(ws, "index.html") == PAGE.replace("</main>", "".join(f"  {ln}\n" for ln in BLOCK.split("\n")) + "</main>")


@pytest.mark.parametrize("ask, body", [
    ("Добави раздел след раздел 5 в index.html", BLOCK), ("Смени раздела в index.html", BLOCK), (ASK, BLOCK.replace("</section>", "")), (ASK, BLOCK.replace("contacts", "s3")), (ASK, "само текст"),
    (ASK, "<footer>x</footer>"), (ASK, "<section>\n…\n</section>")])
def test_other_blocks_are_not_put_at_the_end(ask, body):
    assert new_block(body, PAGE, ask, False) is None


def test_a_page_without_main(ws):
    page = "<html>\n<body>\n<h1>А</h1>\n<section>\n  <p>1</p>\n</section>\n</body>\n</html>\n"
    assert new_block(BLOCK, page, ASK, False) == (page, page.replace("</body>", BLOCK + "\n</body>"))


def test_a_new_readme_section(ws, monkeypatch):
    text = "# Проект\n\n" + "".join(f"## Част {i}\n\nТекст {i}.\n\n" for i in range(20))
    (ws / "README.md").write_text(text, encoding="utf-8")
    ask = "Добави раздел „Лиценз“ в края на README.md с текст MIT."
    monkeypatch.setattr(gs, "ASKED_ABOUT", ask)
    assert "## Част 19" in local_hint(ask, ws)
    gs.parse_and_execute_tools("[EDIT_FILE: README.md]\n## Лиценз\n\nMIT\n[END_EDIT]")
    assert read(ws, "README.md") == text.rstrip() + "\n\n## Лиценз\n\nMIT\n"


@pytest.mark.parametrize("ask, said", [
    ("Добави на функцията f в a.py втори параметър n=1, който умножава резултата.", "return (x + 2) * n"), ("Add a parameter n=1 to f in a.py that divides the result", "return (x + 2) / n"),
    ("Добави на функцията f в a.py параметър n=1, който се печата.", "")])
def test_the_whole_result_is_multiplied(ws, ask, said):
    (ws / "a.py").write_text("def f(x):\n    return x + 2\n", encoding="utf-8")
    got = local_hint(ask, ws)
    assert "Подписът става def f(x, n=1)" in got and (said in got if said else "целият израз" not in got)
