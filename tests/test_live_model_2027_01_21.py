"""Двадесет и пета проба с жив qwen3:4b (2027-01-02): „изпълнено и проверено“ без нито един запис."""
from __future__ import annotations

import pytest

from genesis_agent.unchanged_check import UnchangedCheck


@pytest.mark.parametrize("ask, change", [
    ("initials('Ана') в names.py гърми. Да работи и с едно име, и с три.", True),
    ("fetch в names.py да опитва до 3 пъти при ConnectionError.", True), ("Нека initials в names.py връща главни букви.", True),
    ("initials in names.py should accept one name.", True), ("initials('Ана') в names.py трябва да връща А.", True),
    ("Прочети names.py да видим какво прави.", False), ("Да видим names.py", False), ("Нека не пипаме names.py", False),
    ("Да работи ли names.py с едно име?", False), ("Искам да разбера names.py", False), ("names.py гърми", False),
    ("Отвори names.py. Да проверим дали е наред.", False), ("Кажи ми за names.py", False), ("Let me see names.py", False)])
def test_a_wish_is_also_a_change(tmp_path, ask, change):
    (tmp_path / "names.py").write_text("def initials(name):\n    return name[0]\n", encoding="utf-8")
    c = UnchangedCheck(ask, tmp_path)
    c.observe("[READ_FILE: names.py]\ndef initials(name): …")
    assert c.due("Това е изпълнено и проверено.") is change
