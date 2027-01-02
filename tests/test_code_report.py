"""След записан код Genesis пуска каквото се знае и отчита сам: 88 s → 24 s (жив qwen3:4b, 2027-01-02)."""
from __future__ import annotations

import json

import pytest

import genesis_skills as gs
import genesis_terminal_agent as gta
from genesis_agent import budget
from genesis_agent.code_check import one_change

INV = """def total(items):
    s = 0
    for i in items:
        s += i["price"] * i["qty"]
    return s


def discount(amount, percent):
    return amount - amount * percent / 100


if __name__ == "__main__":
    print(total([{"price": 2, "qty": 3}]))
"""
ASK = "В inv.py total да връща резултата закръглен до 2 знака"


def _edit(old, new):
    return f"[EDIT_FILE: inv.py]\n{old}\n---GENESIS-REPLACE-WITH---\n{new}\n[END_EDIT]"


ROUND = _edit("    return s\n\n", "    return round(s, 2)\n\n")


@pytest.fixture
def turn(tmp_path, monkeypatch, capsys):
    gs.set_workspace(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    monkeypatch.delenv("GENESIS_DIRECT", raising=False)
    (tmp_path / "inv.py").write_text(INV, encoding="utf-8")

    def go(ask, *replies):
        from genesis_agent import headless
        left, asked = list(replies), []

        def answer(messages, tools=None):
            asked.append(str(messages[-1]["content"]))
            return (left.pop(0) if left else "Край."), None
        monkeypatch.setattr(gta, "ask_genesis", answer)
        rc = headless.run([ask, "--output-format", "json"])
        return rc, json.loads(capsys.readouterr().out.splitlines()[-1]), asked
    return go


def test_the_script_is_run_and_told_without_the_model(turn):
    rc, out, asked = turn(ASK, "[READ_FILE: inv.py]", ROUND)
    assert rc == 0 and len(asked) == 2 and not out["warnings"], (out, asked)
    assert out["result"].startswith("Смених inv.py и го пробвах с `python") and "```\n6\n```" in out["result"]
    assert "-    return s\n+    return round(s, 2)" in out["result"]


def test_a_new_function_is_called_not_only_the_script(turn):
    """`python3 inv.py` → 6 не казва нищо за cheapest."""
    new = "def cheapest(items):\n    return min(items, key=lambda i: i['price']) if items else None\n\n\nif __name__"
    _, out, asked = turn("Добави в inv.py функция cheapest(items), която връща най-евтиния артикул", "[READ_FILE: inv.py]", _edit("if __name__", new),
                         '[RUN_CMD: python -c "import inv; print(inv.cheapest([]))"]')
    assert "inv.cheapest(<вход>)" in asked[2] and len(asked) == 3, asked
    assert "None" in out["result"] and "не вика" not in out["result"]


def test_a_probe_that_misses_the_change_says_so(turn):
    _, out, _ = turn("Преименувай параметъра percent на pct в inv.py", "[READ_FILE: inv.py]",
                     _edit("def discount(amount, percent):\n    return amount - amount * percent / 100", "def discount(amount, pct):\n    return amount - amount * pct / 100"), "[RUN_CMD: python inv.py]")
    assert "Тази проба не вика discount." in out["result"]


@pytest.mark.parametrize("ask, replies", [
    ("Закръгли total в inv.py и обясни защо", [ROUND]), ("В inv.py закръгли total и добави функция x", [ROUND]), ("Round total in inv.py to 2 digits", [ROUND]),
    (ASK, [_edit("    return s\n\n", "    return round(s, 2) / 0\n\n")])])                          # гърми
def test_the_model_answers_when_there_is_more(turn, ask, replies):
    _, out, asked = turn(ask, "[READ_FILE: inv.py]", *replies)
    assert len(asked) > 1 + len(replies) and "го пробвах" not in out["result"], (out, asked)


@pytest.mark.parametrize("extra", ["input('име: ')", "open('x.txt', 'w').write('1')", "import time; time.sleep(9)"])
def test_what_waits_or_writes_is_not_run_alone(turn, extra):
    done = ROUND + f"\n[EDIT_FILE: inv.py]\nif __name__ == \"__main__\":\n---GENESIS-REPLACE-WITH---\nif __name__ == \"__main__\":\n    {extra}\n[END_EDIT]"
    _, out, asked = turn(ASK, "[READ_FILE: inv.py]", done)
    assert len(asked) > 2 and "RUN_CMD" not in out["tools"][:3], (out, asked)


def test_another_file_is_told(turn):
    _, out, _ = turn(ASK, "[READ_FILE: inv.py]", "[WRITE_FILE: items.json]\n[]\n[END_WRITE]", ROUND)
    assert "Записах и items.json." in out["result"], out


REJECT = _edit("    return amount - amount * percent / 100", "    if percent < 0 or percent > 100:\n        raise ValueError('percent')\n    return amount - amount * percent / 100")
PROBE = '[RUN_CMD: python -c "import inv; print(inv.discount(100, -1))"]'


def test_the_asked_rejection_is_a_probe(turn):
    """Верният ValueError е rc=1 и се броеше за непробван код: ходът изтече на 130-ата секунда."""
    rc, out, asked = turn("В inv.py discount да хвърля ValueError, ако percent е под 0 или над 100", "[READ_FILE: inv.py]", REJECT, PROBE)
    assert rc == 0 and len(asked) == 3 and "спря с `ValueError: percent` от добавената проверка" in out["result"] and not out["warnings"], (out, asked)


def test_a_rejection_nobody_asked_for_is_not(turn):
    _, out, asked = turn("В inv.py discount да приема и низове", "[READ_FILE: inv.py]", REJECT, PROBE)
    assert len(asked) > 3 and "от добавената проверка" not in out["result"]


@pytest.mark.parametrize("ask, told", [
    ("Направи inv.py да чете артикулите от items.json вместо от списъка в кода", True), ("Make inv.py read the items from items.json instead of the list", True),
    ("Направи inv.py да чете от there.json вместо от списъка", False), ("Добави в inv.py запис в items.json", False)])
def test_the_new_file_has_the_format_of_the_list(tmp_path, ask, told):
    """Моделът измисляше {"items": [...]}, а истинският items.json е списък."""
    from genesis_agent.claim_check import local_hint
    (tmp_path / "inv.py").write_text(INV, encoding="utf-8")
    (tmp_path / "there.json").write_text("[]", encoding="utf-8")
    assert ('точно така: [{"price": 2, "qty": 3}]' in local_hint(ask, tmp_path)) is told


def test_switched_off(turn, monkeypatch):
    monkeypatch.setenv("GENESIS_DIRECT", "0")
    _, _, asked = turn(ASK, "[READ_FILE: inv.py]", ROUND)
    assert len(asked) > 2


@pytest.mark.parametrize("ask, one", [
    (ASK, True), ("median в m.py греши при четен брой числа. Поправи я.", True), ("Добави в m.py vat и махни x", False), ("total в m.py да закръгля и да приема None", False),
    ("Закръгли total в m.py и раздели discount", False), ("Поправи m.py и ми кажи защо гърмеше", False), ("Добави функция в m.py и тестове", False), ("Добави x в m.py. После я извикай.", False)])
def test_one_change(ask, one):
    assert one_change(ask, ["inv.py", "m.py"]) is one


def test_local_history_stays_as_sent(monkeypatch):
    """Махнатото указание от първия резултат караше модела да чете пак 1028 от 1626 токена."""
    msgs = [{"role": "system", "content": "s" * 11_000}, {"role": "user", "content": "x"}]
    for i in range(3):
        msgs += [{"role": "assistant", "content": f"[RUN_CMD: {i}]"}, {"role": "system", "content": f"[Резултат]:\nред {i}" + budget.TEXT_RESULT_FOLLOWUP}]
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    assert budget.budget_history(msgs) == msgs
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "0")
    assert budget.budget_history(msgs) != msgs
    monkeypatch.setenv("GENESIS_LOCAL_ONLY", "1")
    msgs[3]["content"] = "[Резултат]:\n" + "дълъг ред\n" * 900 + budget.TEXT_RESULT_FOLLOWUP
    assert len(budget.budget_history(msgs)[3]["content"]) < 3000           # не се побира: свива се, както досега


NOTES = """import json
import sys

FILE = "notes.json"


def main():
    with open(FILE, encoding="utf-8") as f:
        notes = json.load(f)
    if sys.argv[1] == "add":
        notes.append(sys.argv[2])
    with open(FILE, "w", encoding="utf-8") as f:
        json.dump(notes, f)
    print(len(notes))


if __name__ == "__main__":
    main()
"""
DEL = '[EDIT_FILE: notes.py]\n        notes.append(sys.argv[2])\n---GENESIS-REPLACE-WITH---\n        notes.append(sys.argv[2])\n    elif sys.argv[1] == "del":\n        notes.pop(0)\n[END_EDIT]'


@pytest.mark.parametrize("ask, kept", [
    ("Добави команда del в notes.py, която трие първата бележка", True), ("Добави команда del в notes.py и я пусни", False),
    ("Добави команда del в notes.py, която трие от notes.json", False)])
def test_a_probe_does_not_cost_the_real_data(turn, tmp_path, ask, kept):
    """Подканата „пусни кода СЕГА“ водеше до `notes.py del 1` върху истинските бележки."""
    (tmp_path / "notes.py").write_text(NOTES, encoding="utf-8")
    (tmp_path / "notes.json").write_text('["моята", "втора"]', encoding="utf-8")
    _, out, _ = turn(ask, "[READ_FILE: notes.py]", DEL, "[RUN_CMD: python notes.py del 1]")
    assert json.loads((tmp_path / "notes.json").read_text(encoding="utf-8")) == (["моята", "втора"] if kept else ["втора"])
    assert any("върнах данните" in w for w in out["warnings"]) is kept, out


STORE = """import json
import sys

FILE = "notes.json"


def main():
    try:
        with open(FILE, encoding="utf-8") as f:
            notes = json.load(f)
    except FileNotFoundError:
        notes = []
    cmd = sys.argv[1]
    if cmd == "add":
        notes.append(sys.argv[2])
    elif cmd == "list":
        for i, n in enumerate(notes, 1):
            print(i, n)
    with open(FILE, "w", encoding="utf-8") as f:
        json.dump(notes, f)


if __name__ == "__main__":
    main()
"""


def _command(name, body):
    return f'[EDIT_FILE: notes.py]\n            print(i, n)\n---GENESIS-REPLACE-WITH---\n            print(i, n)\n    elif cmd == "{name}":\n        {body}\n[END_EDIT]'


@pytest.mark.parametrize("ask, good, bad, seen, wrong", [
    ("Добави команда del <номер> в notes.py, която трие бележка", _command("del", "notes.pop(int(sys.argv[2]) - 1)"), _command("del", "notes.pop(int(sys.argv[2]))"),
     "del 1\n$ python notes.py list\n1 call Ana\n```", "трябваше да остане само „call Ana“, а списъкът е: 1 milk and bread"),
    ("Добави в notes.py команда find <дума>, която показва само бележките с тази дума", _command("find", "print(*[n for n in notes if sys.argv[2] in n])"), _command("find", "print(*[n for n in notes if sys.argv[1] in n])"),
     "find milk\nmilk and bread\n$ python notes.py list", "трябваше да покаже „milk and bread“, а показа: нищо")])
def test_a_new_command_is_tried_on_two_records(turn, tmp_path, ask, good, bad, seen, wrong):
    """`del 1` без бележки: „файлът е празен, няма да се изпълни командата“ — и 42 s за него."""
    (tmp_path / "notes.py").write_text(STORE, encoding="utf-8")
    _, out, asked = turn(ask, "[READ_FILE: notes.py]", good)
    assert len(asked) == 2 and seen in out["result"].replace("python3", "python") and not out["warnings"], out
    assert not (tmp_path / "notes.json").exists()
    (tmp_path / "notes.py").write_text(STORE, encoding="utf-8")
    _, out, asked = turn(ask, "[READ_FILE: notes.py]", bad)
    assert "elif cmd ==" in asked[1] and "---GENESIS" not in asked[1]          # образецът е след файла
    assert wrong in asked[2] and "прати само клона, поправен:\n[EDIT_FILE: notes.py]\n    elif cmd ==" in asked[2] and "го пробвах" not in out["result"], asked


def test_with_real_notes_no_trial_records_are_added(turn, tmp_path):
    (tmp_path / "notes.py").write_text(STORE, encoding="utf-8")
    (tmp_path / "notes.json").write_text('["моята"]', encoding="utf-8")
    turn("Добави команда del <номер> в notes.py, която трие бележка", "[READ_FILE: notes.py]", _command("del", "notes.pop(0)"))
    assert json.loads((tmp_path / "notes.json").read_text(encoding="utf-8")) == ["моята"]


def test_the_named_file_is_opened_without_asking(turn):
    """20 от 20 пъти първият отговор на модела беше точно [READ_FILE: …], за 6–9 s."""
    _, out, asked = turn(ASK, ROUND)
    assert len(asked) == 1 and "def total(items):" in asked[0] and out["tools"][0] == "READ_FILE", (out, asked)


@pytest.mark.parametrize("ask, hint, opened", [
    ("Поправи inv.py", "", True), ("Какво прави inv.py?", "", False), ("Поправи няма.py", "", False), ("Премести x от inv.py в b.py", "", False),
    ("Поправи inv.py", "Ето го (не го чети пак): …", False), ("Поправи big.py", "", False), ("Създай nova.py", "", False)])
def test_what_is_opened_first(turn, tmp_path, ask, hint, opened):
    from genesis_agent.code_check import first_read
    (tmp_path / "big.py").write_text("x = 1\n" * 2000, encoding="utf-8")
    assert first_read(ask, hint, tmp_path) == ("[READ_FILE: inv.py]" if opened else "")


def test_a_new_command_has_its_place(tmp_path):
    from genesis_agent.code_check import command_hint
    (tmp_path / "notes.py").write_text(STORE, encoding="utf-8")
    hint = command_hint("Добави команда del <номер> в notes.py", tmp_path)[0]
    assert '[EDIT_FILE: notes.py]\n    elif cmd == "del":\n' in hint and "мястото е int(sys.argv[2]) - 1" in hint
    for other in ("Добави команда list в notes.py", "Какво прави команда del в notes.py", "Добави команда del"):
        assert command_hint(other, tmp_path) == []


USAGE = STORE.replace("    cmd = sys", '    if len(sys.argv) < 2:\n        print("add <text> | list")\n        return\n    cmd = sys')
BRANCH = '    elif cmd == "del":\n        notes.pop(int(sys.argv[2]) - 1)\n'
LIST = '    elif cmd == "list":\n        for i, n in enumerate(notes, 1):\n            print(i, n)\n'


@pytest.mark.parametrize("body", [BRANCH, BRANCH + LIST, LIST + BRANCH, BRANCH.replace("    elif", "elif").replace("        notes", "    notes"), "```python\n" + BRANCH + "```",
                                  BRANCH + LIST + '\n\nif __name__ == "__main__":\n    main()\n'])
def test_only_the_new_branch_is_enough(turn, tmp_path, body):
    """Верният клон без разделител беше отказан два пъти: 90 s и нищо записано."""
    (tmp_path / "notes.py").write_text(USAGE, encoding="utf-8")
    _, _, asked = turn("Добави команда del <номер> в notes.py, която трие бележка", f"[EDIT_FILE: notes.py]\n{body}[END_EDIT]")
    now = (tmp_path / "notes.py").read_text(encoding="utf-8")
    assert now == USAGE.replace(LIST, BRANCH + LIST).replace("| list", "| list | del <number>") and len(asked) == 1, now


@pytest.mark.parametrize("body", [
    BRANCH + "\n\nif __name__ == '__main__':\n    other()\n", LIST.replace("print(i, n)", "print(n)") + BRANCH, BRANCH.replace("cmd", "other"), BRANCH + BRANCH.replace("del", "pop"), BRANCH + "    else:\n        print('?')\n",
    BRANCH.replace("notes.pop(int(sys.argv[2]) - 1)", "..."), LIST, "    print(1)\n"])
def test_an_unclear_branch_is_refused(body):
    from genesis_agent.tool_schemas import new_branch
    assert new_branch(body, USAGE) is None


def test_two_chains_have_no_single_place():
    from genesis_agent.tool_schemas import new_branch
    assert new_branch(BRANCH, USAGE + "\n\ndef other(cmd):\n    if cmd == 'x':\n        return 1\n    elif cmd == 'y':\n        return 2\n") is None


def test_a_fixed_branch_replaces_the_old():
    from genesis_agent.tool_schemas import new_branch
    was = USAGE.replace(LIST, BRANCH.replace(" - 1", "") + LIST)
    assert was.replace(*(new_branch(BRANCH, was) or ("", ""))) == was.replace("pop(int(sys.argv[2]))", "pop(int(sys.argv[2]) - 1)")


def test_the_change_has_to_be_saved(turn, tmp_path):
    """notes.pop(index) без save(notes): верен на вид клон, бележката си остава."""
    saving = USAGE.replace("        notes.append(sys.argv[2])\n", "        notes.append(sys.argv[2])\n        save(notes)\n").replace(
        '    with open(FILE, "w", encoding="utf-8") as f:\n        json.dump(notes, f)\n', "").replace(
        "def main", 'def save(notes):\n    with open(FILE, "w", encoding="utf-8") as f:\n        json.dump(notes, f)\n\n\ndef main')
    (tmp_path / "notes.py").write_text(saving, encoding="utf-8")
    good = BRANCH + "        save(notes)\n"
    _, out, asked = turn("Добави команда del <номер> в notes.py, която трие бележка", f"[EDIT_FILE: notes.py]\n{BRANCH}[END_EDIT]", f"[EDIT_FILE: notes.py]\n{good}[END_EDIT]")
    assert "запиши промяната с `save(notes)`" in asked[0] and "Липсва `save(notes)` след промяната." in asked[1]
    assert len(asked) == 2 and "1 call Ana" in out["result"] and good in (tmp_path / "notes.py").read_text(encoding="utf-8")
