"""Ясна заявка за файл, който Genesis сам смята: без нито едно питане на модела (2027-01-02)."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta

CITIES = ["Русе", "Варна", "Пловдив"]
ROWS = [f"Клиент{i},{CITIES[i % 3]},{i * 37 % 101}" for i in range(1, 81)]
HEAD = "name,city,sum"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    monkeypatch.delenv("GENESIS_DIRECT", raising=False)
    (tmp_path / "c.csv").write_text("\n".join([HEAD, *ROWS]) + "\n", encoding="utf-8", newline="\n")
    return tmp_path


def _turn(monkeypatch, capsys, request: str) -> tuple[int, dict, list[str]]:
    from genesis_agent import headless
    asked: list[str] = []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return "Не знам.", None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([request, "--output-format", "json"])
    return rc, json.loads(capsys.readouterr().out.splitlines()[-1]), asked


def _lines(ws, name="c.csv"):
    return (ws / name).read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("ask, want, said", [
    ("Смени sum на Клиент5 на 9 в c.csv.", [HEAD, *(r if not r.startswith("Клиент5,") else "Клиент5,Пловдив,9" for r in ROWS)], ["от 84 на 9", "-Клиент5,Пловдив,84\n+Клиент5,Пловдив,9"]),
    ("Добави в c.csv клиент Клиент81 от София и махни Клиент3.", [HEAD, *(r for r in ROWS if not r.startswith("Клиент3,")), "Клиент81,София,"], ["За sum не е казано нищо и остава празно.", "+Клиент81,София,"]),
    ("Подреди c.csv по sum.", [HEAD, *sorted(ROWS, key=lambda r: int(r.split(",")[2]))], ["само се пренареждат"]), ("Намали sum с 5 за клиентите от Варна в c.csv.", None, ["Сменят се 27 от 80 стойности на sum"])])
def test_a_clear_request_needs_no_model(ws, monkeypatch, capsys, ask, want, said):
    rc, out, asked = _turn(monkeypatch, capsys, ask)
    assert rc == 0 and out["ok"] and not out["warnings"] and not asked, out
    assert (want is None or _lines(ws) == want) and out["result"].startswith("Готово, записах c.csv.") and all(s in out["result"] for s in said), out["result"]


def test_several_files_at_once(ws, monkeypatch, capsys):
    rc, out, asked = _turn(monkeypatch, capsys, "Раздели c.csv на отделен файл за всеки град.")
    assert rc == 0 and out["ok"] and not asked and all(_lines(ws, f"{c}.csv") == [HEAD, *(r for r in ROWS if f",{c}," in r)] for c in CITIES)


@pytest.mark.parametrize("name, text, ask, want", [
    ("a.json", '{\n  "timeout": 20,\n  "host": "a"\n}\n', "Смени timeout на 60 в a.json", '{\n  "timeout": 60,\n  "host": "a"\n}\n'), ("t.md", "- [ ] хляб\n- [ ] мляко\n", "Отметни мляко в t.md", "- [ ] хляб\n- [x] мляко\n"),
    ("s.csv", "name,sum\nАна,1\nБоян,2\n", "Махни Ана от s.csv", "name,sum\nБоян,2\n"), ("n.ini", "a = 1\nport = 2\n", "Смени port на 3 в n.ini", "a = 1\nport = 3\n")])
def test_a_small_file_too(ws, monkeypatch, capsys, name, text, ask, want):
    (ws / name).write_text(text, encoding="utf-8", newline="\n")
    rc, out, asked = _turn(monkeypatch, capsys, ask)
    assert rc == 0 and out["ok"] and not asked and (ws / name).read_text(encoding="utf-8") == want, out


@pytest.mark.parametrize("ask", ["Подреди c.csv по sum и ми кажи кой е първи.", "Подреди c.csv по sum. После напиши резюме.", "Sort c.csv by sum", "Можеш ли да подредиш c.csv по sum?"])
def test_anything_more_goes_to_the_model(ws, monkeypatch, capsys, ask):
    assert _turn(monkeypatch, capsys, ask)[2]


def test_plan_mode_and_the_switch_keep_the_model(ws, monkeypatch, capsys):
    from genesis_agent import headless
    monkeypatch.setenv("GENESIS_DIRECT", "0")
    assert _turn(monkeypatch, capsys, "Подреди c.csv по sum.")[2]
    (ws / "c.csv").write_text("\n".join([HEAD, *ROWS]) + "\n", encoding="utf-8", newline="\n")
    monkeypatch.delenv("GENESIS_DIRECT")
    monkeypatch.setattr(gta, "ask_genesis", lambda messages, tools=None: ("План: подреждам редовете.", None))
    headless.run(["Подреди c.csv по sum.", "--plan", "--output-format", "json"])
    assert _lines(ws) == [HEAD, *ROWS]


def test_a_refused_write_goes_to_the_model(ws, monkeypatch, capsys):
    """Отказан запис не е „готово“."""
    real = gs.parse_and_execute_tools
    monkeypatch.setattr(gs, "parse_and_execute_tools", lambda text, *a, **k: ["[WRITE_FILE: c.csv] ❌ отказано"] if "[WRITE_FILE" in text else real(text, *a, **k))
    _, out, asked = _turn(monkeypatch, capsys, "Подреди c.csv по sum.")
    assert asked and "отказано" in asked[0] and "Готово" not in out["result"] and _lines(ws) == [HEAD, *ROWS]
