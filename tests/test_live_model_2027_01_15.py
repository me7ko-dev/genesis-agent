"""Деветнадесета проба с жив qwen3:4b-instruct (2027-01-01): „запиши във висока.csv“ → high_salary.csv,
„вдигни заплатите в emp.csv“ → emp_modified.csv, а emp.csv си остана; и двете „успешно“."""
import pytest

import genesis_skills as gs
from genesis_agent.claim_check import local_hint, wanted_file
from genesis_agent.unchanged_check import UnchangedCheck

EMP = "name,salary\nАна,1000\nБоян,1500\n"


@pytest.fixture
def ws(monkeypatch, tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(gs, "_WORKSPACE", root)
    monkeypatch.chdir(root)
    (root / "emp.csv").write_text(EMP, encoding="utf-8")
    return root


@pytest.mark.parametrize("ask, name", [
    ("Запиши във висока.csv само хората със заплата над 1490 от emp.csv.", "висока.csv"),
    ("Извади имената от emp.csv в имена.txt.", "имена.txt"), ("Copy the names from emp.csv into names.txt", "names.txt"),
    ("Извади имената от emp.csv във файла out/names.txt", "out/names.txt"),
    ("Напиши функция, която чете ред от data.csv", ""), ("Копирай emp.csv в emp.csv", ""), ("Добави в emp.csv Вера", ""),
    ("Напиши скрипт, който записва резултата в out.txt", ""), ("Запиши какво прави. Грешката е в none.txt", ""),
    ("Защо не може да запише в none.txt?", "")])
def test_the_target_has_the_asked_name(ws, ask, name):
    assert wanted_file(ask, "Готово.", ws) == name
    if name:
        assert f"[WRITE_FILE: {name}]" in local_hint(ask, ws)


@pytest.mark.parametrize("ask, wrote, due", [
    ("Вдигни всички заплати в emp.csv с 10%.", "emp_modified.csv", True), ("Вдигни заплатите в emp.csv с 10%.", "new-emp.csv", True),
    ("Закръгли заплатите в emp.csv и запиши в нов файл.", "emp_new.csv", False), ("Направи копие на emp.csv с по-големи заплати.", "emp_2.csv", False),
    ("Поправи emp.csv", "fix.py", False), ("Вдигни заплатите в emp.csv с 10%.", "emp.py", False)])
def test_a_copy_beside_the_file_is_not_the_change(ws, ask, wrote, due):
    c = UnchangedCheck(ask, ws)
    c.observe(f"[WRITE_FILE: {ws / wrote}] ✓ записани 40 символа")
    assert c.due("Готово.") is due
    if due:
        assert wrote in c.note() and "emp.csv" in c.note()


BAG = "def add(item, bag=[]):\n    bag.append(item)\n    return bag\n"


@pytest.mark.parametrize("ask, source, said", [
    ("add в bag.py помни нещата от предишното извикване. Поправи я.", BAG, True),
    ("Поправи bag.py: add пази старите неща", BAG.replace("bag=[]", "*, bag=dict()"), True),
    ("Fix add in bag.py, it remembers previous items", BAG, True),
    ("add в bag.py помни нещата от предишното извикване. Поправи я.", BAG.replace("[]", "None"), False),
    ("Добави коментар в bag.py", BAG, False), ("Поправи sub в bag.py", BAG + "\n\ndef sub(a, b):\n    return b - a\n", False)])
def test_a_list_as_a_default_is_named(ws, ask, source, said):
    (ws / "bag.py").write_text(source, encoding="utf-8")
    hint = local_hint(ask, ws)
    assert ("помни между извикванията" in hint and "if bag is None:" in hint and "bag=None" in hint) is said
