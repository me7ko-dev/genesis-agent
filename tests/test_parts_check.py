"""Две искания в една заявка и условие, което проверката не разбира (жив qwen3:4b, 2027-01-02)."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta
from genesis_agent.parts_check import PartsCheck, split_request

CITIES = ["Русе", "Варна", "Пловдив"]
ROWS = [f"Клиент{i},{CITIES[i % 3]},{i * 37 % 101}" for i in range(1, 81)]
HEAD = "name,city,sum"
ITEMS = [{"id": i, "name": f"Стока {i}", "price": i * 7 % 50 + 0.5} for i in range(1, 61)]


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "c.csv").write_text("\n".join([HEAD, *ROWS]) + "\n", encoding="utf-8", newline="\n")
    (tmp_path / "items.json").write_text(json.dumps(ITEMS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    (tmp_path / "app.ini").write_text("".join(f"opt{i} = {i}\n" for i in range(50)) + "host = a\nport = 1\n", encoding="utf-8", newline="\n")
    return tmp_path


def _turn(monkeypatch, capsys, request: str, *replies: str) -> tuple[int, dict, list[str]]:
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


@pytest.mark.parametrize("ask, parts", [
    ("Добави в c.csv клиент А и махни Клиент3.", ["Добави клиент А в c.csv", "махни Клиент3 от c.csv"]), ("Смени цената на Стока 5 на 10 и на Стока 6 на 12 в items.json.", ["Смени цената на Стока 5 на 10 в items.json", "Смени цената на Стока 6 на 12 в items.json"]),
    ("Смени port на 5 и host на b в app.ini", ["Смени port на 5 в app.ini", "Смени host на b в app.ini"]), ("Отметни задача 3, после изтрий раздел „А“ от todo.md", ["Отметни задача 3 в todo.md", "изтрий раздел „А“ от todo.md"]),
    ("Добави „Иди и махни“ в todo.md", []), ("Смени Иван и Петър на Х в a.md", []), ("Колко клиента има в c.csv и кои са?", []), ("Добави ред в a.csv и махни ред от b.csv", ["Добави ред в a.csv", "махни ред от b.csv"]),
    ("Махни А от c.csv и напиши в notes.txt защо", ["Махни А от c.csv", "напиши в notes.txt защо"]), ("Подреди c.csv по sum и запиши в d.csv", []), ("Подреди c.csv по sum и добави резултата в d.csv", []), ("Обедини a.csv и b.csv и добави в all.csv", [])])
def test_a_request_is_split(ask, parts):
    assert [" ".join(p.split()) for p in split_request(ask)[1]] == parts


def test_both_prices_are_changed(ws, monkeypatch, capsys):
    rc, out, asked = _turn(monkeypatch, capsys, "Смени цената на Стока 5 на 10 и на Стока 6 на 12 в items.json.", "Двете цени са сменени в items.json.")
    want = [{**d, "price": {5: 10, 6: 12}.get(d["id"], d["price"])} for d in ITEMS]
    assert rc == 0 and out["ok"] and json.loads((ws / "items.json").read_text(encoding="utf-8")) == want, out["warnings"]
    assert "price на Стока 5 се сменя от 35.5 на 10. price на Стока 6 се сменя от 42.5 на 12." in asked[0]


def test_two_changes_of_a_table(ws, monkeypatch, capsys):
    rc, out, _ = _turn(monkeypatch, capsys, "Махни Клиент3 от c.csv и подреди по sum.", "c.csv е готов.")
    want = sorted((r for r in ROWS if not r.startswith("Клиент3,")), key=lambda r: int(r.split(",")[2]))
    assert rc == 0 and out["ok"] and (ws / "c.csv").read_text(encoding="utf-8").splitlines() == [HEAD, *want], out["warnings"]


def test_the_half_that_was_forgotten_is_done(ws, monkeypatch, capsys):
    """Добави реда, остави Клиент3 и отговори „и Клиент3 е махнат“ (2027-01-02)."""
    rc, out, asked = _turn(monkeypatch, capsys, "Добави в c.csv още един клиент от София и махни Клиент3.",
                           "[EDIT_FILE: c.csv]\nКлиент81,София,55\n[END_EDIT]", "Клиент81 е добавен, а Клиент3 е махнат.")
    assert "махни Клиент3 — направено е" in asked[-1]
    assert "Прати само новия ред" in asked[0] and "само: Добави още един клиент от София. Другото — махни Клиент3 — Genesis го прави" in asked[0]
    assert rc == 0 and out["ok"] and (ws / "c.csv").read_text(encoding="utf-8").splitlines() == [HEAD, *(r for r in ROWS if not r.startswith("Клиент3,")), "Клиент81,София,55"], out["warnings"]


def test_a_row_and_a_removal_are_one_file(ws):
    check = PartsCheck("Добави в c.csv клиент Клиент81 от София със sum 55 и махни Клиент3.", ws)
    assert check.hint() and check._want == [HEAD, *(r for r in ROWS if not r.startswith("Клиент3,")), "Клиент81,София,55"]


def test_the_other_file_is_left_to_the_model(ws, monkeypatch, capsys):
    """„Махни Клиент3 от c.csv и напиши в notes.txt защо“ — преписваше таблицата и не стигна до бележката."""
    rc, out, asked = _turn(monkeypatch, capsys, "Махни Клиент3 от c.csv и напиши в notes.txt защо го махна: вече не работи с нас.",
                           "[WRITE_FILE: notes.txt]\nКлиент3 вече не работи с нас.\n[END_WRITE]", "Готово е.")
    assert "само: напиши в notes.txt защо" in asked[0] and (ws / "notes.txt").exists()
    assert rc == 0 and out["ok"] and (ws / "c.csv").read_text(encoding="utf-8").splitlines() == [HEAD, *(r for r in ROWS if not r.startswith("Клиент3,"))], out["warnings"]


@pytest.mark.parametrize("ask, change", [("Намали sum с 5 за клиентите от Варна в c.csv.", lambda c, v: v - 5 if c == "Варна" else v), ("Увеличи sum с 100% за всички клиенти от Русе в c.csv.", lambda c, v: v * 2 if c == "Русе" else v),
                                         ("Вдигни sum с 3 в c.csv", lambda c, v: v + 3)])
def test_numbers_are_known_from_the_start(ws, monkeypatch, capsys, ask, change):
    rc, out, asked = _turn(monkeypatch, capsys, ask, "Сумите са сменени в c.csv.")
    want = [f"{n},{c},{change(c, int(v))}" for n, c, v in (r.split(",") for r in ROWS)]
    assert "Не чети и не преписвай" in asked[0] and rc == 0 and out["ok"] and (ws / "c.csv").read_text(encoding="utf-8").splitlines() == [HEAD, *want], out["warnings"]


@pytest.mark.parametrize("ask", ["Увеличи sum с 2 пъти в c.csv", "Намали шрифта с 5 в c.csv", "Намали sum с 5 за Бургас в c.csv", "Намали sum с 5 до 10 в c.csv"])
def test_unclear_steps_are_left(ws, ask):
    from genesis_agent.line_check import NumbersCheck
    assert not NumbersCheck(ask, ws).name


def test_nothing_known_is_left_to_the_model(ws):
    check = PartsCheck("Добави в c.csv клиент А и направи таблицата по-красива", ws)
    assert not check.hint() and not check.wrong()


_BASE = ["Подреди c.csv по sum", "Махни повтарящите се редове от c.csv", "Добави в c.csv колона vat, която е 20% от sum", "Смени датите в c.csv във формат дд.мм.гггг", "Номерирай редовете в n.txt",
         "Подреди редовете в n.txt по азбучен ред", "Обедини c.csv и d.csv в all.csv"]


@pytest.mark.parametrize("ask", _BASE)
def test_a_condition_is_never_ignored(ws, ask):
    """„… за клиентите от Русе“ — осем проверки щяха сами да сменят и останалите редове (2027-01-02)."""
    rows = "name,city,sum,date\nАна,Русе,30,2027-01-02\nБоян,Варна,20,2026-03-04\nВера,Русе,10,2025-05-06\nАна,Русе,30,2027-01-02\n"
    for name, text in {"c.csv": rows, "d.csv": rows.replace("Ана", "Деян"), "n.txt": "боян\nАна\nАна\nвера\n"}.items():
        (ws / name).write_text(text, encoding="utf-8")

    def sure(request: str) -> list[str]:
        made = [c(request, ws) for c in (*gta._LIST_CHECKS, *gta._KNOWN_CHECKS)]
        return [type(c).__name__ for c in made if c.name and c.wrong()]
    assert sure(ask)
    for condition in (" само за Русе", " за клиентите от Русе", " без Ана", " само за първите 2 реда", " освен Боян", " за новите клиенти", " за Бургас"):
        assert not sure(ask + condition), condition


@pytest.mark.parametrize("ask, line", [
    ("Добави в c.csv клиент Клиент81 от София със sum 55.", "Клиент81,София,55"), ("Добави клиент Иван Петров от Велико Търново със сума 12 в c.csv", "Иван Петров,Велико Търново,12"), ("Add a new row to c.csv: name Ivan, city Sofia, sum 7", "Ivan,Sofia,7"),
    ("Добави в c.csv клиент Клиент81 от София", "Клиент81,София,"), ("Добави в c.csv още един клиент от София", ""), ("Добави в c.csv клиент Клиент81 от София със sum много", ""), ("Добави в c.csv двама клиенти от София със sum 5", ""), ("Добави в c.csv клиент Клиент81 от София със sum 55 и телефон 0888", "")])
def test_a_row_with_every_value_said(ws, ask, line):
    from genesis_agent.table_check import NewRowCheck
    check = NewRowCheck(ask, ws)
    assert bool(check.name) == bool(line) and (not line or check._want == [HEAD, *ROWS, line])
