"""Дълъг лог, дълъг код и дълги настройки (жив qwen3:4b, 2027-01-02: 3 от 6 грешни)."""
from __future__ import annotations

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.table_check import TABLE_CHECKS, TwiceCheck

WEB = [f"2027-01-02 10:{i % 60:02d}:{i * 7 % 60:02d} 10.0.0.{i % 4} GET /p{i % 9}?q={i} {[200, 200, 404, 200, 500][i % 5]} {i * 53 % 997}ms" for i in range(150)]
CODE = "def f7(x):\n    return x\n\n\ndef total(x):\n    return f7(x) + 1\n\n\nclass A:\n    def go(self):\n        return [f7(i) for i in range(3)]\n\n\ndef other():\n    return 'f7'\n"
YML = "".join(f"opt{i}: {i}\n" for i in range(60)) + "server:\n  host: localhost\n  port: 8000\n"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    for name, text in {"web.log": "\n".join(WEB) + "\n", "big.py": CODE, "app.yml": YML}.items():
        (tmp_path / name).write_text(text, encoding="utf-8", newline="\n")
    return tmp_path


@pytest.mark.parametrize("ask, said", [
    ("Коя е най-бавната заявка в web.log и колко ms е?", f"994 ms е най-много в web.log, редът е: {max(WEB, key=lambda ln: int(ln.split()[-1][:-2]))} (ред "), ("Which is the fastest request in web.log?", "0 ms е най-малко"),
    ("Колко пъти има 404 в web.log и за кои адреси?", "30 реда в web.log са с 404: /p2 — 4, /p7 — 4, /p3 — 4, /p8 — 3"), ("Кои IP адреси в web.log имат 500?", ""), ("Кои адреси връщат 500 в web.log?", "30 реда в web.log са с 500"),
    ("Напиши скрипт, който намира най-бавната заявка в web.log", ""), ("Кои адреси в web.log връщат 404 или 500?", "")])
def test_a_long_log_is_counted(ws, ask, said):
    got = local_hint(ask, ws)
    assert said in got if said else "Преброено от Genesis" not in got


def test_mixed_units_are_not_compared(ws):
    (ws / "web.log").write_text("a 5ms\nb 2s\nc 7ms\n", encoding="utf-8")
    assert "Преброено" not in local_hint("Коя е най-бавната заявка в web.log?", ws)


@pytest.mark.parametrize("ask, said", [
    ("Кои функции в big.py ползват f7?", "f7 в big.py се ползва от: total (ред 6), A.go (ред 11)."), ("Which functions in big.py call total?", "total не се ползва никъде в big.py."),
    ("Добави функция в big.py, която ползва f7", ""), ("Кои функции в big.py не ползват f7?", "")])
def test_who_uses_a_function(ws, ask, said):
    got = local_hint(ask, ws)
    assert said in got if said else "се ползва от" not in got


BLOCK = "server:\n  host: localhost\n  port: 8000\n  workers: 4"


@pytest.mark.parametrize("body, rest", [(BLOCK, ""), (BLOCK, "client:\n  port: 1\n"), (BLOCK.replace("  workers: 4", "").replace("  host", "  workers: 4\n  host").rstrip(), "")])
def test_a_block_with_a_new_setting(ws, monkeypatch, body, rest):
    (ws / "app.yml").write_text(YML + rest, encoding="utf-8", newline="\n")
    monkeypatch.setattr(gs, "ASKED_ABOUT", "Добави в app.yml под server настройка workers: 4.")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: app.yml]\n{body}\n[END_EDIT]")[0]
    assert "✓" in out and (ws / "app.yml").read_text(encoding="utf-8") == YML.replace(BLOCK[:-13], body) + rest


@pytest.mark.parametrize("ask, body", [("Смени порта", BLOCK), ("Добави", BLOCK.replace("8000", "9000")), ("Добави", "server:\n  …\n  workers: 4"), ("Добави", "client:\n  port: 1")])
def test_an_unclear_block_is_refused(ws, monkeypatch, ask, body):
    monkeypatch.setattr(gs, "ASKED_ABOUT", ask)
    gs.parse_and_execute_tools(f"[EDIT_FILE: app.yml]\n{body}\n[END_EDIT]")
    assert (ws / "app.yml").read_text(encoding="utf-8") == YML


def test_adding_never_deletes_the_file(ws, monkeypatch):
    """60 настройки изчезнаха с „✓ записани 52 символа“ (жив qwen3:4b, 2027-01-02)."""
    monkeypatch.setattr(gs, "ASKED_ABOUT", "Добави в app.yml под server настройка workers: 4.")
    gs.parse_and_execute_tools("[READ_FILE: app.yml]")
    out = gs.parse_and_execute_tools(f"[WRITE_FILE: app.yml]\n{BLOCK}\n[END_WRITE]")[0]
    assert "❌" in out and "изчезват 60 от 63 реда" in out and (ws / "app.yml").read_text(encoding="utf-8") == YML
    assert "✓" in gs.parse_and_execute_tools(f"[WRITE_FILE: app.yml]\n{YML}  workers: 4\n[END_WRITE]")[0]


@pytest.mark.parametrize("ask", ["Остави само server в app.yml", "Махни всички opt настройки от app.yml и добави workers", ""])
def test_a_shorter_file_that_was_asked_for(ws, monkeypatch, ask):
    from genesis_agent.claim_check import asks_removal
    monkeypatch.setattr(gs, "ASKED_ABOUT", ask)
    monkeypatch.setattr(gs, "REMOVAL_ASKED", asks_removal(ask))
    gs.parse_and_execute_tools("[READ_FILE: app.yml]")
    assert "✓" in gs.parse_and_execute_tools(f"[WRITE_FILE: app.yml]\n{BLOCK}\n[END_WRITE]")[0]


def test_repeated_rows_are_removed(ws):
    rows = [f"Човек{i % 45},u{i % 45}@a.bg" for i in range(80)]
    (ws / "u.csv").write_text("\n".join(["name,email", *rows]) + "\n", encoding="utf-8")
    check = TwiceCheck("Махни повтарящите се редове от u.csv.", ws)
    assert "остават 45 реда" in check.hint()
    gs.parse_and_execute_tools(check.shown("Готово."))
    assert (ws / "u.csv").read_text(encoding="utf-8").splitlines() == ["name,email", *dict.fromkeys(rows)]


def test_two_checks_do_not_fight_over_one_file(ws, monkeypatch, capsys):
    """Готовият запис беше отказан като „не си го чел“ и ходът мина през още два кръга (2027-01-02)."""
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    rows = [f"Човек{i % 45},u{i % 45}@a.bg" for i in range(80)]
    (ws / "u.csv").write_text("\n".join(["name,email", *rows]) + "\n", encoding="utf-8")
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    monkeypatch.setenv("GENESIS_DIRECT", "0")
    asked = []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return "В u.csv остават 45 реда.", None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    assert headless.run(["Махни повтарящите се редове от u.csv.", "--output-format", "json"]) == 0
    capsys.readouterr()
    assert len(asked) == 2 and "❌" not in "".join(asked)
    assert (ws / "u.csv").read_text(encoding="utf-8").splitlines() == ["name,email", *dict.fromkeys(rows)]


@pytest.mark.parametrize("ask", ["Махни повтарящите се имейли от u.csv", "Има ли повтарящи се редове в u.csv?", "Махни редовете от u.csv"])
def test_other_repeats_are_left_to_the_model(ws, ask):
    (ws / "u.csv").write_text("name,email\nА,1\nА,1\nБ,1\n", encoding="utf-8")
    assert not any(c(ask, ws).wrong() for c in TABLE_CHECKS)
