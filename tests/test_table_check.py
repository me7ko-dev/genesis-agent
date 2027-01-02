"""Таблици и логове, които Genesis смята сам (жив qwen3:4b, 2027-01-02: 80 реда — 2 от 6 верни)."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.file_facts import missing_numbers
from genesis_agent.table_check import (
    TABLE_CHECKS,
    FilterCsvCheck,
    NewColumnCheck,
    SortCsvCheck,
)

CITIES = ["Русе", "Варна", "Пловдив"]
ROWS = [f"Клиент{i},{CITIES[i % 3]},{i * 37 % 101}" for i in range(1, 81)]
HEAD = "name,city,sum"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "c.csv").write_text("\n".join([HEAD, *ROWS]) + "\n", encoding="utf-8")
    return tmp_path


def read(ws, name):
    return (ws / name).read_text(encoding="utf-8").splitlines()


def made(ws, check, target: str) -> list[str]:
    assert "Genesis записва" in check.hint() and check.wrong()
    gs.parse_and_execute_tools("[READ_FILE: c.csv]")
    gs.parse_and_execute_tools(check.shown("Готово."))
    assert not check.wrong() and not check.hint()
    return read(ws, target)


def _sum(row: str) -> int:
    return int(row.split(",")[2])


@pytest.mark.parametrize("ask, keep", [
    ("Запиши в new.csv само клиентите от Русе от c.csv.", lambda r: ",Русе," in r), ("Save only the clients from Варна from c.csv into new.csv", lambda r: ",Варна," in r),
    ("Извади от c.csv в new.csv редовете със sum над 50", lambda r: _sum(r) > 50), ("Извади от c.csv в new.csv клиентите от Русе със сума поне 50", lambda r: ",Русе," in r and _sum(r) >= 50)])
def test_rows_are_filtered(ws, ask, keep):
    assert made(ws, FilterCsvCheck(ask, ws), "new.csv") == [HEAD, *filter(keep, ROWS)]


@pytest.mark.parametrize("ask", [
    "Запиши в new.csv клиентите от Русе и Варна от c.csv", "Запиши в new.csv клиентите без тези от Русе от c.csv", "Запиши в new.csv първите 5 клиента от Русе от c.csv",
    "Напиши скрипт, който записва в new.csv клиентите от Русе от c.csv", "Кои клиенти в c.csv са от Русе?", "Запиши в new.csv сбора на sum за Русе от c.csv", "Запиши в new.csv клиентите от Бургас от c.csv"])
def test_other_filters_are_left_to_the_model(ws, ask):
    assert not any(c(ask, ws).hint() or c(ask, ws).wrong() for c in TABLE_CHECKS)


def test_a_filter_with_a_lost_row_is_seen(ws):
    c = FilterCsvCheck("Запиши в new.csv само клиентите от Русе от c.csv", ws)
    want = [HEAD, *(r for r in ROWS if ",Русе," in r)]
    (ws / "new.csv").write_text("\n".join(want[:-3]), encoding="utf-8")
    assert "има 23 реда, а трябва да са 26" in c.wrong()
    (ws / "new.csv").write_text("\n".join(r.split(",")[0] for r in want), encoding="utf-8")
    assert c.wrong()                    # един стълб не е таблица
    (ws / "new.csv").write_text("\n".join(",".join(r.split(",")[::2]) for r in want), encoding="utf-8")
    assert not c.wrong()                # без града, но всички редове


@pytest.mark.parametrize("ask, key, down", [
    ("Подреди c.csv по sum, от най-голямо към най-малко.", _sum, True), ("Сортирай c.csv по сума от най-малката към най-голямата", _sum, False),
    ("Sort c.csv by name", str.casefold, False), ("Подреди c.csv по sum в низходящ ред", _sum, True)])
def test_rows_are_sorted(ws, ask, key, down):
    first = (lambda r: r.split(",")[0].casefold()) if key is str.casefold else key
    assert made(ws, SortCsvCheck(ask, ws), "c.csv") == [HEAD, *sorted(ROWS, key=first, reverse=down)]


@pytest.mark.parametrize("ask", ["Подреди c.csv по city и после по sum", "Подреди c.csv", "Как да подредя c.csv по sum?", "Подреди c.csv по sum и покажи първите 5", "Подреди c.csv по phone"])
def test_other_orders_are_left_to_the_model(ws, ask):
    assert not any(c(ask, ws).wrong() for c in TABLE_CHECKS)


def test_a_long_table_is_not_put_in_the_reminder(ws):
    note = SortCsvCheck("Подреди c.csv по sum", ws).note()
    assert "редовете не са каквито се иска" in note and len(note) < 300
    assert "[WRITE_FILE: new.csv]" in FilterCsvCheck("Запиши в new.csv само клиентите от Русе от c.csv", ws).note()


def test_dates_are_sorted_as_dates(ws):
    rows = [f"п{i},{i % 28 + 1}.{i % 12 + 1}.2026" for i in range(1, 30)]
    (ws / "d.csv").write_text("\n".join(["name,date", *rows]), encoding="utf-8")
    c = SortCsvCheck("Подреди d.csv по дата", ws)
    assert c.due()
    gs.parse_and_execute_tools("[READ_FILE: d.csv]")
    gs.parse_and_execute_tools(c.shown("Готово."))
    got = [r.split(",")[1].split(".") for r in read(ws, "d.csv")[1:]]
    assert got == sorted(got, key=lambda d: (int(d[1]), int(d[0])))


@pytest.mark.parametrize("ask, last", [
    ("Добави в c.csv колона vat, която е 20% от sum.", "31,6.2"), ("Add a column total to c.csv that is sum plus 20%", "31,37.2"), ("Добави в c.csv колона dvoino, която е sum плюс sum", "")])
def test_a_column_is_added(ws, ask, last):
    c = NewColumnCheck(ask, ws)
    if not last:
        assert not c.wrong()
        return
    got = made(ws, c, "c.csv")
    assert len(got) == 81 and got[80].endswith(last) and [r.rsplit(",", 1)[0] for r in got] == [HEAD, *ROWS]


def test_a_product_of_two_columns(ws):
    (ws / "o.csv").write_text("item;price;qty\n" + "".join(f"и{i};{i},5;{i}\n" for i in range(1, 20)), encoding="utf-8")
    for ask in ("Добави в o.csv колона total = price * qty", "Добави в o.csv колона total, която е цена по количество", "Добави в o.csv колона total: произведението на price и qty"):
        c = NewColumnCheck(ask, ws)
        assert c.wrong() and c.shown("Готово.").splitlines()[1:3] == ["item;price;qty;total", "и1;1,5;1;1,5"], ask


def test_a_rounded_column_is_fine_and_a_wrong_one_is_not(ws):
    (ws / "p.csv").write_text("name,price\nа,1.99\nб,2.00\n", encoding="utf-8")
    c = NewColumnCheck("Добави в p.csv колона vat, която е 20% от price", ws)
    assert not c.hint() and "0.398" in c.after(gs.parse_and_execute_tools("[READ_FILE: p.csv]"))
    (ws / "p.csv").write_text("name,price,vat\nа,1.99,0.40\nб,2.00,0.40\n", encoding="utf-8")
    assert not c.wrong()
    (ws / "p.csv").write_text("name,price,vat\nа,1.99,0.50\nб,2.00,0.40\n", encoding="utf-8")
    assert c.wrong()


@pytest.mark.parametrize("ask", ["Добави в c.csv колона vat, която е 20% от sum, само за Русе", "Добави в c.csv колона phone", "Добави в c.csv колона vat, която е 20% от sum, закръглена"])
def test_other_columns_are_left_to_the_model(ws, ask):
    assert not any(c(ask, ws).wrong() for c in TABLE_CHECKS)


def test_quoted_cells_with_new_lines_are_left_alone(ws):
    (ws / "c.csv").write_text('name,city,sum\n"а\nб",Русе,1\nв,Варна,2\n', encoding="utf-8")
    assert not SortCsvCheck("Подреди c.csv по sum", ws).wrong()


def _turn(monkeypatch, capsys, request: str, reply) -> tuple[int, dict, list[str]]:
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    monkeypatch.setenv("GENESIS_DIRECT", "0")      # пътят през модела; прекият е в test_direct.py
    asked = []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return reply(), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([request, "--output-format", "json"])
    return rc, json.loads(capsys.readouterr().out.splitlines()[-1]), asked


def test_the_model_is_not_told_to_read_and_not_to_read(ws, monkeypatch, capsys):
    rc, out, asked = _turn(monkeypatch, capsys, "Запиши в ruse.csv само клиентите от Русе от c.csv", lambda: "В ruse.csv ще са клиентите от Русе.")
    assert rc == 0 and out["ok"] and len(read(ws, "ruse.csv")) == 27, out["warnings"]
    assert "Не чети" in asked[0] and "Първо прочети" not in asked[0]


@pytest.mark.parametrize("ask, line", [("Подреди c.csv по sum, от най-голямо към най-малко", "Клиент30,Русе,100"), ("Добави в c.csv колона vat, която е 20% от sum", "Клиент1,Варна,37,7.4")])
def test_the_model_that_does_not_read_is_enough(ws, monkeypatch, capsys, ask, line):
    """Послуша „не чети“ → „не си го чел в тази сесия“ и таблицата оставаше същата (2027-01-02)."""
    rc, out, _ = _turn(monkeypatch, capsys, ask, lambda: "В c.csv ще са всички редове.")
    assert rc == 0 and out["ok"] and read(ws, "c.csv")[1] == line, out["warnings"]


def test_a_file_read_before_it_was_changed(ws, monkeypatch, capsys):
    gs.parse_and_execute_tools("[READ_FILE: c.csv]")
    (ws / "c.csv").write_text("\n".join([HEAD, *ROWS, "Нов,Русе,7"]), encoding="utf-8")
    rc, out, _ = _turn(monkeypatch, capsys, "Подреди c.csv по sum", lambda: "В c.csv ще са всички редове.")
    assert rc == 0 and out["ok"] and "Нов,Русе,7" in read(ws, "c.csv") and read(ws, "c.csv")[-1] == "Клиент30,Русе,100", out["warnings"]


@pytest.mark.parametrize("says", ["В c.csv ще са всички редове.", "[READ_FILE: c.csv]"])
def test_a_file_changed_meanwhile_is_not_overwritten(ws, monkeypatch, capsys, says):
    other = "\n".join([HEAD, *ROWS, "Нов,Русе,7"])

    def reply() -> str:
        (ws / "c.csv").write_text(other, encoding="utf-8")
        if says.startswith("["):
            said, says_next[0] = says_next[0], "В c.csv ще са всички редове."
            return said
        return says
    says_next = [says]
    rc, out, _ = _turn(monkeypatch, capsys, "Подреди c.csv по sum", reply)
    assert rc == 1 and not out["ok"] and read(ws, "c.csv") == other.splitlines()


LOG = "".join(f"2027-01-02 {10 + i % 3}:{i % 60:02d}:00 {['INFO', 'ERROR', 'INFO', 'WARN'][i % 4]} модул{i % 5} съобщение {i % 2}\n" for i in range(150))


@pytest.mark.parametrize("ask, said", [
    ("Колко грешки (ERROR) има в app.log и в кой модул са най-много?", "38 реда в app.log са с ERROR; по модул: модул1 — 8, модул0 — 8, модул4 — 8, модул3 — 7, модул2 — 7. Най-много: модул1, модул0, модул4 (по 8)."),
    ("Колко предупреждения има в app.log?", "37 реда в app.log са с WARN."), ("How many errors are in app.log per hour?", "по hour: 11:00 — 13"),
    ("В кой ден има най-много грешки в app.log?", "2027-01-02 — 38"), ("Коя грешка в app.log е най-честа?", "модул1 съобщение 1 — 8")])
def test_the_errors_are_counted(ws, ask, said):
    (ws / "app.log").write_text(LOG, encoding="utf-8")
    assert said in local_hint(ask, ws)


@pytest.mark.parametrize("ask", ["Поправи грешките в app.log", "Колко грешки има в app.log след 11:00?", "Напиши скрипт, който брои грешките в app.log"])
def test_other_requests_about_errors(ws, ask):
    (ws / "app.log").write_text(LOG, encoding="utf-8")
    assert "са с ERROR" not in local_hint(ask, ws)


@pytest.mark.parametrize("ask, said", [
    ("Кои са петте клиента с най-голяма sum в c.csv?", "с най-голямо sum в c.csv са: Клиент30: 100; Клиент60: 99; Клиент19: 97; Клиент49: 96; Клиент79: 95."),
    ("Which 3 clients have the lowest sum in c.csv?", "с най-малко sum в c.csv са: ")])
def test_the_first_few(ws, ask, said):
    hint = local_hint(ask, ws)
    assert said in hint and missing_numbers(hint, "Клиент30 и Клиент60.") and not missing_numbers(hint, hint)


ITEMS = [{"id": i, "name": f"Стока {i}", "price": i * 7 % 50 + 0.5, "stock": i % 4} for i in range(1, 71)]


@pytest.mark.parametrize("ask, said", [
    ("Колко клиента в c.csv са от Русе?", "26 от 80 реда в c.csv отговарят на условието: Клиент3, Клиент6"), ("How many clients in c.csv are from Варна?", "27 от 80 реда"),
    ("Каква е сумата за Русе в c.csv?", f"за city Русе (26 реда) — сума: {sum(_sum(r) for r in ROWS if ',Русе,' in r)}."), ("Кои клиенти в c.csv са със sum над 95?", ": Клиент19, Клиент30, Клиент49, Клиент60."),
    ("Кои стоки в items.json са с stock 0?", "17 от 70 реда в items.json отговарят на условието: Стока 4, Стока 8"), ("Колко стоки в items.json са с price под 10?", "реда в items.json"),
    ("Колко струват общо всички стоки в items.json (price * stock)?", f"сборът на price * stock е: {sum(d['price'] * d['stock'] for d in ITEMS):g}.")])
def test_questions_about_some_of_the_rows(ws, ask, said):
    (ws / "items.json").write_text(json.dumps(ITEMS, ensure_ascii=False), encoding="utf-8")
    assert said in local_hint(ask, ws)


@pytest.mark.parametrize("ask", [
    "Колко неплатени поръчки в c.csv има от Русе?", "Колко неплатени в c.csv има от Русе?", "Колко клиента в c.csv са от Русе или Варна?", "Колко клиента в c.csv са от Бургас?",
    "Запиши в new.csv неплатените клиенти от Русе от c.csv", "Колко клиента в c.csv от Русе са закъснели?", "Напиши скрипт, който брои клиентите от Русе в c.csv"])
def test_half_understood_conditions_are_left_to_the_model(ws, ask):
    assert "от 80 реда" not in local_hint(ask, ws) and not any(c(ask, ws).wrong() for c in TABLE_CHECKS)


@pytest.mark.parametrize("reply, lost", [("Стока 4, Стока 8, Стока 12.", False), ("Три: 4, 8 и 12.", True), ("Общо 3.", False), ("Стока 4 и Стока 8.", True)])
def test_the_listed_names_are_the_answer(ws, reply, lost):
    (ws / "items.json").write_text(json.dumps(ITEMS[:12], ensure_ascii=False), encoding="utf-8")
    assert bool(missing_numbers(local_hint("Кои стоки в items.json са с stock 0?", ws), reply)) is lost


@pytest.mark.parametrize("data", [{"a": 1}, [1, 2], [{"a": 1}, {"b": 2}], [{"a": {"b": 1}}, {"a": {"b": 2}}], []])
def test_other_json_is_not_a_table(ws, data):
    (ws / "x.json").write_text(json.dumps(data), encoding="utf-8")
    assert "Genesis" not in local_hint("Каква е сумата на a в x.json?", ws)


def _lines(ws, name: str = "c.csv") -> list[str]:
    return read(ws, name)


def _replies(*texts):
    left = list(texts)
    return lambda: left.pop(0) if len(left) > 1 else left[0]


@pytest.mark.parametrize("ask, want", [
    ("Изтрий от c.csv всички клиенти от Варна.", [HEAD, *(r for r in ROWS if ",Варна," not in r)]),
    ("Махни колоната city от c.csv.", ["name,sum", *(",".join(r.split(",")[::2]) for r in ROWS)]),
    ("Преименувай колоната city на town в c.csv.", ["name,town,sum", *ROWS]),
    ("В c.csv смени града на Клиент40 на Бургас.", [HEAD, *(r.replace(r.split(",")[1], "Бургас") if r.startswith("Клиент40,") else r for r in ROWS)]),
    ("Смени името на Клиент9 на Иван в c.csv", [HEAD, *(r.replace("Клиент9,", "Иван,") if r.startswith("Клиент9,") else r for r in ROWS)]),
    ("Change the sum of Клиент7 to 1000 in c.csv", [HEAD, *(",".join([*r.split(",")[:2], "1000"]) if r.startswith("Клиент7,") else r for r in ROWS)])])
def test_a_table_is_changed(ws, monkeypatch, capsys, ask, want):
    rc, out, _ = _turn(monkeypatch, capsys, ask, _replies("Готово, c.csv е обновен."))
    assert rc == 0 and out["ok"] and _lines(ws) == want, out["warnings"]


@pytest.mark.parametrize("ask", [
    "Изтрий c.csv", "Изтрий от c.csv клиентите от Бургас.", "Изтрий от c.csv неплатените клиенти от Русе.", "Изтрий от c.csv повтарящите се редове.", "Махни колоната nope от c.csv",
    "Преименувай колоната city на sum в c.csv", "В c.csv смени града на Клиент400 на Бургас.", "В c.csv смени sum на Клиент4 на много.", "В c.csv смени града на Клиент4 на Бургас и sum на 5."])
def test_unclear_changes_are_left_to_the_model(ws, ask):
    assert not any(c(ask, ws).wrong() for c in TABLE_CHECKS)


def test_two_rows_with_that_name_are_not_guessed(ws):
    (ws / "c.csv").write_text("\n".join([HEAD, *ROWS, "Клиент4,Русе,1"]) + "\n", encoding="utf-8")
    assert not any(c("В c.csv смени града на Клиент4 на Бургас.", ws).wrong() for c in TABLE_CHECKS)


NEW = "[EDIT_FILE: c.csv]\nКлиент81,София,55\n[END_EDIT]"


def test_only_the_new_row_is_sent(ws, monkeypatch, capsys):
    rc, out, asked = _turn(monkeypatch, capsys, "Добави в c.csv още един клиент от София.", _replies(NEW, "Клиент81 е добавен в c.csv."))
    assert rc == 0 and out["ok"] and _lines(ws) == [HEAD, *ROWS, "Клиент81,София,55"] and "не го преписвай" in asked[0], out["warnings"]


def test_a_table_read_for_one_new_row_comes_short(ws, monkeypatch, capsys):
    """Прочете я въпреки „не я чети“ и преписа и 80-те реда, над 200 s (жив qwen3:4b, 2027-01-02)."""
    rc, out, asked = _turn(monkeypatch, capsys, "Добави в c.csv още един клиент от София.", _replies("[READ_FILE: c.csv]", NEW, "Клиент81 е добавен в c.csv."))
    assert rc == 0 and out["ok"] and _lines(ws) == [HEAD, *ROWS, "Клиент81,София,55"], out["warnings"]
    assert ROWS[-1] in asked[1] and ROWS[40] not in asked[1] and "Прати само новия ред" in asked[1]


@pytest.mark.parametrize("ask, body", [("Смени града на Клиент4", "Клиент4,София,55"), ("Добави клиент", "Клиент81,София"), ("Добави клиент", ROWS[0]), ("Добави клиент", "Клиент81,София,…")])
def test_other_bodies_are_not_new_rows(ws, monkeypatch, ask, body):
    monkeypatch.setattr(gs, "ASKED_ABOUT", ask)
    gs.parse_and_execute_tools(f"[EDIT_FILE: c.csv]\n{body}\n[END_EDIT]")
    assert _lines(ws) == [HEAD, *ROWS]


def test_wrong_totals_in_a_report_are_caught(ws, monkeypatch, capsys):
    totals = {c: sum(_sum(r) for r in ROWS if f",{c}," in r) for c in ("Русе", "Варна", "Пловдив")}
    bad, good = (f"[WRITE_FILE: report.txt]\n{text}\n[END_WRITE]" for text in ("Русе: 762\nВарна: 1037\nПловдив: 917", "\n".join(f"{c} - {n}" for c, n in totals.items())))
    rc, out, asked = _turn(monkeypatch, capsys, "Направи report.txt с общата сума по градове от c.csv.", _replies(bad, good, "Отчетът е в report.txt."))
    assert rc == 0 and out["ok"] and str(totals["Русе"]) in asked[0] and str(totals["Русе"]) in "\n".join(_lines(ws, "report.txt")), out["warnings"]


@pytest.mark.parametrize("ask, said", [
    ("Има ли повтарящи се имейли в u.csv и кои са?", "2 повтарящи се стойности в email в u.csv: a@a.bg (3 пъти), b@a.bg (2 пъти)."), ("Има ли повтарящи се имена в u.csv?", "0 повтарящи се стойности в name"),
    ("Колко дублирани реда има в u.csv?", ""), ("Напиши скрипт, който намира повтарящите се имейли в u.csv", ""), ("Are there duplicate rows in u.csv?", "0 повтарящи се редове")])
def test_repeated_values_are_counted(ws, ask, said):
    (ws / "u.csv").write_text("name,email\nАна,a@a.bg\nБоян,b@a.bg\nВера,a@a.bg\nГого,b@a.bg\nДора,a@a.bg\nЕва,c@a.bg\n", encoding="utf-8")
    got = local_hint(ask, ws)
    assert said in got if said else "повтарящи се стойности" not in got
