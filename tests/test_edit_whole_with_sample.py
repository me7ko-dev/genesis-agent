"""Целият нов файл в EDIT_FILE без разделител, със сменена и проба накрая (жив qwen3:4b, 2027-01-02)."""
from __future__ import annotations

import pytest

import genesis_skills as gs

OLD = """def total(items):
    s = 0
    for i in items:
        s += i["price"] * i["qty"]
    return s


def discount(amount, percent):
    return amount - amount * percent / 100


if __name__ == "__main__":
    print(total([{"price": 2, "qty": 3}]))
"""
NEW = OLD.replace("total(items)", "total(items, vat=0)").replace("return s\n", "return s + s * vat / 100\n")


def _edit(ws, old, new):
    gs.set_workspace(ws)
    (ws / "inv.py").write_text(old, encoding="utf-8")
    gs.parse_and_execute_tools("[READ_FILE: inv.py]")
    out = gs.parse_and_execute_tools(f"[EDIT_FILE: inv.py]\n{new}[END_EDIT]")
    return out[0], (ws / "inv.py").read_text(encoding="utf-8")


@pytest.mark.parametrize("old, new", [
    (OLD, NEW.replace('"qty": 3}]', '"qty": 3}], vat=10')),
    (OLD, NEW.replace('"qty": 3}]))', '"qty": 3}]))\n    print(total([{"price": 2, "qty": 3}], 20))')),
    (OLD.replace('if __name__ == "__main__":\n    ', ""), NEW.replace('if __name__ == "__main__":\n    ', "").replace('"qty": 3}]', '"qty": 3}], vat=10'))])
def test_the_whole_file_is_taken(tmp_path, old, new):
    said, text = _edit(tmp_path, old, new)
    assert "✓" in said and text == new


@pytest.mark.parametrize("new", [
    NEW.replace('    print(total([{"price": 2, "qty": 3}]))', "    pass").replace('"__main__"', '"main"'),     # друго условие
    NEW.replace('def discount(amount, percent):\n    return amount - amount * percent / 100\n\n\n', "").replace('"qty": 3}]', '"qty": 3}], vat=10'),     # изчезнала функция
    NEW.replace('    print(total([{"price": 2, "qty": 3}]))', "    ...")])
def test_a_piece_is_not_the_whole_file(tmp_path, new):
    said, text = _edit(tmp_path, OLD, new)
    assert "❌" in said and text == OLD
