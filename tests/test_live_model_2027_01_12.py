"""Шестнадесета проба с жив qwen3:4b-instruct (2027-01-01): сбор наум (1524 вместо 1965) и
„изтрит“ ключ в JSON, който само стана false."""
import json

import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint
from genesis_agent.list_check import KeyCheck, NumberCheck
from genesis_agent.unchanged_check import _ALREADY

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
    ("Каква е общата сума на amount в sales.csv?", "сумата на amount в sales.csv е 1965 (30 реда)"),
    ("What is the average amount in sales.csv?", "средното на amount в sales.csv е 65.5 (30 реда)"), ("Колко е средната цена в bg.csv?", "средно 7.5"),
    ("Каква е сумата на цена в bg.csv?", "(2 числа, 1 празни): сума 15, средно 7.5"),
    ("Каква е сумата на amount за Русе в sales.csv?", "само при търсените редове (15 от 30 реда в sales.csv): сума 987.5,"), ("Сума на amount над 50 в sales.csv", ""),
    ("Каква е сумата на city в sales.csv?", ""), ("Сумата на amount по city в sales.csv", "по city (30 реда): Русе: 987.5; Варна: 977.5."),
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
    # Показан грешен файл: от 17-ата проба се записва готовият, показаният — никога.
    ("1", '{\n  "host": "localhost"\n}\n', True)])
def test_the_right_file_shown_but_not_written(ws, monkeypatch, capsys, local, block, written):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", local)
    replies = ["[READ_FILE: config.json]", f"Ключът е махнат. Съдържанието е:\n```json\n{block}```"]
    monkeypatch.setattr(gta, "ask_genesis", lambda messages, tools=None: (replies.pop(0) if replies else "Готово.", None))
    rc = headless.run([ASK, "--output-format", "json"])
    assert (len(json.loads((ws / "config.json").read_text(encoding="utf-8"))) == 3) is written
    assert (rc == 0) is written, capsys.readouterr().out[-600:]


NAMES = "ана иванова\nбоян петров\n"
UPPER = "Направи първите букви на имената в names.txt главни."


def _turn(ws, monkeypatch, capsys, request, replies, local="1"):
    import genesis_terminal_agent as gta
    from genesis_agent import headless
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", local)
    replies, asked = list(replies), []

    def ask(messages, tools=None):
        asked.append(str(messages[-1]["content"]))
        return (replies.pop(0) if len(replies) > 1 else replies[0]), None
    monkeypatch.setattr(gta, "ask_genesis", ask)
    headless.run([request, "--output-format", "json"])
    out = json.loads(capsys.readouterr().out.splitlines()[-1])
    return out, sum("е същият като в началото" in a for a in asked)


@pytest.mark.parametrize("fixed", [True, False])
def test_a_change_that_changed_nothing(ws, monkeypatch, capsys, fixed):
    (ws / "names.txt").write_text(NAMES, encoding="utf-8")
    after = ["[WRITE_FILE: names.txt]\nАна Иванова\nБоян Петров\n[END_WRITE]"] if fixed else []
    out, told = _turn(ws, monkeypatch, capsys, UPPER, [
        "[READ_FILE: names.txt]", f"[EDIT_FILE: names.txt]\n{NAMES}[END_EDIT]", "Имената са с главни букви.", *after, "Имената са с главни букви."])
    assert told == 1 and out["ok"] is fixed
    assert any("файлът е същият" in w for w in out["warnings"]) is not fixed


@pytest.mark.parametrize("request_text, replies, local", [
    ("Защо names.txt е с малки букви? Само обясни, не променяй нищо.", ["Така е записан."], "1"),
    ("Колко имена има в names.txt?", ["Две."], "1"), ("Направи кратко резюме на names.txt", ["Две имена."], "1"),
    ("Добави ана иванова в names.txt", ["[READ_FILE: names.txt]", "Името вече е там."], "0"),
    (UPPER, ["Само първата дума ли, или и фамилията?"], "1"), ("Оправи names.txt", ["[RUN_CMD: echo ok]", "Командата мина."], "1"),
    ("Добави Вера в other.txt", ["[WRITE_FILE: other.txt]\nВера\n[END_WRITE]", "Записах."], "1")])
def test_no_change_was_needed(ws, monkeypatch, capsys, request_text, replies, local):
    (ws / "names.txt").write_text(NAMES, encoding="utf-8")
    assert _turn(ws, monkeypatch, capsys, request_text, replies, local)[1] == 0


def test_an_empty_edit_tag_is_not_called_too_long():
    got = gs.malformed_tag_note("[EDIT_FILE: steps.txt]")
    assert "отрязан" not in got and "[WRITE_FILE: steps.txt]" in got and "[END_WRITE]" in got


@pytest.mark.parametrize("request_text, first", [
    ("Номерирай редовете в steps.txt: 1. , 2. и т.н.", "1. Отвори"), ("Номерирай всички редове в steps.txt с 1) 2) 3)", "1) Отвори"),
    ("Number the lines in steps.txt", "1. Отвори"), ("Номерирай редовете в steps.txt от 5", ""), ("Номерирай само редовете с О в steps.txt", ""),
    ("Напиши скрипт: номерирай редовете в steps.txt", ""), ("Номерирай редовете в steps.txt и ги подреди", "")])
def test_lines_are_numbered(ws, request_text, first):
    (ws / "steps.txt").write_text("Отвори\nПрочети\n", encoding="utf-8")
    c = NumberCheck(request_text, ws)
    ready = c.after(["[READ_FILE: steps.txt]\n"])
    assert bool(c.warning()) is bool(first) and (first in ready if first else not ready)
    if first:
        gs.parse_and_execute_tools("[READ_FILE: steps.txt]")
        gs.parse_and_execute_tools(ready)
        assert not c.warning() and (ws / "steps.txt").read_text(encoding="utf-8").startswith(first)
        assert not NumberCheck(request_text, ws).name            # вече е номериран


@pytest.mark.parametrize("reply, said", [("Вече е там.", True), ("The line is already there.", True),
                                         ("Ако вече е въведен, уточнете.", False), ("If already done, tell me.", False)])
def test_already_there_is_not_if_already(reply, said):
    assert bool(_ALREADY.search(reply)) is said


def test_numbered_lines_in_the_reply_are_written(ws, monkeypatch, capsys):
    (ws / "steps.txt").write_text("Отвори\nПрочети\n", encoding="utf-8")
    out, _ = _turn(ws, monkeypatch, capsys, "Номерирай редовете в steps.txt: 1. , 2. и т.н.",
                   ["[READ_FILE: steps.txt]", "1. Отвори  \n2. Прочети", "Номерирани са."])
    assert (ws / "steps.txt").read_text(encoding="utf-8").split("\n")[:2] == ["1. Отвори", "2. Прочети"] and out["ok"]


def test_the_same_file_written_again_is_no_change(ws, monkeypatch, capsys):
    (ws / "names.txt").write_text(NAMES, encoding="utf-8")
    out, told = _turn(ws, monkeypatch, capsys, UPPER, [
        "[READ_FILE: names.txt]", f"[WRITE_FILE: names.txt]\n{NAMES}[END_WRITE]", "Имената са с главни букви."])
    assert told == 1 and not out["ok"]
    gs.parse_and_execute_tools("[READ_FILE: names.txt]")
    assert "СЪЩОТО съдържание" in str(gs.parse_and_execute_tools(f"[WRITE_FILE: names.txt]\n{NAMES}[END_WRITE]"))
    assert "СЪЩОТО" not in str(gs.parse_and_execute_tools("[WRITE_FILE: names.txt]\nАна\n[END_WRITE]"))
