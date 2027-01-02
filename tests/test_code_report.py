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
