"""Копие, край на дневник, по файл за всеки град (жив qwen3:4b, 2027-01-02: 0 от 5 за под 110 s)."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta
from genesis_agent.claim_check import local_hint

CITIES = ["Русе", "Варна", "Пловдив"]
ROWS = [f"Клиент{i},{CITIES[i % 3]},{i * 37 % 101}" for i in range(1, 81)]
HEAD = "name,city,sum"
ITEMS = [{"id": i, "name": f"Стока {i}", "price": i * 7 % 50 + 0.5} for i in range(1, 61)]
LOG = [f"2027-01-02 10:{i // 60:02d}:{i % 60:02d} INFO стъпка {i}" for i in range(1, 91)]
CONFIG = json.dumps({**{f"opt{i}": i for i in range(70)}, "port": 8080}, indent=2) + "\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    for name, text in {"c.csv": "\n".join([HEAD, *ROWS]) + "\n", "b.csv": "\n".join([HEAD, *(f"Клиент{i},Русе,1" for i in range(70, 110))]) + "\n", "log.txt": "\n".join(LOG) + "\n",
                       "items.json": json.dumps(ITEMS, ensure_ascii=False, indent=2) + "\n", "config.json": CONFIG}.items():
        (tmp_path / name).write_text(text, encoding="utf-8", newline="\n")
    return tmp_path


def _turn(monkeypatch, capsys, request: str, reply: str) -> tuple[dict, list[str]]:
    from genesis_agent import headless
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    monkeypatch.setenv("GENESIS_DIRECT", "0")      # пътят през модела; прекият е в test_direct.py
    asked: list[str] = []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return reply, None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([request, "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert rc == 0 and out["ok"], out["warnings"]
    return out, asked


def _lines(ws, name):
    return (ws / name).read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("ask, name, want", [
    ("Изтрий последните 5 реда от log.txt.", "log.txt", LOG[:-5]), ("Remove the first 10 lines from log.txt", "log.txt", LOG[10:]), ("Махни първите 3 реда от c.csv", "c.csv", [HEAD, *ROWS[3:]]),
    ("Преименувай Клиент4 на Иван Петров в c.csv", "c.csv", [HEAD, *(r.replace("Клиент4,", "Иван Петров,") for r in ROWS)])])
def test_the_file_is_known(ws, monkeypatch, capsys, ask, name, want):
    _, asked = _turn(monkeypatch, capsys, ask, f"{name} е обновен.")
    assert "Не чети и не преписвай" in asked[0] and _lines(ws, name) == want


def test_one_item_is_renamed(ws, monkeypatch, capsys):
    _turn(monkeypatch, capsys, "Преименувай Стока 5 на Хляб в items.json.", "Стока 5 вече е Хляб в items.json.")
    assert json.loads((ws / "items.json").read_text(encoding="utf-8")) == [{**d, "name": "Хляб"} if d["id"] == 5 else d for d in ITEMS]


def test_a_copy_with_one_change(ws, monkeypatch, capsys):
    from genesis_agent.file_check import CopyCheck
    check = CopyCheck("Копирай config.json като prod.json и смени port на 9000 само в новия.", ws)
    _turn(monkeypatch, capsys, "Копирай config.json като prod.json и смени port на 9000 само в новия.", "prod.json е копие с port 9000.")
    assert (ws / "config.json").read_text(encoding="utf-8") == CONFIG
    assert json.loads((ws / "prod.json").read_text(encoding="utf-8")) == {**json.loads(CONFIG), "port": 9000}
    (ws / "prod.json").unlink()
    assert check.wrong() and check.shown("готово") and "от 8080 на 9000" in check.short(f"[WRITE_FILE: prod.json]\n{CONFIG}")


def test_a_file_for_every_town(ws, monkeypatch, capsys):
    _, asked = _turn(monkeypatch, capsys, "Раздели c.csv на отделен файл за всеки град.", "Файловете са Русе.csv, Варна.csv и Пловдив.csv.")
    assert "Русе.csv — 26 реда" in asked[0]
    assert all(_lines(ws, f"{c}.csv") == [HEAD, *(r for r in ROWS if f",{c}," in r)] for c in CITIES) and _lines(ws, "c.csv") == [HEAD, *ROWS]


@pytest.mark.parametrize("ask", ["Изтрий последните 500 реда от log.txt", "Преименувай Стока на Хляб в items.json", "Преименувай Стока 5 на Стока 6 в items.json", "Копирай config.json като c.csv", "Копирай config.json като log.json и направи нещо хубаво в него",
                                 "Раздели c.csv по sum", "Раздели c.csv за всеки отдел", "Копирай ../x.json като y.json"])
def test_unclear_requests_are_left(ws, ask):
    from genesis_agent.file_check import FILE_CHECKS
    assert not [k.__name__ for k in FILE_CHECKS if k(ask, ws).name]


def test_an_existing_file_is_not_overwritten(ws):
    from genesis_agent.file_check import CopyCheck, SplitCheck
    (ws / "Русе.csv").write_text("важно\n", encoding="utf-8")
    (ws / "prod.json").write_text("{}\n", encoding="utf-8")
    assert not SplitCheck("Раздели c.csv на отделен файл за всеки град.", ws).name and not CopyCheck("Копирай config.json като prod.json", ws).name


@pytest.mark.parametrize("ask, said", [
    ("Кои клиенти ги има и в c.csv, и в b.csv?", "11 са и в c.csv, и в b.csv: Клиент70, Клиент71"), ("Кои са в b.csv, но ги няма в c.csv?", "29 са в b.csv, но ги няма в c.csv: Клиент81"), ("Кои клиенти от c.csv да обединя с b.csv?", "")])
def test_two_tables_are_compared(ws, ask, said):
    hint = local_hint(ask, ws)
    assert said in hint and bool(said) == ("по колоната name" in hint)
