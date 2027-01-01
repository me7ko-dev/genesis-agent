"""Шестнадесета проба с жив qwen3:4b-instruct (2027-01-01): сбор наум (1524 вместо 1965) и
„изтрит“ ключ в JSON, който само стана false."""
import json

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.list_check import KeyCheck

CONFIG = '{\n  "host": "localhost",\n  "port": 8080,\n  "debug": true,\n  "log": {"level": "info", "debug": false}\n}\n'
ASK = "Махни debug от най-горното ниво в config.json."


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "config.json").write_text(CONFIG, encoding="utf-8")
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    return root


def test_a_key_set_to_false_is_not_removed(ws):
    c = KeyCheck(ASK, ws)
    assert "Махни целия ключ debug" in c.hint()
    (ws / "config.json").write_text(CONFIG.replace('"debug": true', '"debug": false'), encoding="utf-8")
    assert "ключът debug още е вътре" in c.warning()
    ready = c.after(["[READ_FILE: config.json]\n"])
    gs.parse_and_execute_tools("[READ_FILE: config.json]")
    gs.parse_and_execute_tools(ready)
    assert (ws / "config.json").read_text(encoding="utf-8").strip() == CONFIG.replace('  "debug": true,\n', "").strip()
    assert not c.warning()
    (ws / "config.json").write_text('{"host": "x"}', encoding="utf-8")
    assert "сменено е и друго" in c.warning()
    (ws / "config.json").write_text('{"host": ', encoding="utf-8")
    assert "не е валиден JSON" in c.warning()


@pytest.mark.parametrize("request_text, left", [
    ("Изтрий ключа „port“ от config.json", ["host", "debug", "log"]), ("Remove the key level from config.json", ["host", "port", "debug", "log"]),
    ("Махни log от config.json", ["host", "port", "debug"])])
def test_the_ready_file_has_no_such_key(ws, request_text, left):
    c = KeyCheck(request_text, ws)
    gs.parse_and_execute_tools("[READ_FILE: config.json]")
    gs.parse_and_execute_tools(c.after(["[READ_FILE: config.json]\n"]))
    assert list(json.loads((ws / "config.json").read_text(encoding="utf-8"))) == left and not c.warning()


@pytest.mark.parametrize("request_text", [
    "Махни debug от config.json", "Махни none от config.json", "Махни port от config.json и смени host на x",
    "Махни стойността port от config.json", "Какво прави debug в config.json?", "Махни port от none.json"])
def test_other_requests_are_left_alone(ws, request_text):
    c = KeyCheck(request_text, ws)
    assert not c.hint() and not c.warning()


def test_a_ready_file_never_shows_a_secret(ws):
    (ws / "config.json").write_text('{\n  "api_key": "sk-ant-api03-' + "a1B2" * 20 + '",\n  "port": 1\n}\n', encoding="utf-8")
    c = KeyCheck("Махни port от config.json", ws)
    assert c.warning() and "a1B2" not in c.after(["[READ_FILE: config.json]\n"]) + c.note()


def test_a_disabled_key_is_not_ok(ws, monkeypatch, capsys):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    replies = ["[READ_FILE: config.json]", "[WRITE_FILE: config.json]\n" + CONFIG.replace('"debug": true', '"debug": false') + "[END_WRITE]"]
    asked = []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return (replies.pop(0) if replies else "Ключът е изтрит."), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    rc = headless.run([ASK, "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert rc == 1 and not out["ok"] and any("Ключът не е махнат" in w for w in out["warnings"]), out["warnings"]
    assert sum("Заявката не е изпълнена" in a for a in asked) == 1


SALES = "date,amount,city\n" + "".join(f"2026-12-{d:02d},{d * 37 % 113 + 0.5},{'Русе' if d % 2 else 'Варна'}\n" for d in range(1, 31))


@pytest.mark.parametrize("request_text, hint", [
    ("Каква е общата сума на amount в sales.csv?", "(30 числа): сума 1965, средно 65.5, най-малко 19.5, най-голямо 111.5"),
    ("What is the average amount in sales.csv?", "средно 65.5"), ("Колко е средната цена в bg.csv?", "средно 7.5"),
    ("Каква е сумата на цена в bg.csv?", "(2 числа, 1 празни): сума 15, средно 7.5"),
    ("Каква е сумата на amount за Русе в sales.csv?", ""), ("Сума на amount над 50 в sales.csv", ""),
    ("Каква е сумата на city в sales.csv?", ""), ("Сумата на amount по city в sales.csv", ""),
    ("Напиши скрипт за сума на amount в sales.csv", ""), ("Добави ред със сумата на amount в sales.csv", "")])
def test_a_column_is_summed_by_genesis(ws, request_text, hint):
    (ws / "sales.csv").write_text(SALES, encoding="utf-8")
    (ws / "bg.csv").write_text("име;цена\nхляб;2,50\nсол;\nкафе;12,50\n", encoding="utf-8")
    got = local_hint(request_text, ws)
    assert (hint in got) if hint else "Сметнато" not in got


@pytest.mark.parametrize("old, kept", [("name,city\nАна,Русе\nДора,Варна\n", False), ("name,city\nАна,Русе\n", True)])
def test_breaks_on_the_last_row_only(ws, old, kept):
    (ws / "p.csv").write_text(old, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: p.csv]")
    gs.parse_and_execute_tools("[WRITE_FILE: p.csv]\nname,city\nДора,Варна  \n[END_WRITE]")
    assert (ws / "p.csv").read_text(encoding="utf-8").rstrip("\n").endswith(" ") is kept


@pytest.mark.parametrize("local, block, written", [
    ("1", CONFIG.replace('  "debug": true,\n', ""), True), ("0", CONFIG.replace('  "debug": true,\n', ""), False),
    ("1", '{\n  "host": "localhost"\n}\n', False)])
def test_the_right_file_shown_but_not_written(ws, monkeypatch, capsys, local, block, written):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", local)
    replies = ["[READ_FILE: config.json]", f"Ключът е махнат. Съдържанието е:\n```json\n{block}```"]
    monkeypatch.setattr(gta, "ask_genesis", lambda messages, tools=None: (replies.pop(0) if replies else "Готово.", None))
    rc = headless.run([ASK, "--output-format", "json"])
    assert (len(json.loads((ws / "config.json").read_text(encoding="utf-8"))) == 3) is written
    assert (rc == 0) is written, capsys.readouterr().out[-600:]
